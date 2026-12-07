"""Inicio de sesión con Google Workspace (OpenID Connect, Authorization Code + PKCE).

Todo ocurre en el servidor: el navegador nunca recibe tokens de Google.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlencode

import jwt
import requests
from django.conf import settings
from django.db import transaction
from django.utils import timezone
from rest_framework import status

from auxo.audit import services as audit
from auxo.core.errors import ProblemError
from auxo.identity import tokens
from auxo.identity.models import ExternalIdentity, LoginAttempt, User

PROVIDER = "google"
_jwks_client: jwt.PyJWKClient | None = None


class LoginFailed(ProblemError):
    """Mensaje genérico hacia el cliente; el motivo concreto queda solo en auditoría."""

    def __init__(self, reason: str) -> None:
        self.reason = reason
        super().__init__(
            "login-failed",
            "No fue posible iniciar sesión. Verifique que su cuenta esté habilitada en AUXO OS.",
            status.HTTP_401_UNAUTHORIZED,
        )


def _cfg() -> dict[str, Any]:
    cfg: dict[str, Any] = settings.AUXO_OIDC
    if not (cfg["CLIENT_ID"] and cfg["CLIENT_SECRET"] and cfg["REDIRECT_URI"]):
        raise ProblemError(
            "oidc-not-configured", "Inicio de sesión no configurado", status.HTTP_503_SERVICE_UNAVAILABLE
        )
    return cfg


def _sha256(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def _pkce_challenge(verifier: str) -> str:
    digest = hashlib.sha256(verifier.encode()).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode()


def _redirect_uri(cfg: dict[str, Any], purpose: str) -> str:
    uri = str(cfg["ADMIN_REDIRECT_URI"] if purpose == LoginAttempt.Purpose.ADMIN else cfg["REDIRECT_URI"])
    if not uri:
        raise ProblemError(
            "oidc-not-configured", "Inicio de sesión no configurado", status.HTTP_503_SERVICE_UNAVAILABLE
        )
    return uri


def start_login(purpose: str = LoginAttempt.Purpose.APP) -> str:
    cfg = _cfg()
    redirect_uri = _redirect_uri(cfg, purpose)
    state = secrets.token_urlsafe(32)
    nonce = secrets.token_urlsafe(32)
    verifier = secrets.token_urlsafe(64)
    LoginAttempt.objects.create(
        purpose=purpose,
        state_hash=_sha256(state),
        nonce=nonce,
        code_verifier=verifier,
        expires_at=timezone.now() + cfg["LOGIN_ATTEMPT_TTL"],
    )
    params = {
        "client_id": cfg["CLIENT_ID"],
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "scope": "openid email profile",
        "state": state,
        "nonce": nonce,
        "code_challenge": _pkce_challenge(verifier),
        "code_challenge_method": "S256",
        "prompt": "select_account",
    }
    if len(cfg["ALLOWED_DOMAINS"]) == 1:
        params["hd"] = cfg["ALLOWED_DOMAINS"][0]  # Solo pista de UX; el dominio se valida en el servidor.
    return f"{cfg['AUTHORIZATION_ENDPOINT']}?{urlencode(params)}"


def consume_attempt(state: str, purpose: str) -> LoginAttempt:
    """Marca el intento como usado en su propia transacción: un `state` nunca se reutiliza.

    Un intento iniciado para la plataforma no sirve para el admin y viceversa.
    """
    with transaction.atomic():
        attempt = LoginAttempt.objects.select_for_update().filter(state_hash=_sha256(state)).first()
        if attempt is None:
            raise LoginFailed("state_unknown")
        if attempt.consumed_at is not None:
            raise LoginFailed("state_replayed")
        attempt.consumed_at = timezone.now()
        attempt.save(update_fields=["consumed_at", "updated_at"])
    if attempt.purpose != purpose:
        raise LoginFailed("purpose_mismatch")
    if attempt.expires_at <= attempt.consumed_at:
        raise LoginFailed("state_expired")
    return attempt


def _exchange_code(cfg: dict[str, Any], code: str, verifier: str, redirect_uri: str) -> str:
    try:
        response = requests.post(
            cfg["TOKEN_ENDPOINT"],
            data={
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": redirect_uri,
                "client_id": cfg["CLIENT_ID"],
                "client_secret": cfg["CLIENT_SECRET"],
                "code_verifier": verifier,
            },
            timeout=(5, 10),  # (conexión, lectura) en segundos
        )
    except requests.RequestException as exc:
        raise LoginFailed("token_endpoint_unreachable") from exc
    if response.status_code != 200:
        raise LoginFailed("code_exchange_rejected")
    id_token = response.json().get("id_token")
    if not isinstance(id_token, str):
        raise LoginFailed("id_token_missing")
    return id_token


def _signing_key(cfg: dict[str, Any], id_token: str) -> Any:
    global _jwks_client
    if _jwks_client is None:
        _jwks_client = jwt.PyJWKClient(
            cfg["JWKS_URI"], cache_keys=True, lifespan=3600, timeout=cfg["HTTP_TIMEOUT_SECONDS"]
        )
    try:
        return _jwks_client.get_signing_key_from_jwt(id_token).key
    except jwt.PyJWKClientError as exc:
        raise LoginFailed("jwks_unavailable") from exc


def verify_id_token(id_token: str, expected_nonce: str, *, key: Any = None) -> dict[str, Any]:
    cfg = _cfg()
    try:
        claims: dict[str, Any] = jwt.decode(
            id_token,
            key=key if key is not None else _signing_key(cfg, id_token),
            algorithms=["RS256"],
            audience=cfg["CLIENT_ID"],
            issuer=cfg["ISSUERS"],
            leeway=30,
            options={"require": ["exp", "iat", "iss", "aud", "sub"]},
        )
    except jwt.PyJWTError as exc:
        raise LoginFailed("id_token_invalid") from exc
    if not hmac.compare_digest(str(claims.get("nonce", "")), expected_nonce):
        raise LoginFailed("nonce_mismatch")
    if claims.get("email_verified") is not True:
        raise LoginFailed("email_not_verified")
    if claims.get("hd") not in cfg["ALLOWED_DOMAINS"]:
        raise LoginFailed("domain_not_allowed")
    return claims


def _resolve_user(claims: dict[str, Any]) -> User:
    """Busca por `sub`. Si no existe vínculo, solo se vincula a una invitación pendiente con ese correo."""
    identity = ExternalIdentity.objects.select_related("user").filter(provider=PROVIDER, subject=claims["sub"]).first()
    if identity is not None:
        user = User.objects.select_for_update().get(id=identity.user_id)
    else:
        email = str(claims.get("email", "")).lower()
        user_or_none = User.objects.select_for_update().filter(email__iexact=email, status=User.Status.INVITED).first()
        if user_or_none is None:
            raise LoginFailed("user_not_registered")
        user = user_or_none
        if ExternalIdentity.objects.filter(user=user, provider=PROVIDER).exists():
            raise LoginFailed("invitation_already_bound")
        ExternalIdentity.objects.create(user=user, provider=PROVIDER, subject=claims["sub"], hosted_domain=claims["hd"])
        user.status = User.Status.ACTIVE
        if not user.full_name and claims.get("name"):
            user.full_name = str(claims["name"])[:200]
        user.save(update_fields=["status", "full_name", "updated_at"])
        audit.record("identity.user.activated", actor_id=user.id, entity_type="user", entity_id=user.id)
    if user.status != User.Status.ACTIVE:
        raise LoginFailed(f"user_{user.status.lower()}")
    return user


@dataclass(frozen=True)
class LoginResult:
    pair: tokens.TokenPair
    user: User


def complete_admin_login(*, code: str, state: str, ip: str | None = None) -> User:
    """Valida el login de Google para el admin. No crea sesión de plataforma (el admin usa la suya).

    La comprobación de rol (CEO/CTO) la hace auxo.backoffice, que es quien conoce esa regla.
    """
    cfg = _cfg()
    try:
        attempt = consume_attempt(state, LoginAttempt.Purpose.ADMIN)
        id_token = _exchange_code(cfg, code, attempt.code_verifier, _redirect_uri(cfg, LoginAttempt.Purpose.ADMIN))
        claims = verify_id_token(id_token, attempt.nonce)
        with transaction.atomic():
            user = _resolve_user(claims)
    except LoginFailed as failure:
        audit.record("identity.admin_login.failed", actor_id=None, changes={"reason": failure.reason}, ip=ip)
        raise
    return user


def complete_login(*, code: str, state: str, user_agent: str = "", ip: str | None = None) -> LoginResult:
    cfg = _cfg()
    try:
        attempt = consume_attempt(state, LoginAttempt.Purpose.APP)
        id_token = _exchange_code(cfg, code, attempt.code_verifier, _redirect_uri(cfg, LoginAttempt.Purpose.APP))
        claims = verify_id_token(id_token, attempt.nonce)
        with transaction.atomic():
            user = _resolve_user(claims)
            pair = tokens.issue_for_login(user, auth_time=timezone.now())
            audit.record(
                "identity.login.succeeded",
                actor_id=user.id,
                entity_type="session",
                entity_id=pair.session_id,
                changes={"user_agent": user_agent[:256]} if user_agent else None,
                ip=ip,
            )
    except LoginFailed as failure:
        audit.record("identity.login.failed", actor_id=None, changes={"reason": failure.reason}, ip=ip)
        raise
    return LoginResult(pair=pair, user=user)

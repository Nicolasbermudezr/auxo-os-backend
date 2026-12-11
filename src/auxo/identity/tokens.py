"""Tokens de usuario (ADR-016): access JWT ES256 de 5 minutos + refresh rotativo de un solo uso.

- El navegador nunca ve los tokens: el BFF los guarda en cookies `__Host-` HttpOnly y reenvía el access
  al api como `Authorization: Bearer`.
- Cada access se valida sin estado (firma, `exp`, `aud`, `iss`), pero el usuario se carga de la base de datos
  en cada petición: suspender o desactivar a alguien corta su acceso de inmediato, y los roles se vuelven a
  consultar en `access.policy`. El access no lleva roles.
- Cada refresh es de un solo uso. De él solo se guarda el `jti` (nunca el token). Reutilizar uno ya rotado
  dentro de `REFRESH_REUSE_GRACE` se trata como peticiones simultáneas del mismo navegador; fuera de ese
  margen, como robo: se revocan todos los tokens del usuario y queda en auditoría.
- La sesión conserva a través de las rotaciones `auth_time` (reautenticación), `sx` (caducidad absoluta)
  y `sid` (identificador de la sesión, para auditoría).
- Revocar = borrar el registro del refresh: un refresh desconocido se rechaza.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

from django.conf import settings
from django.db import transaction
from django.utils import timezone
from rest_framework_simplejwt.exceptions import TokenError
from rest_framework_simplejwt.settings import api_settings
from rest_framework_simplejwt.token_blacklist.models import BlacklistedToken, OutstandingToken
from rest_framework_simplejwt.tokens import AccessToken, RefreshToken, UntypedToken

from auxo.access import policy
from auxo.access.roles import PRIVILEGED_ROLES
from auxo.audit import services as audit
from auxo.identity.models import User

AUTH_TIME_CLAIM = "auth_time"
SESSION_EXPIRY_CLAIM = "sx"
SESSION_ID_CLAIM = "sid"
_MAX_TOKEN_LENGTH = 4096


class RefreshRejected(Exception):
    """El refresh no sirve (inválido, caducado, revocado, reutilizado o de un usuario inactivo)."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class TokenPair:
    access: str
    refresh: str
    access_expires_at: datetime
    refresh_expires_at: datetime
    session_expires_at: datetime
    session_id: UUID


def user_can_authenticate(user: User | None) -> bool:
    """Regla de simplejwt: solo usuarios activos (invitados, suspendidos y desactivados no)."""
    return user is not None and user.is_active


def _cfg() -> dict[str, Any]:
    cfg: dict[str, Any] = settings.AUXO_AUTH
    return cfg


def _from_ts(value: Any) -> datetime:
    return datetime.fromtimestamp(int(value), tz=UTC)


def _issue(user: User, *, auth_time: int, session_expires: int, session_id: UUID) -> TokenPair:
    cfg = _cfg()
    now = timezone.now()
    session_end = _from_ts(session_expires)

    refresh = RefreshToken()
    refresh[api_settings.USER_ID_CLAIM] = str(user.id)
    refresh[AUTH_TIME_CLAIM] = auth_time
    refresh[SESSION_EXPIRY_CLAIM] = session_expires
    refresh[SESSION_ID_CLAIM] = str(session_id)
    refresh.set_exp(from_time=now, lifetime=min(cfg["IDLE_TIMEOUT"], session_end - now))

    access: AccessToken = refresh.access_token  # Copia sub, auth_time, sx y sid.
    access.set_exp(from_time=now, lifetime=min(cfg["ACCESS_LIFETIME"], session_end - now))

    refresh_expires_at = _from_ts(refresh["exp"])
    OutstandingToken.objects.create(
        user=user,
        jti=refresh[api_settings.JTI_CLAIM],
        # Solo el jti: el token no se guarda (una copia de la base de datos no sirve para entrar).
        token="",  # nosec B106  -- vacío a propósito, no es una credencial
        created_at=now,
        expires_at=refresh_expires_at,
    )
    return TokenPair(
        access=str(access),
        refresh=str(refresh),
        access_expires_at=_from_ts(access["exp"]),
        refresh_expires_at=refresh_expires_at,
        session_expires_at=session_end,
        session_id=session_id,
    )


def issue_for_login(user: User, *, auth_time: datetime | None = None) -> TokenPair:
    """Nueva sesión tras un login (Google o contraseña local). Roles privilegiados: tope absoluto menor."""
    cfg = _cfg()
    now = timezone.now()
    privileged = any(g.role in PRIVILEGED_ROLES for g in policy.active_grants(user.id))
    absolute: timedelta = cfg["PRIVILEGED_ABSOLUTE_TIMEOUT"] if privileged else cfg["ABSOLUTE_TIMEOUT"]
    return _issue(
        user,
        auth_time=int((auth_time or now).timestamp()),
        session_expires=int((now + absolute).timestamp()),
        session_id=uuid4(),
    )


def _decode_refresh(raw: str) -> dict[str, Any]:
    if not raw or len(raw) > _MAX_TOKEN_LENGTH:
        raise RefreshRejected("invalid")
    try:
        # Verifica firma, exp, aud e iss (sin comprobar el tipo; se hace a continuación).
        # simplejwt anota el argumento como "Token", pero recibe el JWT en texto.
        payload: dict[str, Any] = dict(UntypedToken(raw).payload)  # type: ignore[arg-type]
    except TokenError as exc:
        raise RefreshRejected("invalid") from exc
    if payload.get(api_settings.TOKEN_TYPE_CLAIM) != "refresh":
        raise RefreshRejected("invalid")
    required = (api_settings.JTI_CLAIM, api_settings.USER_ID_CLAIM, AUTH_TIME_CLAIM, SESSION_EXPIRY_CLAIM)
    if any(claim not in payload for claim in required):
        raise RefreshRejected("invalid")
    return payload


def rotate(raw: str, *, ip: str | None = None) -> TokenPair:
    """Canjea un refresh por un par nuevo de la misma sesión. El refresh usado queda inservible."""
    payload = _decode_refresh(raw)
    now = timezone.now()
    with transaction.atomic():
        # Bloqueo de fila: dos rotaciones simultáneas del mismo refresh se serializan.
        outstanding = OutstandingToken.objects.select_for_update().filter(jti=payload[api_settings.JTI_CLAIM]).first()
        if outstanding is None or outstanding.user_id is None:
            raise RefreshRejected("revoked")
        if str(outstanding.user_id) != str(payload[api_settings.USER_ID_CLAIM]):
            raise RefreshRejected("invalid")

        used = BlacklistedToken.objects.filter(token=outstanding).first()
        reused = used is not None and now - used.blacklisted_at > _cfg()["REFRESH_REUSE_GRACE"]
        if reused:
            # Se confirma la revocación (no se lanza la excepción dentro de la transacción).
            revoked = revoke_all_for_user(outstanding.user_id)
            audit.record(
                "identity.refresh_reuse_detected",
                actor_id=None,
                entity_type="user",
                entity_id=outstanding.user_id,
                changes={"sessions_revoked": revoked},  # "token" en la clave la ocultaría la auditoría.
                ip=ip,
            )
        elif used is None:
            BlacklistedToken.objects.create(token=outstanding)
        else:
            # Carrera benigna (prefetch o pestañas en paralelo): se tolera UNA sola reutilización. Se agota el
            # margen de este refresh, así que una segunda reutilización se trata como robo y revoca la familia.
            BlacklistedToken.objects.filter(pk=used.pk).update(
                blacklisted_at=now - _cfg()["REFRESH_REUSE_GRACE"] - timedelta(seconds=1)
            )
    if reused:
        raise RefreshRejected("reused")

    with transaction.atomic():
        if now >= _from_ts(payload[SESSION_EXPIRY_CLAIM]):
            raise RefreshRejected("session_expired")
        user = User.objects.filter(id=outstanding.user_id).first()
        if user is None or not user_can_authenticate(user):
            raise RefreshRejected("inactive")
        return _issue(
            user,
            auth_time=int(payload[AUTH_TIME_CLAIM]),
            session_expires=int(payload[SESSION_EXPIRY_CLAIM]),
            session_id=UUID(str(payload.get(SESSION_ID_CLAIM) or uuid4())),
        )


def revoke_refresh(raw: str) -> tuple[UUID, UUID] | None:
    """Cierre de sesión: el refresh deja de servir. Devuelve (usuario, sesión) o None si ya no era válido."""
    try:
        payload = _decode_refresh(raw)
    except RefreshRejected:
        return None
    deleted, _ = OutstandingToken.objects.filter(jti=payload[api_settings.JTI_CLAIM]).delete()
    if not deleted:
        return None
    return UUID(str(payload[api_settings.USER_ID_CLAIM])), UUID(str(payload.get(SESSION_ID_CLAIM) or uuid4()))


def revoke_all_for_user(user_id: UUID | str) -> int:
    """Revoca todos los refresh del usuario (suspensión, desactivación, robo detectado). Devuelve cuántos.

    El motivo lo registra quien llama, en su propio evento de auditoría.
    """
    rows = OutstandingToken.objects.filter(user_id=user_id)
    count = rows.count()
    rows.delete()
    return count


def is_recent_auth(claims: Mapping[str, Any]) -> bool:
    """¿Inició sesión hace menos de REAUTH_MAX_AGE? (cambiar roles lo exige)."""
    auth_time = claims.get(AUTH_TIME_CLAIM)
    if auth_time is None:
        return False
    return timezone.now() - _from_ts(auth_time) <= _cfg()["REAUTH_MAX_AGE"]


def session_expires_at(claims: Mapping[str, Any]) -> datetime | None:
    value = claims.get(SESSION_EXPIRY_CLAIM)
    return _from_ts(value) if value is not None else None

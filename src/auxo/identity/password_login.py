"""TEMPORAL — login con correo y contraseña, solo en desarrollo local (ADR-014).

Existe para poder seguir construyendo funcionalidades mientras no hay credenciales OAuth de Google.
Garantías:
- Desactivado por defecto (`AUXO_PASSWORD_LOGIN`); la configuración impide activarlo fuera de local/test.
- La contraseña solo se guarda con hash (hasher de Django) y se asigna por comando, nunca por la API.
- Solo usuarios ACTIVOS; mensaje genérico (no revela si el correo existe) y tiempo similar en ambos casos.
- Bloqueo tras varios fallos por correo; todos los intentos quedan en auditoría.
Para retirarlo: borrar este módulo, sus rutas y `AUXO_PASSWORD_LOGIN`.
"""

from __future__ import annotations

import hashlib

from django.conf import settings
from django.contrib.auth.hashers import make_password
from django.core.cache import cache
from django.db import transaction
from django.http import Http404
from django.utils import timezone
from rest_framework import status

from auxo.audit import services as audit
from auxo.core.errors import ProblemError
from auxo.identity import tokens
from auxo.identity.models import User
from auxo.identity.oidc import LoginFailed, LoginResult

# Hash ficticio para igualar el tiempo de respuesta cuando el usuario no existe (evita enumerar correos).
_DUMMY_HASH: str | None = None


class TooManyAttempts(ProblemError):
    def __init__(self) -> None:
        super().__init__(
            "too-many-attempts",
            "Demasiados intentos fallidos. Espera unos minutos antes de volver a intentarlo.",
            status.HTTP_429_TOO_MANY_REQUESTS,
        )


def enabled() -> bool:
    return bool(settings.AUXO_PASSWORD_LOGIN) and settings.ENVIRONMENT in {"local", "test"}


def require_enabled() -> None:
    """Si está apagado, las rutas se comportan como inexistentes."""
    if not enabled():
        raise Http404()


def _failures_key(email: str) -> str:
    return "auxo:pwd-fail:" + hashlib.sha256(email.encode()).hexdigest()


def _check_dummy(password: str) -> None:
    global _DUMMY_HASH
    if _DUMMY_HASH is None:
        _DUMMY_HASH = make_password(None)
    User(password=_DUMMY_HASH).check_password(password)


def authenticate(*, email: str, password: str, ip: str | None, purpose: str) -> User:
    """Valida correo y contraseña. `purpose` (app/admin) solo se usa para la auditoría."""
    require_enabled()
    email = email.strip().lower()
    key = _failures_key(email)
    lockout = settings.AUXO_PASSWORD_LOCKOUT
    if int(cache.get(key, 0)) >= lockout["MAX_FAILURES"]:
        audit.record(
            "identity.password_login.failed", actor_id=None, changes={"reason": "locked", "purpose": purpose}, ip=ip
        )
        raise TooManyAttempts()

    user = User.objects.filter(email__iexact=email).first()
    if user is None:
        _check_dummy(password)
        reason = "user_not_registered"
    elif not user.has_usable_password() or not user.check_password(password):
        reason = "bad_password"
    elif user.status != User.Status.ACTIVE:
        reason = f"user_{user.status.lower()}"
    else:
        cache.delete(key)
        return user

    try:
        cache.incr(key)
    except ValueError:
        cache.set(key, 1, timeout=lockout["WINDOW_SECONDS"])
    audit.record(
        "identity.password_login.failed",
        actor_id=None,
        changes={"reason": reason, "purpose": purpose},
        ip=ip,
    )
    raise LoginFailed(reason)


def login_app(*, email: str, password: str, user_agent: str = "", ip: str | None = None) -> LoginResult:
    """Emite los mismos tokens que el login de Google (mismas expiraciones y revocación)."""
    user = authenticate(email=email, password=password, ip=ip, purpose="app")
    with transaction.atomic():
        pair = tokens.issue_for_login(user, auth_time=timezone.now())
        audit.record(
            "identity.login.succeeded",
            actor_id=user.id,
            entity_type="session",
            entity_id=pair.session_id,
            changes={"method": "password", **({"user_agent": user_agent[:256]} if user_agent else {})},
            ip=ip,
        )
    return LoginResult(pair=pair, user=user)

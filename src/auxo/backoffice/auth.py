"""Quién puede usar el admin y cómo se recupera su sesión."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from django.conf import settings
from django.contrib.auth.backends import BaseBackend
from django.http import HttpRequest
from django.utils import timezone

from auxo.access import policy
from auxo.access.roles import Role, ScopeType
from auxo.core.errors import ReauthenticationRequired
from auxo.identity.models import User

# Solo CEO y CTO con alcance global. Un CTO limitado a una sociedad usa la plataforma.
ADMIN_ROLES = frozenset({Role.CEO, Role.CTO})
AUTH_TIME_KEY = "auxo_auth_time"


class AuxoAdminBackend(BaseBackend):
    """Recupera al usuario de la sesión del admin. No autentica contraseñas: no existen en AUXO OS."""

    def authenticate(self, request: HttpRequest | None, **credentials: Any) -> None:
        return None

    def get_user(self, user_id: Any) -> User | None:
        # Un usuario suspendido o desactivado pierde el admin en la siguiente petición.
        return User.objects.filter(pk=user_id, status=User.Status.ACTIVE).first()


def admin_grants(request: HttpRequest) -> list[policy.Grant]:
    """Roles vigentes del usuario del admin (consultados en cada petición, cacheados en la petición)."""
    cached: list[policy.Grant] | None = getattr(request, "_auxo_admin_grants", None)
    if cached is None:
        user = getattr(request, "user", None)
        active = bool(user is not None and user.is_authenticated and user.is_active)
        cached = policy.active_grants(user.id) if active and user is not None else []
        request._auxo_admin_grants = cached  # type: ignore[attr-defined]
    return cached


def can_use_admin(grants: list[policy.Grant]) -> bool:
    return any(g.role in ADMIN_ROLES and g.scope_type == ScopeType.GLOBAL for g in grants)


def require_recent_auth(request: HttpRequest) -> None:
    """Igual que en la plataforma: cambiar roles exige haber iniciado sesión hace menos de 15 minutos."""
    raw = request.session.get(AUTH_TIME_KEY)
    try:
        auth_time = datetime.fromisoformat(str(raw))
    except ValueError as exc:
        raise ReauthenticationRequired() from exc
    if timezone.now() - auth_time > settings.AUXO_AUTH["REAUTH_MAX_AGE"]:
        raise ReauthenticationRequired()


def client_ip(request: HttpRequest) -> str | None:
    # El admin recibe la conexión directamente (local). En AWS se tomará del encabezado del ALB (ver ADR-013).
    value = request.META.get("REMOTE_ADDR")
    return str(value) if value else None

from __future__ import annotations

from typing import TYPE_CHECKING

from rest_framework.permissions import BasePermission
from rest_framework.request import Request

if TYPE_CHECKING:  # Evita importación circular: DRF carga este módulo al inicializar sus vistas.
    from rest_framework.views import APIView

from auxo.access import policy
from auxo.access.roles import Perm


class DenyAll(BasePermission):
    """Permiso por defecto: cada vista debe declarar explícitamente quién puede usarla."""

    def has_permission(self, request: Request, view: APIView) -> bool:
        return False


class IsAuthenticatedActive(BasePermission):
    def has_permission(self, request: Request, view: APIView) -> bool:
        user = request.user
        return bool(user is not None and getattr(user, "is_active", False))


def grants_for(request: Request) -> list[policy.Grant]:
    """Roles del usuario, cargados una vez por petición."""
    cached: list[policy.Grant] | None = getattr(request, "_auxo_grants", None)
    if cached is None:
        user_id = getattr(request.user, "id", None)
        cached = policy.active_grants(user_id) if user_id is not None else []
        request._auxo_grants = cached  # type: ignore[attr-defined]
    return cached


def require(perm: Perm, *, any_scope: bool = False) -> type[BasePermission]:
    """Fábrica de permisos DRF. `any_scope=True` admite roles con alcance (la vista filtra después)."""

    class _Require(IsAuthenticatedActive):
        def has_permission(self, request: Request, view: APIView) -> bool:
            if not super().has_permission(request, view):
                return False
            grants = grants_for(request)
            return policy.has_any_scope(grants, perm) if any_scope else policy.authorize(grants, perm)

    _Require.__name__ = f"Require[{perm.value}]"
    return _Require


def check(request: Request, perm: Perm, resource: policy.Resource | None = None) -> bool:
    return policy.authorize(grants_for(request), perm, resource)

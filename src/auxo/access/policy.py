"""Punto único de decisión de autorización.

Toda comprobación de permisos pasa por aquí. Las vistas no deciden por su cuenta.
"""

from __future__ import annotations

from dataclasses import dataclass
from uuid import UUID

from django.db.models import Q
from django.utils import timezone

from auxo.access.models import RoleAssignment
from auxo.access.roles import ROLE_PERMISSIONS, Perm, Role, ScopeType


@dataclass(frozen=True)
class Grant:
    role: Role
    scope_type: ScopeType
    scope_id: UUID | None


@dataclass(frozen=True)
class Resource:
    """Ubicación de un recurso para evaluar alcance. Ningún campo implica acceso global."""

    company_id: UUID | None = None
    project_id: UUID | None = None


def active_grants(user_id: UUID) -> list[Grant]:
    now = timezone.now()
    rows = RoleAssignment.objects.filter(user_id=user_id, revoked_at__isnull=True).filter(
        Q(valid_until__isnull=True) | Q(valid_until__gt=now)
    )
    return [Grant(Role(r.role), ScopeType(r.scope_type), r.scope_id) for r in rows]


def _grant_covers(grant: Grant, resource: Resource | None) -> bool:
    if grant.scope_type == ScopeType.GLOBAL:
        return True
    if resource is None:
        return False
    if grant.scope_type == ScopeType.COMPANY:
        return resource.company_id is not None and resource.company_id == grant.scope_id
    if grant.scope_type == ScopeType.PROJECT:
        return resource.project_id is not None and resource.project_id == grant.scope_id
    return False


def authorize(grants: list[Grant], perm: Perm, resource: Resource | None = None) -> bool:
    """¿Alguno de los roles otorga `perm` sobre `resource`?

    Sin `resource`, solo cuentan los roles de alcance global (denegar por defecto).
    """
    return any(perm in ROLE_PERMISSIONS[g.role] and _grant_covers(g, resource) for g in grants)


def has_any_scope(grants: list[Grant], perm: Perm) -> bool:
    """¿Tiene `perm` en al menos un alcance? Útil para listados que luego se filtran por alcance."""
    return any(perm in ROLE_PERMISSIONS[g.role] for g in grants)


def scope_ids(grants: list[Grant], perm: Perm, scope_type: ScopeType) -> set[UUID] | None:
    """IDs del alcance donde aplica `perm`. `None` significa sin restricción (rol global)."""
    ids: set[UUID] = set()
    for g in grants:
        if perm not in ROLE_PERMISSIONS[g.role]:
            continue
        if g.scope_type == ScopeType.GLOBAL:
            return None
        if g.scope_type == scope_type and g.scope_id is not None:
            ids.add(g.scope_id)
    return ids


def permissions_summary(grants: list[Grant]) -> list[str]:
    """Permisos efectivos (sin alcance) para construir la navegación en la UI. No es control de acceso."""
    perms: set[str] = set()
    for g in grants:
        perms.update(p.value for p in ROLE_PERMISSIONS[g.role])
    return sorted(perms)

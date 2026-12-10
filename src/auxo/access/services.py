"""Comandos del módulo de acceso: otorgar y revocar roles."""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from django.db import IntegrityError, transaction
from django.db.models import Q
from django.utils import timezone
from rest_framework import status

from auxo.access import policy
from auxo.access.models import RoleAssignment
from auxo.access.roles import ALLOWED_SCOPES, PRIVILEGED_ROLES, Perm, Role, ScopeType
from auxo.audit import services as audit
from auxo.core.errors import ConflictError, ProblemError
from auxo.delivery.models import Project
from auxo.events import services as events
from auxo.identity import tokens
from auxo.identity.models import User
from auxo.organization.models import Company


class AccessRuleViolation(ProblemError):
    def __init__(self, detail: str) -> None:
        super().__init__("access-rule-violation", "Regla de acceso incumplida", status.HTTP_403_FORBIDDEN, detail)


def _is_ceo(grants: list[policy.Grant]) -> bool:
    return any(g.role == Role.CEO for g in grants)


def grant_role(
    *,
    actor: User,
    target_user_id: UUID,
    role: Role,
    scope_type: ScopeType,
    scope_id: UUID | None,
    valid_until: datetime | None = None,
    ip: str | None = None,
) -> RoleAssignment:
    actor_grants = policy.active_grants(actor.id)
    if not policy.authorize(actor_grants, Perm.ROLE_ASSIGN):
        raise AccessRuleViolation("No tiene permiso para asignar roles.")
    if actor.id == target_user_id:
        raise AccessRuleViolation("Nadie puede modificar sus propios roles.")
    if role in PRIVILEGED_ROLES and not _is_ceo(actor_grants):
        raise AccessRuleViolation("Solo el CEO puede otorgar este rol.")
    if scope_type not in ALLOWED_SCOPES[role]:
        raise AccessRuleViolation(f"El rol {role} no admite el alcance {scope_type}.")
    if scope_type == ScopeType.GLOBAL:
        scope_id = None
    elif scope_id is None:
        raise AccessRuleViolation("Este alcance requiere un identificador.")
    if (
        scope_type == ScopeType.COMPANY
        and scope_id is not None
        and not Company.objects.filter(id=scope_id, is_active=True).exists()
    ):
        raise AccessRuleViolation("La sociedad indicada no existe o está inactiva.")
    if scope_type == ScopeType.PROJECT and scope_id is not None and not Project.objects.filter(id=scope_id).exists():
        raise AccessRuleViolation("El proyecto indicado no existe.")
    if role == Role.CEO and valid_until is not None:
        raise AccessRuleViolation("El rol CEO no admite vigencia: es permanente hasta que se revoque.")
    if valid_until is not None and valid_until <= timezone.now():
        raise AccessRuleViolation("La vigencia debe ser futura.")

    with transaction.atomic():
        target = User.objects.select_for_update().filter(id=target_user_id).first()
        if target is None or target.status == User.Status.DEACTIVATED:
            raise AccessRuleViolation("El usuario no existe o está desactivado.")
        try:
            with transaction.atomic():
                assignment = RoleAssignment.objects.create(
                    user=target,
                    role=role,
                    scope_type=scope_type,
                    scope_id=scope_id,
                    granted_by=actor,
                    valid_until=valid_until,
                )
        except IntegrityError as exc:
            raise ConflictError("El usuario ya tiene ese rol en ese alcance.") from exc

        changes = {"role": role.value, "scope_type": scope_type.value, "scope_id": str(scope_id or "")}
        # El tope absoluto de sesión de 24 h solo se aplica al iniciar sesión: al otorgar un rol privilegiado se
        # cierran las sesiones abiertas para que el usuario vuelva a entrar bajo ese tope.
        sessions_revoked = tokens.revoke_all_for_user(target.id) if role in PRIVILEGED_ROLES else 0
        audit.record(
            "access.role.granted",
            actor_id=actor.id,
            entity_type="user",
            entity_id=target.id,
            changes={**changes, "sessions_revoked": sessions_revoked},
            ip=ip,
        )
        events.publish("access.role_granted", "user", target.id, {**changes, "granted_by": str(actor.id)})
    return assignment


def revoke_role(*, actor: User, assignment_id: UUID, ip: str | None = None) -> RoleAssignment:
    actor_grants = policy.active_grants(actor.id)
    if not policy.authorize(actor_grants, Perm.ROLE_ASSIGN):
        raise AccessRuleViolation("No tiene permiso para revocar roles.")

    with transaction.atomic():
        assignment = (
            RoleAssignment.objects.select_for_update().filter(id=assignment_id, revoked_at__isnull=True).first()
        )
        if assignment is None:
            raise ProblemError("not-found", "Recurso no encontrado", status.HTTP_404_NOT_FOUND)
        if assignment.user_id == actor.id:
            raise AccessRuleViolation("Nadie puede modificar sus propios roles.")
        role = Role(assignment.role)
        if role in PRIVILEGED_ROLES and not _is_ceo(actor_grants):
            raise AccessRuleViolation("Solo el CEO puede revocar este rol.")
        if role == Role.CEO:
            # Bloquear las asignaciones CEO vigentes evita que dos revocaciones concurrentes dejen 0.
            # Solo cuentan las vigentes (sin vencer) de usuarios activos: una suspendida o por vencer no es CEO.
            active_ceos = list(
                RoleAssignment.objects.select_for_update()
                .filter(role=Role.CEO, revoked_at__isnull=True, user__status=User.Status.ACTIVE)
                .filter(Q(valid_until__isnull=True) | Q(valid_until__gt=timezone.now()))
                .exclude(id=assignment.id)
            )
            if not active_ceos:
                raise AccessRuleViolation("No se puede revocar el último rol CEO activo.")

        assignment.revoked_at = timezone.now()
        assignment.revoked_by = actor
        assignment.save(update_fields=["revoked_at", "revoked_by", "updated_at"])
        changes = {"role": role.value, "scope_type": assignment.scope_type, "scope_id": str(assignment.scope_id or "")}
        audit.record(
            "access.role.revoked",
            actor_id=actor.id,
            entity_type="user",
            entity_id=assignment.user_id,
            changes=changes,
            ip=ip,
        )
        events.publish("access.role_revoked", "user", assignment.user_id, {**changes, "revoked_by": str(actor.id)})
    return assignment

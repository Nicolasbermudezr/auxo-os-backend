"""Comandos de gestión de usuarios: invitar y cambiar estado."""

from __future__ import annotations

from uuid import UUID

from django.conf import settings
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.utils import timezone
from rest_framework import status

from auxo.access import policy
from auxo.access.models import RoleAssignment
from auxo.access.roles import PRIVILEGED_ROLES, Perm, Role
from auxo.audit import services as audit
from auxo.core.errors import ConflictError, ProblemError
from auxo.events import services as events
from auxo.identity import tokens
from auxo.identity.models import User

_ALLOWED_TRANSITIONS: dict[str, set[str]] = {
    User.Status.INVITED: {User.Status.DEACTIVATED},
    User.Status.ACTIVE: {User.Status.SUSPENDED, User.Status.DEACTIVATED},
    User.Status.SUSPENDED: {User.Status.ACTIVE, User.Status.DEACTIVATED},
    User.Status.DEACTIVATED: set(),
}


class UserRuleViolation(ProblemError):
    def __init__(self, detail: str, http_status: int = status.HTTP_403_FORBIDDEN) -> None:
        super().__init__("user-rule-violation", "Regla de gestión de usuarios incumplida", http_status, detail)


def _require(actor: User, perm: Perm) -> list[policy.Grant]:
    grants = policy.active_grants(actor.id)
    if not policy.authorize(grants, perm):
        raise UserRuleViolation("No tiene permiso para esta acción.")
    return grants


def invite_user(*, actor: User, email: str, full_name: str, ip: str | None = None) -> User:
    _require(actor, Perm.USER_MANAGE)
    email = email.strip().lower()
    domain = email.rsplit("@", 1)[-1]
    allowed_domains: list[str] = settings.AUXO_OIDC["ALLOWED_DOMAINS"]
    if domain not in allowed_domains:
        raise UserRuleViolation("Solo se pueden invitar cuentas del dominio corporativo.", status.HTTP_400_BAD_REQUEST)
    try:
        with transaction.atomic():
            user = User.objects.create_user(email=email, full_name=full_name.strip(), invited_by=actor)
            audit.record("identity.user.invited", actor_id=actor.id, entity_type="user", entity_id=user.id, ip=ip)
            events.publish("identity.user_invited", "user", user.id, {"invited_by": str(actor.id)})
    except IntegrityError as exc:
        raise ConflictError("Ya existe un usuario con ese correo.") from exc
    return user


def change_status(*, actor: User, user_id: UUID, new_status: str, reason: str, ip: str | None = None) -> User:
    grants = _require(actor, Perm.USER_MANAGE)
    if actor.id == user_id:
        raise UserRuleViolation("Nadie puede cambiar su propio estado.")
    with transaction.atomic():
        user = User.objects.select_for_update().filter(id=user_id).first()
        if user is None:
            raise ProblemError("not-found", "Recurso no encontrado", status.HTTP_404_NOT_FOUND)
        if new_status not in _ALLOWED_TRANSITIONS[user.status]:
            raise ConflictError(f"No se permite pasar de {user.status} a {new_status}.")

        target_roles = {
            Role(r)
            for r in RoleAssignment.objects.filter(user=user, revoked_at__isnull=True).values_list("role", flat=True)
        }
        if target_roles & PRIVILEGED_ROLES and not any(g.role == Role.CEO for g in grants):
            raise UserRuleViolation("Solo el CEO puede cambiar el estado de usuarios con roles privilegiados.")
        if Role.CEO in target_roles and new_status != User.Status.ACTIVE:
            other_ceos = (
                RoleAssignment.objects.select_for_update()
                .filter(role=Role.CEO, revoked_at__isnull=True, user__status=User.Status.ACTIVE)
                .filter(Q(valid_until__isnull=True) | Q(valid_until__gt=timezone.now()))
                .exclude(user=user)
            )
            if not other_ceos.exists():
                raise UserRuleViolation("No se puede dejar la plataforma sin un CEO activo.")

        previous = user.status
        user.status = new_status
        user.save(update_fields=["status", "updated_at"])
        revoked = 0
        if new_status != User.Status.ACTIVE:
            # El access en vuelo también deja de servir: la autenticación exige usuario activo en cada petición.
            revoked = tokens.revoke_all_for_user(user.id)
        audit.record(
            "identity.user.status_changed",
            actor_id=actor.id,
            entity_type="user",
            entity_id=user.id,
            changes={"status": {"from": previous, "to": new_status}, "sessions_revoked": revoked},
            justification=reason,
            ip=ip,
        )
        events.publish("identity.user_status_changed", "user", user.id, {"from": previous, "to": new_status})
    return user

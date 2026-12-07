from __future__ import annotations

from django.conf import settings
from django.db import models

from auxo.access.roles import Role, ScopeType
from auxo.core.models import TimestampedModel


class RoleAssignment(TimestampedModel):
    """Rol otorgado a un usuario dentro de un alcance (global, sociedad o proyecto)."""

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="role_assignments")
    role = models.CharField(max_length=20, choices=[(r.value, r.value) for r in Role])
    scope_type = models.CharField(max_length=10, choices=[(s.value, s.value) for s in ScopeType])
    scope_id = models.UUIDField(null=True, blank=True)
    # Nulo solo para el CEO inicial creado por el comando `bootstrap` (auditado como acción de servicio).
    granted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )
    valid_until = models.DateTimeField(null=True, blank=True)
    revoked_at = models.DateTimeField(null=True, blank=True)
    revoked_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )

    class Meta:
        constraints = [
            # Nadie se otorga roles a sí mismo (también validado en el servicio).
            models.CheckConstraint(condition=~models.Q(granted_by=models.F("user")), name="role_no_self_grant"),
            # Alcance global sin id; alcances con id obligatorio.
            models.CheckConstraint(
                condition=(models.Q(scope_type=ScopeType.GLOBAL, scope_id__isnull=True))
                | (~models.Q(scope_type=ScopeType.GLOBAL) & models.Q(scope_id__isnull=False)),
                name="role_scope_consistent",
            ),
            # Sin duplicados activos (protección contra doble envío).
            models.UniqueConstraint(
                fields=["user", "role", "scope_type", "scope_id"],
                condition=models.Q(revoked_at__isnull=True),
                nulls_distinct=False,
                name="role_assignment_active_uniq",
            ),
        ]
        indexes = [
            models.Index(fields=["user"], condition=models.Q(revoked_at__isnull=True), name="role_user_active_idx")
        ]

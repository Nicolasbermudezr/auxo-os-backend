from __future__ import annotations

from django.db import models

from auxo.core.ids import uuid7


class AuditEvent(models.Model):
    """Registro de auditoría append-only.

    La inmutabilidad se garantiza en la base de datos (trigger que rechaza UPDATE/DELETE),
    no solo en la aplicación. Ver migración 0002.
    """

    class ActorType(models.TextChoices):
        USER = "USER", "Usuario"
        SERVICE = "SERVICE", "Servicio"
        ANONYMOUS = "ANONYMOUS", "Anónimo"

    id = models.UUIDField(primary_key=True, default=uuid7, editable=False)
    occurred_at = models.DateTimeField(auto_now_add=True, db_index=True)
    actor_type = models.CharField(max_length=10, choices=ActorType.choices)
    actor_id = models.UUIDField(null=True, blank=True)
    company_id = models.UUIDField(null=True, blank=True)
    action = models.CharField(max_length=80)
    entity_type = models.CharField(max_length=60, blank=True)
    entity_id = models.CharField(max_length=64, blank=True)
    changes = models.JSONField(default=dict, blank=True)
    justification = models.TextField(blank=True)
    request_id = models.CharField(max_length=64, blank=True)
    ip_hash = models.CharField(max_length=64, blank=True)

    class Meta:
        indexes = [
            models.Index(fields=["entity_type", "entity_id", "occurred_at"], name="audit_entity_idx"),
            models.Index(fields=["actor_id", "occurred_at"], name="audit_actor_idx"),
        ]

    def __str__(self) -> str:
        return f"{self.action} {self.entity_type}:{self.entity_id}"

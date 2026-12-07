from __future__ import annotations

from django.db import models

from auxo.core.ids import uuid7


class OutboxEvent(models.Model):
    """Evento de dominio escrito en la misma transacción que el cambio de negocio (Transactional Outbox)."""

    id = models.UUIDField(primary_key=True, default=uuid7, editable=False)
    event_type = models.CharField(max_length=80)
    aggregate_type = models.CharField(max_length=60)
    aggregate_id = models.CharField(max_length=64)
    payload = models.JSONField(default=dict)
    occurred_at = models.DateTimeField(auto_now_add=True)
    dispatched_at = models.DateTimeField(null=True, blank=True)
    dispatch_attempts = models.PositiveIntegerField(default=0)

    class Meta:
        indexes = [
            models.Index(
                fields=["occurred_at"], condition=models.Q(dispatched_at__isnull=True), name="outbox_pending_idx"
            )
        ]

    def __str__(self) -> str:
        return f"{self.event_type} {self.id}"


class ProcessedEvent(models.Model):
    """Registro de idempotencia: un manejador procesa cada evento como máximo una vez."""

    event = models.ForeignKey(OutboxEvent, on_delete=models.PROTECT, related_name="processed_by")
    handler = models.CharField(max_length=120)
    processed_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["event", "handler"], name="processed_event_uniq")]

    def __str__(self) -> str:
        return f"{self.handler} {self.event_id}"

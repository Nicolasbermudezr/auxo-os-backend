"""Permisos fuera del trabajo (horas «off») y su reposición.

Cada persona registra sus propias horas off y, cuando las compensa, una reposición con evidencia
(descripción y/o documento). El saldo pendiente es: horas off vigentes menos horas repuestas vigentes.
Nada se borra: los registros erróneos se anulan (quedan en auditoría).
"""

from __future__ import annotations

from django.conf import settings
from django.db import models

from auxo.core.models import VersionedModel


class Status(models.TextChoices):
    ACTIVE = "ACTIVE", "Vigente"
    CANCELLED = "CANCELLED", "Anulado"


class TimeOffEntry(VersionedModel):
    class Category(models.TextChoices):
        PERSONAL = "PERSONAL", "Personal"
        MEDICAL = "MEDICAL", "Cita médica"
        ERRAND = "ERRAND", "Trámite"
        FAMILY = "FAMILY", "Familiar"
        STUDY = "STUDY", "Estudio"
        OTHER = "OTHER", "Otro"

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    date = models.DateField()
    hours = models.DecimalField(max_digits=6, decimal_places=2)
    category = models.CharField(max_length=10, choices=Category.choices)
    description = models.TextField(max_length=1000, blank=True, default="")
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.ACTIVE)
    cancelled_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=models.Q(hours__gt=0) & models.Q(hours__lte=24), name="timeoff_entry_hours_range"
            ),
        ]
        indexes = [models.Index(fields=["user", "status", "date"], name="timeoff_entry_user_idx")]

    def __str__(self) -> str:
        return f"{self.date} · {self.hours} h off"


class TimeOffMakeup(VersionedModel):
    """Reposición de horas off. Exige confirmación explícita y evidencia (descripción o documento)."""

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    date = models.DateField()
    hours = models.DecimalField(max_digits=6, decimal_places=2)
    description = models.TextField(max_length=2000, blank=True, default="")
    # Documento de evidencia en almacenamiento privado. La clave es interna (nunca se expone);
    # el nombre original se guarda saneado solo para mostrarlo.
    evidence_key = models.CharField(max_length=200, blank=True, default="")
    evidence_name = models.CharField(max_length=150, blank=True, default="")
    evidence_content_type = models.CharField(max_length=50, blank=True, default="")
    evidence_size = models.PositiveIntegerField(null=True, blank=True)
    evidence_sha256 = models.CharField(max_length=64, blank=True, default="")
    confirmed_at = models.DateTimeField()
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.ACTIVE)
    cancelled_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=models.Q(hours__gt=0) & models.Q(hours__lte=24), name="timeoff_makeup_hours_range"
            ),
            models.CheckConstraint(
                condition=~models.Q(description="") | ~models.Q(evidence_key=""), name="timeoff_makeup_has_evidence"
            ),
        ]
        indexes = [models.Index(fields=["user", "status", "date"], name="timeoff_makeup_user_idx")]

    def __str__(self) -> str:
        return f"{self.date} · {self.hours} h repuestas"

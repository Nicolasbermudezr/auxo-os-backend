"""Honorarios: cuentas de cobro de los contratistas a AUXO.

Cada persona sube su cuenta de cobro (documento) para un período y el monto que cobra. Las horas trabajadas
por día las calcula el sistema: 8 h de lunes a viernes no festivos en Colombia, menos sus horas off y más sus
horas repuestas de cada día. Al enviarla se guarda una foto de sus horas off del período y de su saldo pendiente por
reponer. CEO y CTO revisan las horas y validan el monto a pagar (aprueban, ajustan o rechazan).
"""

from __future__ import annotations

from django.conf import settings
from django.db import models

from auxo.core.models import TimestampedModel, VersionedModel


class FeeInvoice(VersionedModel):
    class Status(models.TextChoices):
        SUBMITTED = "SUBMITTED", "Enviada"
        APPROVED = "APPROVED", "Aprobada"
        REJECTED = "REJECTED", "Rechazada"
        CANCELLED = "CANCELLED", "Anulada"

    class Currency(models.TextChoices):
        USD = "USD", "USD"
        COP = "COP", "COP"

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    period_start = models.DateField()
    period_end = models.DateField()
    total_hours = models.DecimalField(max_digits=7, decimal_places=2)
    amount_requested = models.DecimalField(max_digits=14, decimal_places=2)
    currency = models.CharField(max_length=3, choices=Currency.choices)
    notes = models.TextField(max_length=1000, blank=True, default="")
    # Documento de la cuenta de cobro (almacenamiento privado; la clave nunca se expone).
    document_key = models.CharField(max_length=200)
    document_name = models.CharField(max_length=150)
    document_content_type = models.CharField(max_length=50)
    document_size = models.PositiveIntegerField()
    document_sha256 = models.CharField(max_length=64)
    # Foto de permisos al enviar (las horas off pueden cambiar después; la revisión ve ambas).
    timeoff_hours_off = models.DecimalField(max_digits=7, decimal_places=2)
    timeoff_hours_made_up = models.DecimalField(max_digits=7, decimal_places=2)
    timeoff_pending_total = models.DecimalField(max_digits=7, decimal_places=2)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.SUBMITTED)
    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )
    reviewed_at = models.DateTimeField(null=True, blank=True)
    approved_amount = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True)
    review_note = models.TextField(max_length=1000, blank=True, default="")
    cancelled_at = models.DateTimeField(null=True, blank=True)
    # Pago (solo C-level, sobre una cuenta aprobada). En COP se registra la tasa USD/COP con que se cerró el
    # pago y su equivalente en dólares: es el costo real que usan los márgenes del equipo.
    paid_on = models.DateField(null=True, blank=True)
    paid_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )
    payment_fx_usd_cop = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    paid_amount_usd = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True)
    payment_note = models.CharField(max_length=300, blank=True, default="")

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=models.Q(period_end__gte=models.F("period_start")), name="fee_invoice_period_order"
            ),
            models.CheckConstraint(condition=models.Q(amount_requested__gt=0), name="fee_invoice_amount_positive"),
            models.CheckConstraint(
                condition=models.Q(approved_amount__isnull=True) | models.Q(approved_amount__gt=0),
                name="fee_invoice_approved_positive",
            ),
            models.CheckConstraint(
                condition=models.Q(reviewed_by__isnull=True) | ~models.Q(reviewed_by=models.F("user")),
                name="fee_invoice_no_self_review",
            ),
            models.CheckConstraint(
                condition=models.Q(paid_on__isnull=True) | models.Q(status="APPROVED"),
                name="fee_invoice_paid_only_approved",
            ),
            models.CheckConstraint(
                condition=models.Q(payment_fx_usd_cop__isnull=True) | models.Q(payment_fx_usd_cop__gt=0),
                name="fee_invoice_fx_positive",
            ),
        ]
        indexes = [
            models.Index(fields=["user", "status", "period_start"], name="fee_invoice_user_idx"),
            models.Index(fields=["status", "created_at"], name="fee_invoice_review_idx"),
        ]

    def __str__(self) -> str:
        return f"{self.period_start} a {self.period_end} · {self.amount_requested} {self.currency}"


class FeeInvoiceLine(TimestampedModel):
    """Horas de un día del período, calculadas por el sistema (el usuario no las digita).

    trabajadas = jornada (8 h de lunes a viernes no festivos en Colombia) - horas off + horas repuestas,
    nunca negativas. Se guarda el desglose para que la revisión vea de dónde sale cada número.
    """

    invoice = models.ForeignKey(FeeInvoice, on_delete=models.PROTECT, related_name="lines")
    date = models.DateField()
    scheduled_hours = models.DecimalField(max_digits=6, decimal_places=2, default=0)
    off_hours = models.DecimalField(max_digits=6, decimal_places=2, default=0)
    made_up_hours = models.DecimalField(max_digits=6, decimal_places=2, default=0)
    hours = models.DecimalField(max_digits=6, decimal_places=2)
    holiday = models.CharField(max_length=120, blank=True, default="")

    class Meta:
        constraints = [
            models.UniqueConstraint("invoice", "date", name="fee_line_one_per_day"),
            models.CheckConstraint(
                condition=models.Q(hours__gte=0) & models.Q(hours__lte=24), name="fee_line_worked_range"
            ),
            models.CheckConstraint(
                condition=models.Q(scheduled_hours__gte=0)
                & models.Q(off_hours__gte=0)
                & models.Q(made_up_hours__gte=0),
                name="fee_line_parts_non_negative",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.date} · {self.hours} h"

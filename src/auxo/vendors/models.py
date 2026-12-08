"""Proveedores: gastos de AUXO en Brex (Figma, GitHub, etc.) repartidos como costo entre los proyectos.

Los gastos llegan de Brex por sincronización (`GET /v1/expenses`) y por webhook (`EXPENSE_PAYMENT_UPDATED`). Se
traen todos; el CEO marca qué proveedores se reparten. El costo de un mes de los proveedores marcados se divide en
partes iguales entre los proyectos activos ese mes (con al menos una asignación que se cruce con el mes).
Solo el CEO ve esta información (`pricing.cost.view`).
"""

from __future__ import annotations

from django.conf import settings
from django.db import models

from auxo.core.models import TimestampedModel, VersionedModel


class Vendor(VersionedModel):
    """Comercio tal como lo nombra Brex (`merchant.raw_descriptor`)."""

    name = models.CharField(max_length=200)
    # Nombre normalizado (minúsculas y espacios simples): identifica al proveedor entre gastos.
    key = models.CharField(max_length=200, unique=True)
    # Lo decide el CEO: si sus gastos se reparten entre los proyectos activos del mes.
    is_project_cost = models.BooleanField(default=False)
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )

    class Meta:
        ordering = ["name"]

    def __str__(self) -> str:
        return self.name


class VendorExpense(TimestampedModel):
    """Un gasto de Brex. `brex_id` es el id del gasto en Brex (la sincronización y el webhook lo deduplican)."""

    class Source(models.TextChoices):
        SYNC = "SYNC", "Sincronización"
        WEBHOOK = "WEBHOOK", "Webhook"

    brex_id = models.CharField(max_length=100, unique=True)
    vendor = models.ForeignKey(Vendor, on_delete=models.PROTECT, related_name="expenses")
    memo = models.CharField(max_length=300, blank=True, default="")
    # Lo que AUXO paga (billing_amount de Brex). Negativo en devoluciones.
    amount = models.DecimalField(max_digits=14, decimal_places=2)
    currency = models.CharField(max_length=3)
    # Monto en la moneda del comercio (original_amount), solo informativo.
    original_amount = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True)
    original_currency = models.CharField(max_length=3, blank=True, default="")
    purchased_at = models.DateTimeField()
    # Estado del gasto en Brex (APPROVED, SETTLED, VOID…) o del pago en el webhook (PENDING, DECLINED).
    brex_status = models.CharField(max_length=30, blank=True, default="")
    # Falso si está anulado, cancelado, rechazado o dividido: no suma al costo.
    counts = models.BooleanField(default=True)
    source = models.CharField(max_length=10, choices=Source.choices)

    class Meta:
        ordering = ["-purchased_at"]
        indexes = [models.Index(fields=["purchased_at"], name="vendor_expense_purchased")]


class BrexWebhookEvent(TimestampedModel):
    """Cada evento que Brex envió al webhook con firma válida (los de firma inválida no se guardan)."""

    class Result(models.TextChoices):
        PROCESSED = "PROCESSED", "Procesado"
        IGNORED = "IGNORED", "Ignorado"
        FAILED = "FAILED", "Falló"

    # `Webhook-Id`: igual en los reintentos de Brex, así que un reintento no se procesa dos veces.
    webhook_id = models.CharField(max_length=100, unique=True)
    event_type = models.CharField(max_length=60)
    sent_at = models.DateTimeField()
    result = models.CharField(max_length=10, choices=Result.choices)
    detail = models.CharField(max_length=300, blank=True, default="")
    expense_brex_id = models.CharField(max_length=100, blank=True, default="")
    payload = models.JSONField()

    class Meta:
        ordering = ["-created_at"]
        verbose_name = "evento del webhook de Brex"
        verbose_name_plural = "eventos del webhook de Brex"

    def __str__(self) -> str:
        return f"{self.event_type} · {self.webhook_id}"


class BrexSyncRun(TimestampedModel):
    """Una sincronización de gastos con Brex (manual o programada)."""

    started_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )
    since = models.DateTimeField()
    fetched = models.PositiveIntegerField(default=0)
    created = models.PositiveIntegerField(default=0)
    updated = models.PositiveIntegerField(default=0)
    ok = models.BooleanField(default=False)
    detail = models.CharField(max_length=300, blank=True, default="")

    class Meta:
        ordering = ["-created_at"]

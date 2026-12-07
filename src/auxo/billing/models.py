"""Facturación a clientes (Administración, solo C-level).

- Al cliente se le factura lo ESTIMADO: horas estimadas de la tarea por la tarifa por hora del proyecto.
- Las horas reales (delivery.TaskTimeLog) son internas: la auditoría las compara con lo estimado y con el costo
  de cada persona para mostrar el margen o la pérdida de AUXO.
- Solo funcionalidades y mejoras entran a un desglose; los bugs no se facturan. Cada tarea se factura una vez.
- El desglose se envía a QuickBooks Online (solo AUXO LLC, USD) como factura sin enviar al cliente (borrador);
  luego se lee su saldo para saber si está pagada.
"""

from __future__ import annotations

from django.conf import settings
from django.db import models

from auxo.core.models import TimestampedModel, VersionedModel
from auxo.delivery.models import Client, Project, Task
from auxo.organization.models import Company


class ProjectRate(TimestampedModel):
    """Tarifa de venta por hora del proyecto, con fecha de vigencia (historial; rige la última vigente)."""

    project = models.ForeignKey(Project, on_delete=models.PROTECT, related_name="+")
    hourly_rate = models.DecimalField(max_digits=12, decimal_places=2)
    currency = models.CharField(max_length=3)
    valid_from = models.DateField()
    note = models.CharField(max_length=300, blank=True, default="")
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["project", "valid_from"], name="project_rate_one_per_day"),
            models.CheckConstraint(condition=models.Q(hourly_rate__gt=0), name="project_rate_positive"),
        ]

    def __str__(self) -> str:
        return f"{self.hourly_rate} {self.currency}/h desde {self.valid_from}"


class Breakdown(VersionedModel):
    """Desglose de facturación: las tareas (funcionalidades y mejoras) que se cobran en una factura."""

    class Status(models.TextChoices):
        DRAFT = "DRAFT", "Borrador"
        INVOICED = "INVOICED", "Factura creada en QuickBooks"
        CANCELLED = "CANCELLED", "Anulado"

    class PaymentStatus(models.TextChoices):
        NONE = "", "Sin factura"
        PENDING = "PENDING", "Pendiente de pago"
        PARTIAL = "PARTIAL", "Pago parcial"
        PAID = "PAID", "Pagada"
        VOIDED = "VOIDED", "Anulada en QuickBooks"

    company = models.ForeignKey(Company, on_delete=models.PROTECT, related_name="+")
    project = models.ForeignKey(Project, on_delete=models.PROTECT, related_name="+")
    number = models.PositiveIntegerField()
    title = models.CharField(max_length=200)
    currency = models.CharField(max_length=3)
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.DRAFT)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    # QuickBooks (se llenan al crear la factura y al sincronizar el estado de pago).
    qbo_invoice_id = models.CharField(max_length=40, blank=True, default="")
    qbo_doc_number = models.CharField(max_length=40, blank=True, default="")
    qbo_total = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True)
    qbo_balance = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True)
    payment_status = models.CharField(max_length=10, choices=PaymentStatus.choices, blank=True, default="")
    invoiced_at = models.DateTimeField(null=True, blank=True)
    invoiced_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )
    synced_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["project", "number"], name="breakdown_number_uniq_per_project"),
            models.UniqueConstraint(
                fields=["company", "qbo_invoice_id"],
                condition=~models.Q(qbo_invoice_id=""),
                name="breakdown_qbo_invoice_uniq",
            ),
        ]
        indexes = [models.Index(fields=["project", "status"], name="breakdown_project_status")]

    def __str__(self) -> str:
        return f"Desglose #{self.number} · {self.title}"


class BreakdownLine(TimestampedModel):
    """Una tarea facturada. Guarda una copia de horas, tarifa y monto: cambiar la tarea después no altera
    lo facturado. `active` se apaga al anular el desglose, lo que libera la tarea para otro desglose."""

    breakdown = models.ForeignKey(Breakdown, on_delete=models.PROTECT, related_name="lines")
    task = models.ForeignKey(Task, on_delete=models.PROTECT, related_name="+")
    task_number = models.PositiveIntegerField()
    task_title = models.CharField(max_length=200)
    kind = models.CharField(max_length=12, choices=Task.Kind.choices)
    hours = models.DecimalField(max_digits=7, decimal_places=2)
    hourly_rate = models.DecimalField(max_digits=12, decimal_places=2)
    # Monto calculado (horas por tarifa) o ajustado a mano con motivo.
    amount = models.DecimalField(max_digits=14, decimal_places=2)
    adjustment_reason = models.CharField(max_length=300, blank=True, default="")
    active = models.BooleanField(default=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["task"], condition=models.Q(active=True), name="breakdown_line_task_billed_once"
            ),
            models.CheckConstraint(
                condition=models.Q(kind__in=["FEATURE", "IMPROVEMENT"]), name="breakdown_line_billable_kind"
            ),
            models.CheckConstraint(
                condition=models.Q(hours__gt=0) & models.Q(hourly_rate__gt=0) & models.Q(amount__gte=0),
                name="breakdown_line_positive",
            ),
        ]

    def __str__(self) -> str:
        return f"T{self.task_number} · {self.amount}"


class QuickBooksConnection(VersionedModel):
    """Conexión OAuth de una sociedad con su compañía de QuickBooks Online.

    Los tokens se guardan cifrados (AES-GCM con la llave QBO_TOKEN_ENCRYPTION_KEY, que solo tiene el backend).
    Nunca salen del api: ninguna respuesta los incluye.
    """

    company = models.OneToOneField(Company, on_delete=models.PROTECT, related_name="+")
    environment = models.CharField(max_length=12)
    realm_id = models.CharField(max_length=40)
    access_token_enc = models.TextField()
    refresh_token_enc = models.TextField()
    access_expires_at = models.DateTimeField()
    refresh_expires_at = models.DateTimeField(null=True, blank=True)
    service_item_id = models.CharField(max_length=40, blank=True, default="")
    connected_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")

    def __str__(self) -> str:
        return f"QuickBooks ({self.environment}) · {self.company}"


class QuickBooksAuthAttempt(TimestampedModel):
    """`state` del flujo OAuth: de un solo uso, ligado a quien lo inició y con vencimiento."""

    state_hash = models.CharField(max_length=64, unique=True)
    company = models.ForeignKey(Company, on_delete=models.PROTECT, related_name="+")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    expires_at = models.DateTimeField()
    consumed_at = models.DateTimeField(null=True, blank=True)


class CustomerLink(TimestampedModel):
    """Cliente de AUXO OS ↔ cliente (Customer) de QuickBooks."""

    client = models.ForeignKey(Client, on_delete=models.PROTECT, related_name="+")
    realm_id = models.CharField(max_length=40)
    qbo_customer_id = models.CharField(max_length=40)
    display_name = models.CharField(max_length=200)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["client", "realm_id"], name="customer_link_uniq")]

    def __str__(self) -> str:
        return f"{self.client} → {self.qbo_customer_id}"

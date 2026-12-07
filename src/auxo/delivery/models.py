"""Clientes, proyectos y funcionalidades (docs/04-modelo-datos.md §3)."""

from __future__ import annotations

from typing import Any

from django.conf import settings
from django.db import models
from django.db.models.functions import Lower

from auxo.core.models import TimestampedModel, VersionedModel
from auxo.delivery import client_codes
from auxo.organization.models import Company


class Client(VersionedModel):
    class Status(models.TextChoices):
        ACTIVE = "ACTIVE", "Activo"
        INACTIVE = "INACTIVE", "Inactivo"

    company = models.ForeignKey(Company, on_delete=models.PROTECT, related_name="clients")
    name = models.CharField(max_length=200)
    # Código corto generado del nombre al crear (client_codes.py); no editable, único por sociedad.
    code = models.CharField(max_length=6)
    tax_id = models.CharField(max_length=50, blank=True, default="")
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.ACTIVE)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")

    class Meta:
        constraints = [
            models.UniqueConstraint("company", Lower("name"), name="client_name_uniq_per_company"),
            models.UniqueConstraint(fields=["company", "code"], name="client_code_uniq_per_company"),
        ]

    def save(self, *args: Any, **kwargs: Any) -> None:
        # Cualquier vía de alta (servicio, admin, comandos) obtiene código; el servicio ya lo trae resuelto.
        if not self.code:
            taken = Client.objects.filter(company_id=self.company_id).values_list("code", flat=True)
            self.code = client_codes.generate(self.name, taken)
        super().save(*args, **kwargs)

    def __str__(self) -> str:
        return self.name


class Project(VersionedModel):
    class BillingModel(models.TextChoices):
        FIXED_PRICE = "FIXED_PRICE", "Precio cerrado por funcionalidad"
        HOURLY = "HOURLY", "Por horas"
        MIXED = "MIXED", "Mixto"

    class Status(models.TextChoices):
        ACTIVE = "ACTIVE", "Activo"
        ON_HOLD = "ON_HOLD", "En pausa"
        CLOSED = "CLOSED", "Cerrado"

    company = models.ForeignKey(Company, on_delete=models.PROTECT, related_name="projects")
    # La sociedad del cliente debe coincidir con la del proyecto (validado en services.create_project).
    client = models.ForeignKey(Client, on_delete=models.PROTECT, related_name="projects")
    name = models.CharField(max_length=200)
    code = models.CharField(max_length=12)
    billing_model = models.CharField(max_length=12, choices=BillingModel.choices)
    currency = models.CharField(max_length=3)
    leader = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.ACTIVE)
    start_date = models.DateField(null=True, blank=True)
    target_end_date = models.DateField(null=True, blank=True)
    next_feature_number = models.PositiveIntegerField(default=1)
    next_task_number = models.PositiveIntegerField(default=1)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")

    class Meta:
        constraints = [
            models.UniqueConstraint("company", "code", name="project_code_uniq_per_company"),
            models.CheckConstraint(
                condition=models.Q(code__regex=r"^[A-Z][A-Z0-9-]{1,11}$"), name="project_code_format"
            ),
            models.CheckConstraint(condition=models.Q(currency__regex=r"^[A-Z]{3}$"), name="project_currency_iso4217"),
            models.CheckConstraint(
                condition=models.Q(start_date__isnull=True)
                | models.Q(target_end_date__isnull=True)
                | models.Q(target_end_date__gte=models.F("start_date")),
                name="project_dates_order",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.code} — {self.name}"


class Feature(VersionedModel):
    class Status(models.TextChoices):
        REGISTERED = "REGISTERED", "Registrada"
        ESTIMATING = "ESTIMATING", "En estimación"
        PRICE_PENDING = "PRICE_PENDING", "Precio pendiente de aprobación"
        PRICE_APPROVED = "PRICE_APPROVED", "Precio aprobado"
        CLIENT_ACCEPTED = "CLIENT_ACCEPTED", "Aceptada por el cliente"
        CLIENT_REJECTED = "CLIENT_REJECTED", "Rechazada por el cliente"
        IN_PROGRESS = "IN_PROGRESS", "En desarrollo"
        IN_QA = "IN_QA", "En QA"
        ON_HOLD = "ON_HOLD", "En pausa"
        DELIVERED = "DELIVERED", "Entregada"
        CLOSED = "CLOSED", "Cerrada"
        CANCELLED = "CANCELLED", "Cancelada"

    class SourceChannel(models.TextChoices):
        EMAIL = "EMAIL", "Correo"
        WHATSAPP = "WHATSAPP", "WhatsApp"
        MEETING = "MEETING", "Reunión"
        SLACK = "SLACK", "Slack"
        OTHER = "OTHER", "Otro"

    class Priority(models.TextChoices):
        LOW = "LOW", "Baja"
        MEDIUM = "MEDIUM", "Media"
        HIGH = "HIGH", "Alta"
        URGENT = "URGENT", "Urgente"

    company = models.ForeignKey(Company, on_delete=models.PROTECT, related_name="+")
    project = models.ForeignKey(Project, on_delete=models.PROTECT, related_name="features")
    number = models.PositiveIntegerField()
    title = models.CharField(max_length=200)
    summary = models.TextField(max_length=5000, blank=True, default="")
    source_channel = models.CharField(max_length=10, choices=SourceChannel.choices)
    source_reference = models.CharField(max_length=300, blank=True, default="")
    requested_at = models.DateTimeField()
    priority = models.CharField(max_length=10, choices=Priority.choices, default=Priority.MEDIUM)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.REGISTERED)
    due_date = models.DateField(null=True, blank=True)
    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")

    class Meta:
        constraints = [models.UniqueConstraint("project", "number", name="feature_number_uniq_per_project")]
        indexes = [models.Index(fields=["company", "project", "status"], name="feature_company_project_status")]

    def __str__(self) -> str:
        return f"#{self.number} {self.title}"


class Task(VersionedModel):
    """Tarea del tablero Kanban del proyecto. Opcionalmente ligada a una funcionalidad del mismo proyecto.

    El flujo es libre entre columnas (a diferencia de las funcionalidades, que tienen reglas de negocio).
    `position` ordena las tarjetas dentro de cada columna.
    """

    class Status(models.TextChoices):
        TODO = "TODO", "Por hacer"
        IN_PROGRESS = "IN_PROGRESS", "En curso"
        IN_REVIEW = "IN_REVIEW", "En revisión"
        DONE = "DONE", "Hecho"

    class Kind(models.TextChoices):
        # Solo funcionalidades y mejoras se facturan al cliente (desglose de facturación); los bugs no.
        FEATURE = "FEATURE", "Funcionalidad"
        IMPROVEMENT = "IMPROVEMENT", "Mejora"
        BUG = "BUG", "Bug"

    company = models.ForeignKey(Company, on_delete=models.PROTECT, related_name="+")
    project = models.ForeignKey(Project, on_delete=models.PROTECT, related_name="tasks")
    kind = models.CharField(max_length=12, choices=Kind.choices, default=Kind.FEATURE)
    # Horas estimadas: base de lo que se le factura al cliente (horas estimadas x tarifa del proyecto).
    estimated_hours = models.DecimalField(max_digits=7, decimal_places=2, null=True, blank=True)
    # Debe pertenecer al mismo proyecto (validado en services).
    feature = models.ForeignKey(Feature, on_delete=models.PROTECT, null=True, blank=True, related_name="tasks")
    number = models.PositiveIntegerField()
    title = models.CharField(max_length=200)
    description = models.TextField(max_length=5000, blank=True, default="")
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.TODO)
    position = models.PositiveIntegerField(default=0)
    priority = models.CharField(max_length=10, choices=Feature.Priority.choices, default=Feature.Priority.MEDIUM)
    due_date = models.DateField(null=True, blank=True)
    assignee = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")

    class Meta:
        constraints = [
            models.UniqueConstraint("project", "number", name="task_number_uniq_per_project"),
            models.CheckConstraint(
                condition=models.Q(estimated_hours__isnull=True) | models.Q(estimated_hours__gt=0),
                name="task_estimated_hours_positive",
            ),
        ]
        indexes = [models.Index(fields=["project", "status", "position"], name="task_board_idx")]

    def __str__(self) -> str:
        return f"T{self.number} {self.title}"


class TaskTimeLog(TimestampedModel):
    """Horas reales dedicadas a una tarea. Solo uso interno: no se facturan (se factura lo estimado)."""

    task = models.ForeignKey(Task, on_delete=models.PROTECT, related_name="time_logs")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    work_date = models.DateField()
    hours = models.DecimalField(max_digits=5, decimal_places=2)
    note = models.CharField(max_length=300, blank=True, default="")

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=models.Q(hours__gt=0) & models.Q(hours__lte=24), name="task_time_log_hours_range"
            )
        ]
        indexes = [models.Index(fields=["task", "work_date"], name="task_time_log_task_date")]

    def __str__(self) -> str:
        return f"{self.hours} h · {self.work_date}"


class FeatureStatusChange(TimestampedModel):
    """Historial de estados de una funcionalidad (visible para quien ve el proyecto)."""

    feature = models.ForeignKey(Feature, on_delete=models.PROTECT, related_name="status_changes")
    from_status = models.CharField(max_length=20, blank=True, default="")
    to_status = models.CharField(max_length=20, choices=Feature.Status.choices)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    note = models.TextField(max_length=1000, blank=True, default="")

    def __str__(self) -> str:
        return f"{self.from_status or '∅'} → {self.to_status}"

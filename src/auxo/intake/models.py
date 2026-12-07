"""Peticiones de clientes (Operación): la entrada cruda de lo que pide un cliente para un proyecto.

El PM la registra con su evidencia (archivos subidos o vinculados desde Google Drive), la analiza, la estima con
tareas del tablero del proyecto (cada una con horas estimadas) y lleva su estado hasta la entrega:

    Recibida → En análisis → En estimación → Estimada → Aprobada por el cliente → En ejecución → Entregada
    (Esperando al cliente desde los estados abiertos de análisis; Rechazada por el cliente; Cancelada)

Solo PM (en sus proyectos), CTO y CEO (`delivery.request.manage`).
"""

from __future__ import annotations

from django.conf import settings
from django.db import models

from auxo.core.models import TimestampedModel, VersionedModel
from auxo.delivery.models import Feature, Project, Task
from auxo.organization.models import Company


class ClientRequest(VersionedModel):
    class Status(models.TextChoices):
        RECEIVED = "RECEIVED", "Recibida"
        ANALYSIS = "ANALYSIS", "En análisis"
        WAITING_CLIENT = "WAITING_CLIENT", "Esperando al cliente"
        ESTIMATING = "ESTIMATING", "En estimación"
        ESTIMATED = "ESTIMATED", "Estimada"
        APPROVED = "APPROVED", "Aprobada por el cliente"
        IN_PROGRESS = "IN_PROGRESS", "En ejecución"
        DELIVERED = "DELIVERED", "Entregada"
        REJECTED = "REJECTED", "Rechazada por el cliente"
        CANCELLED = "CANCELLED", "Cancelada"

    company = models.ForeignKey(Company, on_delete=models.PROTECT, related_name="+")
    project = models.ForeignKey(Project, on_delete=models.PROTECT, related_name="+")
    number = models.PositiveIntegerField()
    title = models.CharField(max_length=200)
    description = models.TextField(max_length=10000, blank=True, default="")
    source_channel = models.CharField(max_length=10, choices=Feature.SourceChannel.choices)
    # Quién la pidió del lado del cliente (nombre, cargo o correo): texto libre.
    requested_by = models.CharField(max_length=200, blank=True, default="")
    requested_at = models.DateField()
    priority = models.CharField(max_length=10, choices=Feature.Priority.choices, default=Feature.Priority.MEDIUM)
    due_date = models.DateField(null=True, blank=True)
    status = models.CharField(max_length=16, choices=Status.choices, default=Status.RECEIVED)
    owner = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )
    # Horas estimadas al pasar a «Estimada» (lo que se le presentó al cliente); las tareas pueden cambiar después.
    estimated_hours = models.DecimalField(max_digits=8, decimal_places=2, null=True, blank=True)
    estimated_at = models.DateTimeField(null=True, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")

    class Meta:
        constraints = [
            models.UniqueConstraint("project", "number", name="client_request_number_uniq_per_project"),
            models.CheckConstraint(
                condition=models.Q(estimated_hours__isnull=True) | models.Q(estimated_hours__gt=0),
                name="client_request_estimate_positive",
            ),
        ]
        indexes = [models.Index(fields=["project", "status"], name="client_request_project_status")]

    def __str__(self) -> str:
        return f"P-{self.number} {self.title}"


class RequestStatusChange(TimestampedModel):
    """Historial de estados de la petición (quién, cuándo y por qué)."""

    request = models.ForeignKey(ClientRequest, on_delete=models.PROTECT, related_name="status_changes")
    from_status = models.CharField(max_length=16, blank=True, default="")
    to_status = models.CharField(max_length=16, choices=ClientRequest.Status.choices)
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    note = models.TextField(max_length=1000, blank=True, default="")


class RequestEvidence(TimestampedModel):
    """Evidencia de la petición: un archivo subido (almacenamiento privado) o uno vinculado de Google Drive."""

    class Kind(models.TextChoices):
        FILE = "FILE", "Archivo"
        GOOGLE = "GOOGLE", "Google Drive"

    request = models.ForeignKey(ClientRequest, on_delete=models.PROTECT, related_name="evidence")
    kind = models.CharField(max_length=6, choices=Kind.choices)
    name = models.CharField(max_length=200)
    description = models.CharField(max_length=300, blank=True, default="")
    # Archivo subido (la clave nunca se expone).
    file_key = models.CharField(max_length=200, blank=True, default="")
    content_type = models.CharField(max_length=100, blank=True, default="")
    size = models.PositiveIntegerField(null=True, blank=True)
    sha256 = models.CharField(max_length=64, blank=True, default="")
    # Vinculado de Google: id del archivo y su enlace (construido por el api, siempre de Google).
    google_file_id = models.CharField(max_length=200, blank=True, default="")
    url = models.URLField(max_length=500, blank=True, default="")
    added_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=(models.Q(kind="FILE") & ~models.Q(file_key="") & models.Q(google_file_id=""))
                | (models.Q(kind="GOOGLE") & models.Q(file_key="") & ~models.Q(google_file_id="")),
                name="request_evidence_kind_consistent",
            ),
        ]


class RequestTask(TimestampedModel):
    """Tarea del tablero del proyecto asociada a la petición. Una tarea pertenece a lo sumo a una petición."""

    request = models.ForeignKey(ClientRequest, on_delete=models.PROTECT, related_name="task_links")
    task = models.OneToOneField(Task, on_delete=models.PROTECT, related_name="+")
    added_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")

"""Documentación de proyectos (estilo Notion) conectada con Google Drive.

- **Páginas** (`DocPage`): documentos propios de AUXO por proyecto, anidables (página dentro de página), con
  contenido en bloques (JSON del editor). Tipos: técnica, producto, reunión, general. Las lee y edita todo el
  que ve el proyecto (equipo asignado y Dirección); con el proyecto cerrado quedan de solo lectura.
- **Versiones** (`DocPageVersion`): historial para ver y restaurar. Se agrupan las ediciones seguidas de una
  misma persona (una versión cada 10 minutos como máximo).
- **Google Drive**: cada persona conecta su propia cuenta de Google Workspace con el permiso mínimo
  `drive.file` (AUXO solo ve archivos que crea o que la persona elige). Una página se puede publicar como
  Google Doc (y volver a publicar para actualizarlo); los Google Docs existentes se vinculan al proyecto, se
  abren en modo edición dentro de AUXO y su contenido se puede importar a una página.
"""

from __future__ import annotations

from django.conf import settings
from django.db import models

from auxo.core.models import TimestampedModel, VersionedModel
from auxo.delivery.models import Project


class DocPage(VersionedModel):
    class Kind(models.TextChoices):
        TECHNICAL = "TECHNICAL", "Técnica"
        PRODUCT = "PRODUCT", "Producto"
        MEETING = "MEETING", "Reunión"
        GENERAL = "GENERAL", "General"

    project = models.ForeignKey(Project, on_delete=models.PROTECT, related_name="+")
    parent = models.ForeignKey("self", null=True, blank=True, on_delete=models.PROTECT, related_name="children")
    title = models.CharField(max_length=200)
    icon = models.CharField(max_length=16, blank=True, default="")
    kind = models.CharField(max_length=10, choices=Kind.choices, default=Kind.GENERAL)
    content = models.JSONField(default=dict)
    position = models.PositiveIntegerField(default=0)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    updated_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    archived_at = models.DateTimeField(null=True, blank=True)
    # Google Doc publicado desde esta página (lo actualiza «Publicar en Drive»).
    drive_file_id = models.CharField(max_length=200, blank=True, default="")
    drive_url = models.URLField(max_length=500, blank=True, default="")
    drive_published_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        indexes = [models.Index(fields=["project", "parent", "position"], name="doc_page_tree")]

    def __str__(self) -> str:
        return self.title


class DocPageVersion(TimestampedModel):
    page = models.ForeignKey(DocPage, on_delete=models.CASCADE, related_name="versions")
    number = models.PositiveIntegerField()
    title = models.CharField(max_length=200)
    content = models.JSONField(default=dict)
    author = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")

    class Meta:
        constraints = [models.UniqueConstraint(fields=["page", "number"], name="doc_version_number_once")]


class DriveLink(TimestampedModel):
    """Archivo de Google Drive vinculado al proyecto (elegido con el selector de Google o publicado desde AUXO)."""

    project = models.ForeignKey(Project, on_delete=models.PROTECT, related_name="+")
    file_id = models.CharField(max_length=200)
    name = models.CharField(max_length=300)
    mime_type = models.CharField(max_length=120)
    web_view_link = models.URLField(max_length=500)
    icon_link = models.URLField(max_length=500, blank=True, default="")
    linked_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")

    class Meta:
        constraints = [models.UniqueConstraint(fields=["project", "file_id"], name="drive_link_once")]


class GoogleDriveConnection(TimestampedModel):
    """Cuenta de Google conectada por una persona. Tokens cifrados (AES-256-GCM); nunca salen del backend,
    salvo un access token corto (1 h, `drive.file`) que el selector de Google necesita en el navegador."""

    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+")
    google_email = models.EmailField()
    access_token_enc = models.TextField()
    refresh_token_enc = models.TextField()
    access_expires_at = models.DateTimeField()
    scopes = models.CharField(max_length=500)


class DriveAuthAttempt(TimestampedModel):
    """`state` de OAuth (solo su hash), de un solo uso, ligado a la persona que inició la conexión."""

    state_hash = models.CharField(max_length=64, unique=True)
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="+")
    project = models.ForeignKey(Project, null=True, blank=True, on_delete=models.CASCADE, related_name="+")
    expires_at = models.DateTimeField()
    consumed_at = models.DateTimeField(null=True, blank=True)

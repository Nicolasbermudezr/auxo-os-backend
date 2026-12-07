from __future__ import annotations

from django.db import models

from auxo.core.ids import uuid7


class TimestampedModel(models.Model):
    """Base de toda entidad: UUID v7 como clave primaria y marcas de tiempo."""

    id = models.UUIDField(primary_key=True, default=uuid7, editable=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        abstract = True


class VersionedModel(TimestampedModel):
    """Agregado editable con concurrencia optimista (`If-Match` / columna `version`)."""

    version = models.PositiveIntegerField(default=1)

    class Meta:
        abstract = True

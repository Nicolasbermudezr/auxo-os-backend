"""Almacenamiento privado de documentos subidos por usuarios (evidencias, cuentas de cobro).

Controles:
- Tipo detectado por la firma del archivo (magic bytes), no por la extensión ni por el Content-Type del cliente.
- Solo PDF, PNG y JPEG; tamaño máximo configurable (5 MB por defecto).
- Nombre en disco aleatorio (`<prefijo>/<usuario>/<uuid7>.<ext>`); el nombre original solo se muestra, saneado.
- Fuera de cualquier ruta servida públicamente: se descarga por el api tras verificar al dueño.
"""

from __future__ import annotations

import hashlib
import re
import unicodedata
from dataclasses import dataclass
from typing import IO
from uuid import UUID

from django.conf import settings
from django.core.files.base import File
from django.core.files.storage import FileSystemStorage, Storage
from django.core.files.uploadedfile import UploadedFile
from django.http import FileResponse

from auxo.core.ids import uuid7

_SIGNATURES: tuple[tuple[bytes, str, str], ...] = (
    (b"%PDF-", "application/pdf", "pdf"),
    (b"\x89PNG\r\n\x1a\n", "image/png", "png"),
    (b"\xff\xd8\xff", "image/jpeg", "jpg"),
)


class InvalidEvidence(ValueError):
    pass


@dataclass(frozen=True)
class StoredEvidence:
    key: str
    name: str
    content_type: str
    size: int
    sha256: str


def storage() -> Storage:
    return FileSystemStorage(location=settings.AUXO_EVIDENCE_ROOT)


def _detect(head: bytes) -> tuple[str, str]:
    for signature, content_type, extension in _SIGNATURES:
        if head.startswith(signature):
            return content_type, extension
    raise InvalidEvidence("El documento debe ser PDF, PNG o JPG.")


def safe_display_name(name: str, extension: str) -> str:
    base = unicodedata.normalize("NFKC", name.replace("\\", "/").rsplit("/", 1)[-1])
    base = re.sub(r"[^\w.\- ]", "_", base).strip(" .") or "evidencia"
    stem = base.rsplit(".", 1)[0][:120] if "." in base else base[:120]
    return f"{stem}.{extension}"


IMAGE_TYPES = frozenset({"image/png", "image/jpeg"})


def save(
    upload: UploadedFile,
    owner_id: UUID,
    *,
    prefix: str = "",
    allowed: frozenset[str] | None = None,
    max_bytes: int | None = None,
) -> StoredEvidence:
    """Guarda el archivo. `allowed` restringe los tipos (p. ej. `IMAGE_TYPES`); `max_bytes`, el tamaño."""
    size = upload.size or 0
    limit = max_bytes or settings.AUXO_EVIDENCE_MAX_BYTES
    if size <= 0:
        raise InvalidEvidence("El documento está vacío.")
    if size > limit:
        raise InvalidEvidence(f"El documento supera el tamaño máximo de {limit // (1024 * 1024)} MB.")
    upload.seek(0)
    content_type, extension = _detect(upload.read(16))
    if allowed is not None and content_type not in allowed:
        only_images = allowed <= IMAGE_TYPES
        raise InvalidEvidence("La imagen debe ser PNG o JPG." if only_images else "Tipo de archivo no permitido.")
    upload.seek(0)
    digest = hashlib.sha256()
    for chunk in upload.chunks():
        digest.update(chunk)
    upload.seek(0)
    folder = f"{prefix}/{owner_id}" if prefix else str(owner_id)
    key = storage().save(f"{folder}/{uuid7()}.{extension}", File(upload))
    return StoredEvidence(
        key=key,
        name=safe_display_name(upload.name or "", extension),
        content_type=content_type,
        size=size,
        sha256=digest.hexdigest(),
    )


def open_file(key: str) -> IO[bytes]:
    return storage().open(key, "rb")


def download(key: str, *, name: str, content_type: str) -> FileResponse:
    """Respuesta de descarga de un archivo privado (quien llama ya verificó el acceso): siempre como adjunto, sin
    que el navegador lo interprete ni que nada intermedio lo guarde."""
    response = FileResponse(open_file(key), as_attachment=True, filename=name, content_type=content_type)
    response["X-Content-Type-Options"] = "nosniff"
    response["Content-Security-Policy"] = "default-src 'none'"
    response["Cache-Control"] = "private, no-store"
    return response


def delete(key: str) -> None:
    storage().delete(key)

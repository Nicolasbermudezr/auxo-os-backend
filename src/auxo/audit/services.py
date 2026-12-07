from __future__ import annotations

import hashlib
from typing import Any
from uuid import UUID

from django.conf import settings

from auxo.audit.models import AuditEvent
from auxo.core.middleware import current_request_id

_SECRET_WORDS = ("password", "token", "secret", "verifier", "authorization")
_SECRET_KEYS = {"code"}


def _sanitize(changes: dict[str, Any]) -> dict[str, Any]:
    """Elimina cualquier clave que parezca un secreto antes de persistir."""
    clean: dict[str, Any] = {}
    for key, value in changes.items():
        lowered = key.lower()
        if lowered in _SECRET_KEYS or any(word in lowered for word in _SECRET_WORDS):
            clean[key] = "[omitido]"
        elif isinstance(value, dict):
            clean[key] = _sanitize(value)
        else:
            clean[key] = value
    return clean


def hash_ip(ip: str | None) -> str:
    if not ip:
        return ""
    return hashlib.sha256(f"{settings.SECRET_KEY}:{ip}".encode()).hexdigest()


def record(
    action: str,
    *,
    actor_id: UUID | None,
    actor_type: str = AuditEvent.ActorType.USER,
    entity_type: str = "",
    entity_id: str | UUID = "",
    company_id: UUID | None = None,
    changes: dict[str, Any] | None = None,
    justification: str = "",
    ip: str | None = None,
) -> AuditEvent:
    """Registra un evento de auditoría. Debe llamarse dentro de la misma transacción que el cambio."""
    return AuditEvent.objects.create(
        action=action,
        actor_id=actor_id,
        actor_type=actor_type if actor_id else AuditEvent.ActorType.ANONYMOUS,
        entity_type=entity_type,
        entity_id=str(entity_id) if entity_id else "",
        company_id=company_id,
        changes=_sanitize(changes or {}),
        justification=justification,
        request_id=current_request_id(),
        ip_hash=hash_ip(ip),
    )

"""Errores en formato RFC 9457 (application/problem+json), sin detalles internos."""

from __future__ import annotations

import logging
from typing import Any

from rest_framework import exceptions, status
from rest_framework.response import Response
from rest_framework.views import exception_handler

from auxo.core.middleware import current_request_id

logger = logging.getLogger(__name__)

PROBLEM_CONTENT_TYPE = "application/problem+json"
_TYPE_BASE = "https://errors.auxo.co/"


class ProblemError(exceptions.APIException):
    """Error de negocio con un tipo estable que el frontend puede interpretar."""

    def __init__(self, slug: str, title: str, http_status: int, detail: str | None = None) -> None:
        self.slug = slug
        self.title = title
        self.status_code = http_status
        super().__init__(detail=detail or title)


class ReauthenticationRequired(ProblemError):
    def __init__(self) -> None:
        super().__init__(
            "reauthentication-required",
            "Se requiere volver a iniciar sesión para esta acción",
            status.HTTP_401_UNAUTHORIZED,
        )


class ConflictError(ProblemError):
    def __init__(self, detail: str) -> None:
        super().__init__("conflict", "Conflicto con el estado actual", status.HTTP_409_CONFLICT, detail)


class NotFound(ProblemError):
    """No existe o quien pregunta no puede verlo (no se distingue, para no revelar qué existe)."""

    def __init__(self) -> None:
        super().__init__("not-found", "Recurso no encontrado", status.HTTP_404_NOT_FOUND)


class Forbidden(ProblemError):
    def __init__(self, detail: str | None = None) -> None:
        super().__init__("forbidden", "No tiene permiso para esta acción", status.HTTP_403_FORBIDDEN, detail)


_DEFAULT_SLUGS = {
    400: ("validation-error", "Datos inválidos"),
    401: ("unauthenticated", "Autenticación requerida"),
    403: ("forbidden", "No tiene permiso para esta acción"),
    404: ("not-found", "Recurso no encontrado"),
    405: ("method-not-allowed", "Método no permitido"),
    409: ("conflict", "Conflicto con el estado actual"),
    412: ("precondition-failed", "El recurso cambió; recargue e intente de nuevo"),
    415: ("unsupported-media-type", "Tipo de contenido no soportado"),
    429: ("too-many-requests", "Demasiadas solicitudes"),
}


def _field_errors(detail: Any, prefix: str = "") -> list[dict[str, str]]:
    errors: list[dict[str, str]] = []
    if isinstance(detail, dict):
        for key, value in detail.items():
            errors.extend(_field_errors(value, f"{prefix}.{key}" if prefix else str(key)))
    elif isinstance(detail, list):
        for item in detail:
            errors.extend(_field_errors(item, prefix))
    else:
        errors.append({"field": prefix or "non_field", "message": str(detail)})
    return errors


def problem_exception_handler(exc: Exception, context: dict[str, Any]) -> Response | None:
    response = exception_handler(exc, context)
    if response is None:
        # Excepción no controlada: se registra y se responde genéricamente.
        logger.exception("Error no controlado")
        response = Response(status=status.HTTP_500_INTERNAL_SERVER_ERROR)
        slug, title = "internal-error", "Error interno"
        detail: str | None = None
    elif isinstance(exc, ProblemError):
        slug, title, detail = exc.slug, exc.title, str(exc.detail)
    else:
        slug, title = _DEFAULT_SLUGS.get(response.status_code, ("error", "Error"))
        detail = None  # No se reenvía el texto interno de DRF/Django.

    body: dict[str, Any] = {
        "type": _TYPE_BASE + slug,
        "title": title,
        "status": response.status_code,
        "request_id": current_request_id(),
    }
    if detail:
        body["detail"] = detail
    if response.status_code == 400 and isinstance(exc, exceptions.ValidationError):
        body["errors"] = _field_errors(exc.detail)

    response.data = body
    response.content_type = PROBLEM_CONTENT_TYPE
    return response

"""Concurrencia optimista: `ETag` en lecturas e `If-Match` obligatorio en modificaciones."""

from __future__ import annotations

from rest_framework import status
from rest_framework.request import Request

from auxo.core.errors import ProblemError


class PreconditionRequired(ProblemError):
    def __init__(self) -> None:
        super().__init__(
            "precondition-required",
            "Falta la versión del recurso (If-Match)",
            status.HTTP_428_PRECONDITION_REQUIRED,
        )


class PreconditionFailed(ProblemError):
    def __init__(self) -> None:
        super().__init__(
            "precondition-failed",
            "El recurso cambió; recargue e intente de nuevo",
            status.HTTP_412_PRECONDITION_FAILED,
        )


def etag(version: int) -> str:
    return f'"{version}"'


def expected_version(request: Request) -> int:
    """Versión que el cliente cree vigente, leída de `If-Match`."""
    raw = str(request.META.get("HTTP_IF_MATCH", "")).strip()
    if not raw:
        raise PreconditionRequired()
    raw = raw.removeprefix("W/").strip('"')
    if not raw.isdigit() or len(raw) > 9:
        raise PreconditionFailed()
    return int(raw)


def check_version(current: int, expected: int) -> None:
    if current != expected:
        raise PreconditionFailed()

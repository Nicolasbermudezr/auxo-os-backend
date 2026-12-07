"""Peticiones de clientes: PM en sus proyectos, CTO y CEO (`delivery.request.manage`). El servicio filtra por
alcance; aquí solo se exige tener el permiso en algún proyecto."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from django.http import FileResponse
from rest_framework import status
from rest_framework.exceptions import ValidationError
from rest_framework.parsers import JSONParser, MultiPartParser
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from auxo.access.permissions import require
from auxo.access.roles import Perm
from auxo.core import private_files
from auxo.core.concurrency import etag, expected_version
from auxo.core.http import client_ip
from auxo.identity.authentication import request_user
from auxo.intake import services
from auxo.intake.serializers import (
    FileEvidenceIn,
    GoogleEvidenceIn,
    LinkTaskIn,
    RequestIn,
    RequestUpdateIn,
    TaskIn,
    TransitionIn,
)

_PM = require(Perm.REQUEST_MANAGE, any_scope=True)


def _uuid(raw: str, field: str) -> UUID | None:
    if not raw:
        return None
    try:
        return UUID(raw)
    except ValueError as exc:
        raise ValidationError({field: "Identificador inválido."}) from exc


def _detail(request: Request, request_id: UUID, http_status: int = status.HTTP_200_OK) -> Response:
    data: dict[str, Any] = services.detail(actor=request_user(request), request_id=request_id)
    response = Response(data, status=http_status)
    response["ETag"] = etag(data["version"])
    return response


class RequestsView(APIView):
    """GET `?project=&status=(OPEN|<estado>)&owner=`: peticiones visibles. POST: registrar una."""

    permission_classes = [_PM]

    def get(self, request: Request) -> Response:
        q = request.query_params
        return Response(
            services.list_requests(
                actor=request_user(request),
                project_id=_uuid(q.get("project", ""), "project"),
                status_filter=q.get("status", ""),
                owner_id=_uuid(q.get("owner", ""), "owner"),
            )
        )

    def post(self, request: Request) -> Response:
        data = RequestIn(data=request.data)
        data.is_valid(raise_exception=True)
        v = dict(data.validated_data)
        req = services.create_request(
            actor=request_user(request), project_id=v.pop("project_id"), data=v, ip=client_ip(request)
        )
        return _detail(request, req.id, status.HTTP_201_CREATED)


class RequestDetailView(APIView):
    permission_classes = [_PM]

    def get(self, request: Request, request_id: UUID) -> Response:
        return _detail(request, request_id)

    def put(self, request: Request, request_id: UUID) -> Response:
        data = RequestUpdateIn(data=request.data)
        data.is_valid(raise_exception=True)
        services.update_request(
            actor=request_user(request),
            request_id=request_id,
            expected_version=expected_version(request),
            data=dict(data.validated_data),
            ip=client_ip(request),
        )
        return _detail(request, request_id)


class TransitionView(APIView):
    permission_classes = [_PM]

    def post(self, request: Request, request_id: UUID) -> Response:
        data = TransitionIn(data=request.data)
        data.is_valid(raise_exception=True)
        services.transition(
            actor=request_user(request),
            request_id=request_id,
            expected_version=expected_version(request),
            to=data.validated_data["to"],
            note=data.validated_data["note"],
            ip=client_ip(request),
        )
        return _detail(request, request_id)


class FileEvidenceView(APIView):
    permission_classes = [_PM]
    parser_classes = [MultiPartParser]

    def post(self, request: Request, request_id: UUID) -> Response:
        data = FileEvidenceIn(data=request.data)
        data.is_valid(raise_exception=True)
        services.add_file_evidence(
            actor=request_user(request),
            request_id=request_id,
            upload=data.validated_data["file"],
            description=data.validated_data["description"],
            ip=client_ip(request),
        )
        return _detail(request, request_id, status.HTTP_201_CREATED)


class GoogleEvidenceView(APIView):
    permission_classes = [_PM]
    parser_classes = [JSONParser]

    def post(self, request: Request, request_id: UUID) -> Response:
        data = GoogleEvidenceIn(data=request.data)
        data.is_valid(raise_exception=True)
        services.add_google_evidence(
            actor=request_user(request), request_id=request_id, ip=client_ip(request), **data.validated_data
        )
        return _detail(request, request_id, status.HTTP_201_CREATED)


class EvidenceView(APIView):
    """GET: descarga del archivo (siempre como adjunto). DELETE: quitar la evidencia."""

    permission_classes = [_PM]

    def get(self, request: Request, evidence_id: UUID) -> FileResponse:
        ev = services.evidence_file(actor=request_user(request), evidence_id=evidence_id)
        return private_files.download(ev.file_key, name=ev.name, content_type=ev.content_type)

    def delete(self, request: Request, evidence_id: UUID) -> Response:
        services.remove_evidence(actor=request_user(request), evidence_id=evidence_id, ip=client_ip(request))
        return Response(status=status.HTTP_204_NO_CONTENT)


class TasksView(APIView):
    """POST: crea la tarea en el tablero y la asocia. POST `link`: asocia una tarea existente."""

    permission_classes = [_PM]

    def post(self, request: Request, request_id: UUID) -> Response:
        data = TaskIn(data=request.data)
        data.is_valid(raise_exception=True)
        services.create_task(
            actor=request_user(request), request_id=request_id, data=dict(data.validated_data), ip=client_ip(request)
        )
        return _detail(request, request_id, status.HTTP_201_CREATED)


class LinkTaskView(APIView):
    permission_classes = [_PM]

    def post(self, request: Request, request_id: UUID) -> Response:
        data = LinkTaskIn(data=request.data)
        data.is_valid(raise_exception=True)
        services.link_task(
            actor=request_user(request),
            request_id=request_id,
            task_id=data.validated_data["task_id"],
            ip=client_ip(request),
        )
        return _detail(request, request_id)


class TaskLinkView(APIView):
    permission_classes = [_PM]

    def delete(self, request: Request, request_id: UUID, task_id: UUID) -> Response:
        services.unlink_task(actor=request_user(request), request_id=request_id, task_id=task_id, ip=client_ip(request))
        return _detail(request, request_id)

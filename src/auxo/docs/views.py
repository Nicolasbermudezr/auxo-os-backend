"""Documentación de proyectos. Todas las vistas exigen `project.view` en algún alcance; los servicios autorizan
contra el proyecto concreto en cada consulta (404 si no lo ve)."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from rest_framework import status
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from auxo.access.permissions import require
from auxo.access.roles import Perm
from auxo.core.concurrency import etag, expected_version
from auxo.core.http import client_ip
from auxo.docs import services
from auxo.docs.serializers import CallbackIn, ConnectIn, LinkIn, PageEditIn, PageIn, PublishIn, RestoreIn
from auxo.identity.authentication import request_user

_DOCS = require(Perm.PROJECT_VIEW, any_scope=True)


def _valid(serializer_class: Any, data: Any) -> dict[str, Any]:
    serializer = serializer_class(data=data)
    serializer.is_valid(raise_exception=True)
    return dict(serializer.validated_data)


def _page(request: Request, page_id: UUID, code: int = status.HTTP_200_OK) -> Response:
    detail = services.page_detail(actor=request_user(request), page_id=page_id)
    response = Response(detail, status=code)
    response["ETag"] = etag(detail["version"])
    return response


class OverviewView(APIView):
    permission_classes = [_DOCS]

    def get(self, request: Request) -> Response:
        return Response(services.overview(actor=request_user(request)))


class ProjectDocsView(APIView):
    permission_classes = [_DOCS]

    def get(self, request: Request, project_id: UUID) -> Response:
        return Response(services.project_docs(actor=request_user(request), project_id=project_id))


class PagesView(APIView):
    permission_classes = [_DOCS]

    def post(self, request: Request, project_id: UUID) -> Response:
        data = _valid(PageIn, request.data)
        page = services.create_page(actor=request_user(request), project_id=project_id, **data, ip=client_ip(request))
        return _page(request, page.id, status.HTTP_201_CREATED)


class PageView(APIView):
    permission_classes = [_DOCS]

    def get(self, request: Request, page_id: UUID) -> Response:
        return _page(request, page_id)

    def patch(self, request: Request, page_id: UUID) -> Response:
        data = _valid(PageEditIn, request.data)
        page = services.update_page(
            actor=request_user(request), page_id=page_id, expected_version=expected_version(request), **data
        )
        # Respuesta corta: el editor guarda seguido y solo necesita la nueva versión.
        response = Response({"id": str(page.id), "version": page.version, "updated_at": page.updated_at.isoformat()})
        response["ETag"] = etag(page.version)
        return response

    def delete(self, request: Request, page_id: UUID) -> Response:
        services.archive_page(
            actor=request_user(request),
            page_id=page_id,
            expected_version=expected_version(request),
            ip=client_ip(request),
        )
        return Response(status=status.HTTP_204_NO_CONTENT)


class VersionsView(APIView):
    permission_classes = [_DOCS]

    def get(self, request: Request, page_id: UUID) -> Response:
        return Response(services.page_versions(actor=request_user(request), page_id=page_id))


class VersionView(APIView):
    permission_classes = [_DOCS]

    def get(self, request: Request, page_id: UUID, version_id: UUID) -> Response:
        return Response(services.version_detail(actor=request_user(request), page_id=page_id, version_id=version_id))


class RestoreView(APIView):
    permission_classes = [_DOCS]

    def post(self, request: Request, page_id: UUID) -> Response:
        data = _valid(RestoreIn, request.data)
        services.restore_version(
            actor=request_user(request),
            page_id=page_id,
            version_id=data["version_id"],
            expected_version=expected_version(request),
            ip=client_ip(request),
        )
        return _page(request, page_id)


class PublishView(APIView):
    permission_classes = [_DOCS]

    def post(self, request: Request, page_id: UUID) -> Response:
        data = _valid(PublishIn, request.data)
        services.publish_page(actor=request_user(request), page_id=page_id, html=data["html"], ip=client_ip(request))
        return _page(request, page_id)


class LinksView(APIView):
    permission_classes = [_DOCS]

    def post(self, request: Request, project_id: UUID) -> Response:
        data = _valid(LinkIn, request.data)
        link = services.link_file(
            actor=request_user(request), project_id=project_id, file_id=data["file_id"], ip=client_ip(request)
        )
        return Response(services.link_detail(actor=request_user(request), link_id=link.id), status=201)


class LinkView(APIView):
    permission_classes = [_DOCS]

    def get(self, request: Request, link_id: UUID) -> Response:
        return Response(services.link_detail(actor=request_user(request), link_id=link_id))

    def delete(self, request: Request, link_id: UUID) -> Response:
        services.unlink(actor=request_user(request), link_id=link_id, ip=client_ip(request))
        return Response(status=status.HTTP_204_NO_CONTENT)


class LinkExportView(APIView):
    permission_classes = [_DOCS]

    def post(self, request: Request, link_id: UUID) -> Response:
        return Response(services.export_link(actor=request_user(request), link_id=link_id))


class DriveStatusView(APIView):
    permission_classes = [_DOCS]

    def get(self, request: Request) -> Response:
        return Response(services.drive_status(actor=request_user(request)))

    def delete(self, request: Request) -> Response:
        services.disconnect(actor=request_user(request), ip=client_ip(request))
        return Response(status=status.HTTP_204_NO_CONTENT)


class DriveConnectView(APIView):
    permission_classes = [_DOCS]

    def post(self, request: Request) -> Response:
        data = _valid(ConnectIn, request.data)
        url = services.start_connect(actor=request_user(request), project_id=data["project_id"], ip=client_ip(request))
        return Response({"authorization_url": url})


class DriveCallbackView(APIView):
    permission_classes = [_DOCS]

    def post(self, request: Request) -> Response:
        data = _valid(CallbackIn, request.data)
        project_id = services.complete_connect(
            actor=request_user(request), code=data["code"], state=data["state"], ip=client_ip(request)
        )
        return Response({"project_id": str(project_id) if project_id else None})


class PickerView(APIView):
    permission_classes = [_DOCS]

    def post(self, request: Request) -> Response:
        response = Response(services.picker_config(actor=request_user(request)))
        response["Cache-Control"] = "no-store"
        return response

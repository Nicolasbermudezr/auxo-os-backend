"""Equipo y Administración: solo C-level (`people.team.manage`, alcance global). Para el resto, 403.

Excepción: la foto. Cualquier usuario activo ve la foto de cualquiera (avatar) y cambia o quita la suya.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Any
from uuid import UUID

from django.http import FileResponse
from django.utils import timezone
from rest_framework import status
from rest_framework.exceptions import ValidationError
from rest_framework.parsers import MultiPartParser
from rest_framework.permissions import BasePermission
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from auxo.access.permissions import IsAuthenticatedActive, grants_for, require
from auxo.access.roles import Perm
from auxo.core import private_files as files
from auxo.core.concurrency import etag, expected_version
from auxo.core.errors import NotFound, ReauthenticationRequired
from auxo.core.http import client_ip
from auxo.identity.authentication import request_token, request_user
from auxo.identity.tokens import is_recent_auth
from auxo.team import finance, services
from auxo.team.models import Allocation
from auxo.team.serializers import (
    AllocationEndIn,
    AllocationIn,
    AllocationUpdateIn,
    ClientRateIn,
    DefaultMarginIn,
    FxIn,
    MemberFinanceIn,
    PhotoIn,
    ProfileIn,
    RateIn,
    TeamRoleIn,
)

_TEAM = require(Perm.TEAM_MANAGE)


def _require_recent_auth(request: Request) -> None:
    """Asignar y terminar asignaciones otorga o revoca roles: exige inicio de sesión reciente, como los roles."""
    if not is_recent_auth(request_token(request).payload):
        raise ReauthenticationRequired()


def _allocation_response(request: Request, allocation: Allocation, http_status: int = status.HTTP_200_OK) -> Response:
    team = services.member_detail(grants_for(request), allocation.user_id)
    data: dict[str, Any] = next(a for a in team["allocations"] if a["id"] == str(allocation.id))
    response = Response(data, status=http_status)
    response["ETag"] = etag(allocation.version)
    return response


class MembersView(APIView):
    permission_classes = [_TEAM]

    def get(self, request: Request) -> Response:
        return Response(services.overview(grants_for(request)))


class MemberDetailView(APIView):
    permission_classes = [_TEAM]

    def get(self, request: Request, user_id: UUID) -> Response:
        return Response(services.member_detail(grants_for(request), user_id))


class MemberRatesView(APIView):
    permission_classes = [_TEAM]

    def post(self, request: Request, user_id: UUID) -> Response:
        data = RateIn(data=request.data)
        data.is_valid(raise_exception=True)
        v = data.validated_data
        services.set_rate(
            actor=request_user(request),
            grants=grants_for(request),
            user_id=user_id,
            hourly_cost=v["hourly_cost"],
            currency=v["currency"],
            valid_from=v["valid_from"],
            note=v["note"],
            ip=client_ip(request),
        )
        return Response(services.member_detail(grants_for(request), user_id), status=status.HTTP_201_CREATED)


class MemberProfileView(APIView):
    """PUT: reemplaza la ficha (If-Match con la versión; 0 si aún no existe)."""

    permission_classes = [_TEAM]

    def put(self, request: Request, user_id: UUID) -> Response:
        data = ProfileIn(data=request.data)
        data.is_valid(raise_exception=True)
        profile = services.update_profile(
            actor=request_user(request),
            grants=grants_for(request),
            user_id=user_id,
            expected_version=expected_version(request),
            data=data.validated_data,
            ip=client_ip(request),
        )
        response = Response(services.member_detail(grants_for(request), user_id))
        response["ETag"] = etag(profile.version)
        return response


class MemberPhotoView(APIView):
    """GET: la foto, para cualquier usuario activo (avatar en toda la plataforma).
    POST/DELETE: la propia persona o C-level (el servicio lo verifica)."""

    parser_classes = [MultiPartParser]

    def get_permissions(self) -> list[BasePermission]:
        return [IsAuthenticatedActive()]

    def get(self, request: Request, user_id: UUID) -> FileResponse:
        profile = services.photo(user_id)
        response = FileResponse(files.open_file(profile.photo_key), content_type=profile.photo_content_type)
        response["X-Content-Type-Options"] = "nosniff"
        response["Content-Security-Policy"] = "default-src 'none'"
        response["Cache-Control"] = "private, max-age=300"
        return response

    def post(self, request: Request, user_id: UUID) -> Response:
        data = PhotoIn(data=request.data)
        data.is_valid(raise_exception=True)
        profile = services.set_photo(
            actor=request_user(request),
            grants=grants_for(request),
            user_id=user_id,
            upload=data.validated_data["photo"],
            ip=client_ip(request),
        )
        if services.can_manage(grants_for(request)):
            return Response(services.member_detail(grants_for(request), user_id), status=status.HTTP_201_CREATED)
        # La propia persona (no C-level) solo recibe la versión de su foto: nada de costos ni carga.
        return Response({"has_photo": True, "photo_version": profile.photo_sha256[:12]}, status=status.HTTP_201_CREATED)

    def delete(self, request: Request, user_id: UUID) -> Response:
        services.remove_photo(
            actor=request_user(request), grants=grants_for(request), user_id=user_id, ip=client_ip(request)
        )
        return Response(status=status.HTTP_204_NO_CONTENT)


class MyPhotoView(APIView):
    """GET: ¿la persona tiene foto? (para su página «Mi perfil»). Solo eso: nada de costos ni carga."""

    permission_classes = [IsAuthenticatedActive]

    def get(self, request: Request) -> Response:
        try:
            profile = services.photo(request_user(request).id)
        except NotFound:
            return Response({"has_photo": False, "photo_version": ""})
        return Response({"has_photo": True, "photo_version": profile.photo_sha256[:12]})


class AllocationsView(APIView):
    """GET `?project=<id>`: equipo asignado al proyecto. POST: asignar una persona a un proyecto."""

    permission_classes = [_TEAM]

    def get(self, request: Request) -> Response:
        raw = request.query_params.get("project", "")
        try:
            project_id = UUID(raw)
        except ValueError as exc:
            raise ValidationError({"project": "Indica el proyecto."}) from exc
        return Response(services.project_team(grants_for(request), project_id))

    def post(self, request: Request) -> Response:
        _require_recent_auth(request)
        data = AllocationIn(data=request.data)
        data.is_valid(raise_exception=True)
        v = data.validated_data
        allocation = services.create_allocation(
            actor=request_user(request),
            grants=grants_for(request),
            user_id=v["user_id"],
            project_id=v["project_id"],
            team_role_id=v["team_role_id"],
            monthly_hours=v["monthly_hours"],
            start_date=v["start_date"],
            end_date=v["end_date"],
            hourly_cost_override=v["hourly_cost_override"],
            override_currency=v["override_currency"],
            bill_rate_override=v["bill_rate_override"],
            bill_override_currency=v["bill_override_currency"],
            notes=v["notes"],
            ip=client_ip(request),
        )
        return _allocation_response(request, allocation, status.HTTP_201_CREATED)


class AllocationDetailView(APIView):
    permission_classes = [_TEAM]

    def patch(self, request: Request, allocation_id: UUID) -> Response:
        data = AllocationUpdateIn(data=request.data)
        data.is_valid(raise_exception=True)
        v = data.validated_data
        allocation = services.update_allocation(
            actor=request_user(request),
            grants=grants_for(request),
            allocation_id=allocation_id,
            expected_version=expected_version(request),
            monthly_hours=v["monthly_hours"],
            end_date=v["end_date"],
            hourly_cost_override=v["hourly_cost_override"],
            override_currency=v["override_currency"],
            bill_rate_override=v["bill_rate_override"],
            bill_override_currency=v["bill_override_currency"],
            notes=v["notes"],
            ip=client_ip(request),
        )
        return _allocation_response(request, allocation)


class AllocationEndView(APIView):
    permission_classes = [_TEAM]

    def post(self, request: Request, allocation_id: UUID) -> Response:
        _require_recent_auth(request)
        data = AllocationEndIn(data=request.data)
        data.is_valid(raise_exception=True)
        allocation = services.end_allocation(
            actor=request_user(request),
            grants=grants_for(request),
            allocation_id=allocation_id,
            expected_version=expected_version(request),
            end_date=data.validated_data["end_date"] or timezone.localdate(),
            ip=client_ip(request),
        )
        return _allocation_response(request, allocation)


# --- Finanzas del equipo (Finanzas: Equipo y márgenes) ---------------------------------------------


def _month(raw: str) -> date:
    try:
        return datetime.strptime(raw, "%Y-%m").date()  # Solo año y mes (sin zona horaria).
    except ValueError as exc:
        raise ValidationError({"month": "Usa el formato AAAA-MM."}) from exc


class FinanceView(APIView):
    """Márgenes del mes (`?month=AAAA-MM`; por defecto el actual) de todo el equipo o de `?user=<id>`."""

    permission_classes = [_TEAM]

    def get(self, request: Request) -> Response:
        raw_month = request.query_params.get("month", "")
        raw_user = request.query_params.get("user", "")
        try:
            user_id = UUID(raw_user) if raw_user else None
        except ValueError as exc:
            raise ValidationError({"user": "Identificador inválido."}) from exc
        month = _month(raw_month) if raw_month else None
        return Response(finance.margins(grants_for(request), month, user_id))


class DefaultMarginView(APIView):
    """GET/PUT: margen por defecto de los roles sin margen propio (variable editable en vivo). Solo el CEO."""

    permission_classes = [_TEAM]

    def get(self, request: Request) -> Response:
        return Response(finance.get_default_margin(grants_for(request)))

    def put(self, request: Request) -> Response:
        data = DefaultMarginIn(data=request.data)
        data.is_valid(raise_exception=True)
        finance.set_default_margin(
            actor=request_user(request),
            grants=grants_for(request),
            value=data.validated_data["default_margin_pct"],
            ip=client_ip(request),
        )
        return Response(finance.get_default_margin(grants_for(request)))


class TeamRoleOptionsView(APIView):
    """Roles activos para asignar a un proyecto (CEO y CTO, sin márgenes)."""

    permission_classes = [_TEAM]

    def get(self, request: Request) -> Response:
        return Response(services.role_options(grants_for(request)))


class TeamRolesView(APIView):
    permission_classes = [_TEAM]

    def get(self, request: Request) -> Response:
        return Response(finance.list_roles(grants_for(request)))

    def post(self, request: Request) -> Response:
        data = TeamRoleIn(data=request.data)
        data.is_valid(raise_exception=True)
        role = finance.create_role(
            actor=request_user(request),
            grants=grants_for(request),
            data=dict(data.validated_data),
            ip=client_ip(request),
        )
        response = Response(finance.role_out(role), status=status.HTTP_201_CREATED)
        response["ETag"] = etag(role.version)
        return response


class TeamRoleDetailView(APIView):
    permission_classes = [_TEAM]

    def put(self, request: Request, role_id: UUID) -> Response:
        data = TeamRoleIn(data=request.data)
        data.is_valid(raise_exception=True)
        role = finance.update_role(
            actor=request_user(request),
            grants=grants_for(request),
            role_id=role_id,
            expected_version=expected_version(request),
            data=dict(data.validated_data),
            ip=client_ip(request),
        )
        response = Response(finance.role_out(role))
        response["ETag"] = etag(role.version)
        return response


class MemberFinanceView(APIView):
    """PUT: rol del equipo y margen propio opcional (If-Match con la versión; 0 si aún no tiene). Solo el CEO."""

    permission_classes = [_TEAM]

    def put(self, request: Request, user_id: UUID) -> Response:
        data = MemberFinanceIn(data=request.data)
        data.is_valid(raise_exception=True)
        v = data.validated_data
        result = finance.set_member_finance(
            actor=request_user(request),
            grants=grants_for(request),
            user_id=user_id,
            expected_version=expected_version(request),
            team_role_id=v["team_role_id"],
            target_margin_pct=v["target_margin_pct"],
            extra_role_ids=v["extra_role_ids"],
            ip=client_ip(request),
        )
        response = Response(finance.margins(grants_for(request), None, user_id))
        response["ETag"] = etag(result.version)
        return response


class ClientRatesView(APIView):
    """GET: tarifario de cada cliente (rol → tarifa por hora). Solo el CEO."""

    permission_classes = [_TEAM]

    def get(self, request: Request) -> Response:
        return Response(finance.client_rates(grants_for(request)))


class ClientRateDetailView(APIView):
    """PUT: crea o cambia la tarifa del cliente para un rol (If-Match; 0 si aún no existe). DELETE: la quita."""

    permission_classes = [_TEAM]

    def put(self, request: Request, client_id: UUID, role_id: UUID) -> Response:
        data = ClientRateIn(data=request.data)
        data.is_valid(raise_exception=True)
        v = data.validated_data
        rate = finance.set_client_rate(
            actor=request_user(request),
            grants=grants_for(request),
            client_id=client_id,
            role_id=role_id,
            expected_version=expected_version(request),
            bill_rate=v["bill_rate"],
            bill_currency=v["bill_currency"],
            note=v["note"],
            ip=client_ip(request),
        )
        response = Response(finance.client_rates(grants_for(request)))
        response["ETag"] = etag(rate.version)
        return response

    def delete(self, request: Request, client_id: UUID, role_id: UUID) -> Response:
        finance.delete_client_rate(
            actor=request_user(request),
            grants=grants_for(request),
            client_id=client_id,
            role_id=role_id,
            expected_version=expected_version(request),
            ip=client_ip(request),
        )
        return Response(status=status.HTTP_204_NO_CONTENT)


class FxView(APIView):
    permission_classes = [_TEAM]

    def get(self, request: Request) -> Response:
        return Response(finance.fx_overview(grants_for(request)))


class FxMonthView(APIView):
    """PUT `team/fx/AAAA-MM`: tasa USD/COP de referencia del mes."""

    permission_classes = [_TEAM]

    def put(self, request: Request, month: str) -> Response:
        first = _month(month)
        data = FxIn(data=request.data)
        data.is_valid(raise_exception=True)
        finance.set_reference_rate(
            actor=request_user(request),
            grants=grants_for(request),
            month=first,
            usd_cop=data.validated_data["usd_cop"],
            note=data.validated_data["note"],
            ip=client_ip(request),
        )
        return Response(finance.fx_overview(grants_for(request)))

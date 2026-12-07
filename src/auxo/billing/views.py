"""Facturación (C-level). Todas las vistas exigen `billing.manage` en algún alcance; los servicios vuelven a
autorizar contra el proyecto o la sociedad concretos."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from rest_framework import status
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from auxo.access.permissions import require
from auxo.access.roles import Perm
from auxo.billing import services
from auxo.billing.models import Breakdown
from auxo.billing.serializers import (
    BillableTaskOut,
    BreakdownIn,
    BreakdownOut,
    CallbackIn,
    CancelIn,
    ConnectIn,
    LineAdjustIn,
    LineOut,
    LinesIn,
    RateIn,
    RateOut,
)
from auxo.core.concurrency import etag, expected_version
from auxo.core.http import client_ip
from auxo.identity.authentication import request_user

_BILLING = require(Perm.BILLING_MANAGE, any_scope=True)


def _breakdown_out(breakdown: Breakdown, http_status: int = status.HTTP_200_OK) -> Response:
    data: dict[str, Any] = dict(
        BreakdownOut(breakdown, context={"totals": services.breakdown_totals([breakdown.id])}).data
    )
    data["lines"] = LineOut(services.breakdown_lines(breakdown), many=True).data
    response = Response(data, status=http_status)
    response["ETag"] = etag(breakdown.version)
    return response


class QuickBooksStatusView(APIView):
    permission_classes = [_BILLING]

    def get(self, request: Request) -> Response:
        return Response(services.connection_status(actor=request_user(request)))


class QuickBooksConnectView(APIView):
    """Devuelve la URL de autorización de Intuit; la web redirige al navegador hacia ella."""

    permission_classes = [_BILLING]

    def post(self, request: Request) -> Response:
        data = ConnectIn(data=request.data)
        data.is_valid(raise_exception=True)
        url = services.start_connect(
            actor=request_user(request), company_id=data.validated_data["company_id"], ip=client_ip(request)
        )
        return Response({"authorization_url": url})


class QuickBooksCallbackView(APIView):
    """La web reenvía aquí code, state y realmId del callback de Intuit. El intercambio por tokens ocurre solo
    en el backend (con el client secret); los tokens nunca vuelven a la web."""

    permission_classes = [_BILLING]

    def post(self, request: Request) -> Response:
        data = CallbackIn(data=request.data)
        data.is_valid(raise_exception=True)
        services.complete_connect(actor=request_user(request), **data.validated_data, ip=client_ip(request))
        return Response(services.connection_status(actor=request_user(request)))


class QuickBooksDisconnectView(APIView):
    permission_classes = [_BILLING]

    def post(self, request: Request) -> Response:
        data = ConnectIn(data=request.data)
        data.is_valid(raise_exception=True)
        services.disconnect(
            actor=request_user(request), company_id=data.validated_data["company_id"], ip=client_ip(request)
        )
        return Response(status=status.HTTP_204_NO_CONTENT)


class ProjectRatesView(APIView):
    permission_classes = [_BILLING]

    def get(self, request: Request, project_id: UUID) -> Response:
        rates = services.project_rates(actor=request_user(request), project_id=project_id)
        return Response(RateOut(rates, many=True).data)

    def post(self, request: Request, project_id: UUID) -> Response:
        data = RateIn(data=request.data)
        data.is_valid(raise_exception=True)
        rate = services.set_project_rate(
            actor=request_user(request), project_id=project_id, **data.validated_data, ip=client_ip(request)
        )
        return Response(RateOut(rate).data, status=status.HTTP_201_CREATED)


class ProjectAuditView(APIView):
    permission_classes = [_BILLING]

    def get(self, request: Request, project_id: UUID) -> Response:
        return Response(services.project_audit(actor=request_user(request), project_id=project_id))


class ProjectBreakdownsView(APIView):
    permission_classes = [_BILLING]

    def get(self, request: Request, project_id: UUID) -> Response:
        actor = request_user(request)
        breakdowns = services.list_breakdowns(actor=actor, project_id=project_id)
        totals = services.breakdown_totals([b.id for b in breakdowns])
        billable = services.billable_tasks(actor=actor, project_id=project_id)
        return Response(
            {
                "breakdowns": BreakdownOut(breakdowns, many=True, context={"totals": totals}).data,
                "billable_tasks": BillableTaskOut(billable, many=True).data,
            }
        )

    def post(self, request: Request, project_id: UUID) -> Response:
        data = BreakdownIn(data=request.data)
        data.is_valid(raise_exception=True)
        breakdown = services.create_breakdown(
            actor=request_user(request), project_id=project_id, **data.validated_data, ip=client_ip(request)
        )
        return _breakdown_out(breakdown, status.HTTP_201_CREATED)


class BreakdownDetailView(APIView):
    permission_classes = [_BILLING]

    def get(self, request: Request, breakdown_id: UUID) -> Response:
        return _breakdown_out(services.get_breakdown(actor=request_user(request), breakdown_id=breakdown_id))


class BreakdownLinesView(APIView):
    permission_classes = [_BILLING]

    def post(self, request: Request, breakdown_id: UUID) -> Response:
        data = LinesIn(data=request.data)
        data.is_valid(raise_exception=True)
        breakdown = services.add_lines(
            actor=request_user(request),
            breakdown_id=breakdown_id,
            expected_version=expected_version(request),
            task_ids=data.validated_data["task_ids"],
            ip=client_ip(request),
        )
        return _breakdown_out(breakdown)


class BreakdownLineView(APIView):
    permission_classes = [_BILLING]

    def patch(self, request: Request, line_id: UUID) -> Response:
        data = LineAdjustIn(data=request.data)
        data.is_valid(raise_exception=True)
        breakdown = services.adjust_line(
            actor=request_user(request),
            line_id=line_id,
            expected_version=expected_version(request),
            **data.validated_data,
            ip=client_ip(request),
        )
        return _breakdown_out(breakdown)

    def delete(self, request: Request, line_id: UUID) -> Response:
        breakdown = services.remove_line(
            actor=request_user(request),
            line_id=line_id,
            expected_version=expected_version(request),
            ip=client_ip(request),
        )
        return _breakdown_out(breakdown)


class BreakdownCancelView(APIView):
    permission_classes = [_BILLING]

    def post(self, request: Request, breakdown_id: UUID) -> Response:
        data = CancelIn(data=request.data)
        data.is_valid(raise_exception=True)
        breakdown = services.cancel_breakdown(
            actor=request_user(request),
            breakdown_id=breakdown_id,
            expected_version=expected_version(request),
            reason=data.validated_data["reason"],
            ip=client_ip(request),
        )
        return _breakdown_out(breakdown)


class BreakdownInvoiceView(APIView):
    """Crea la factura en QuickBooks (sin enviarla al cliente)."""

    permission_classes = [_BILLING]

    def post(self, request: Request, breakdown_id: UUID) -> Response:
        breakdown = services.create_invoice(
            actor=request_user(request),
            breakdown_id=breakdown_id,
            expected_version=expected_version(request),
            ip=client_ip(request),
        )
        return _breakdown_out(breakdown)


class BreakdownSyncView(APIView):
    permission_classes = [_BILLING]

    def post(self, request: Request, breakdown_id: UUID) -> Response:
        breakdown = services.sync_invoice(actor=request_user(request), breakdown_id=breakdown_id, ip=client_ip(request))
        return _breakdown_out(breakdown)

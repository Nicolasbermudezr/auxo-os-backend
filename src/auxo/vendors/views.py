"""Proveedores (gastos de Brex). Todo es solo del CEO (`pricing.cost.view`), salvo el webhook: lo llama la web
(identidad de servicio) en nombre de Brex y vale solo con la firma de Brex."""

from __future__ import annotations

from datetime import date, datetime
from uuid import UUID

from django.utils import timezone
from rest_framework import status
from rest_framework.exceptions import ValidationError
from rest_framework.permissions import AllowAny
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from auxo.access.permissions import require
from auxo.access.roles import Perm
from auxo.core.concurrency import etag, expected_version
from auxo.core.http import client_ip
from auxo.core.throttling import BrexWebhookThrottle
from auxo.identity.authentication import request_user
from auxo.vendors import services
from auxo.vendors.serializers import SyncIn, VendorIn, WebhookIn

_CEO = require(Perm.COST_VIEW)


def _month(raw: str) -> date:
    if not raw:
        return timezone.localdate().replace(day=1)
    try:
        return datetime.strptime(raw, "%Y-%m").date()
    except ValueError as exc:
        raise ValidationError({"month": "Usa el formato AAAA-MM."}) from exc


class VendorsOverviewView(APIView):
    """GET `?month=AAAA-MM`: proveedores, gastos del mes, reparto entre proyectos y estado de Brex."""

    permission_classes = [_CEO]

    def get(self, request: Request) -> Response:
        return Response(services.overview(_month(request.query_params.get("month", ""))))


class VendorDetailView(APIView):
    permission_classes = [_CEO]

    def patch(self, request: Request, vendor_id: UUID) -> Response:
        data = VendorIn(data=request.data)
        data.is_valid(raise_exception=True)
        vendor = services.set_vendor(
            actor=request_user(request),
            vendor_id=vendor_id,
            expected_version=expected_version(request),
            is_project_cost=data.validated_data["is_project_cost"],
            ip=client_ip(request),
        )
        body = {"id": str(vendor.id), "is_project_cost": vendor.is_project_cost, "version": vendor.version}
        response = Response(body)
        response["ETag"] = etag(vendor.version)
        return response


class BrexSyncView(APIView):
    permission_classes = [_CEO]

    def post(self, request: Request) -> Response:
        data = SyncIn(data=request.data)
        data.is_valid(raise_exception=True)
        run = services.sync(actor=request_user(request), since=data.validated_data["since"], ip=client_ip(request))
        body = {
            "ok": run.ok,
            "fetched": run.fetched,
            "created": run.created,
            "updated": run.updated,
            "detail": run.detail,
        }
        return Response(body, status=status.HTTP_200_OK if run.ok else status.HTTP_502_BAD_GATEWAY)


class BrexWebhookView(APIView):
    """Brex → web (/webhooks/brex) → aquí. 200 si se guardó o ya se había recibido; 401 si la firma no vale."""

    permission_classes = [AllowAny]
    throttle_classes = [BrexWebhookThrottle]

    def post(self, request: Request) -> Response:
        data = WebhookIn(data=request.data)
        data.is_valid(raise_exception=True)
        event = services.receive_webhook(**data.validated_data)
        return Response({"received": True, "duplicate": event is None})

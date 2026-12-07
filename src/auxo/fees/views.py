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

from auxo.access.permissions import IsAuthenticatedActive, grants_for, require
from auxo.access.roles import Perm
from auxo.core import private_files
from auxo.core.concurrency import etag, expected_version
from auxo.core.http import client_ip
from auxo.fees import services
from auxo.fees.models import FeeInvoice
from auxo.fees.serializers import InvoiceIn, InvoiceOut, InvoicePeriodIn, LineOut, PaymentIn, ReviewIn
from auxo.identity.authentication import request_user

_SUBMIT = require(Perm.FEES_SUBMIT, any_scope=True)
_LIMIT = 200


def _with_etag(data: Any, version: int, http_status: int = status.HTTP_200_OK) -> Response:
    response = Response(data, status=http_status)
    response["ETag"] = etag(version)
    return response


def _detail(invoice: FeeInvoice, *, can_review: bool, can_pay: bool = False) -> dict[str, Any]:
    data = dict(InvoiceOut(invoice, context={"finance": can_pay}).data)
    data["lines"] = LineOut(invoice.lines.order_by("date"), many=True).data
    data["timeoff_now"] = services.live_timeoff(invoice)
    data["can_review"] = can_review
    data["can_pay"] = can_pay
    return data


class MyInvoicesView(APIView):
    """GET: mis cuentas de cobro. POST (multipart): enviar una nueva con su documento y horas por día."""

    permission_classes = [_SUBMIT]
    parser_classes = [MultiPartParser, JSONParser]

    def get(self, request: Request) -> Response:
        rows = FeeInvoice.objects.filter(user=request_user(request)).select_related("user", "reviewed_by")
        return Response(
            {"invoices": InvoiceOut(rows.order_by("-period_start", "-created_at")[:_LIMIT], many=True).data}
        )

    def post(self, request: Request) -> Response:
        data = InvoiceIn(data=request.data)
        data.is_valid(raise_exception=True)
        v = data.validated_data
        invoice = services.submit_invoice(
            actor=request_user(request),
            period_start=v["period_start"],
            period_end=v["period_end"],
            currency=v["currency"],
            amount_requested=v["amount_requested"],
            document=v["document"],
            notes=v["notes"],
            ip=client_ip(request),
        )
        return _with_etag(_detail(invoice, can_review=False), invoice.version, status.HTTP_201_CREATED)


class PreviewView(APIView):
    """Horas por día calculadas (jornada - off + repuestas) y resumen de permisos del período `?start=&end=`."""

    permission_classes = [_SUBMIT]

    def get(self, request: Request) -> Response:
        params = InvoicePeriodIn(data=request.query_params)
        params.is_valid(raise_exception=True)
        user = request_user(request)
        return Response(services.preview(user.id, params.validated_data["start"], params.validated_data["end"]))


class InvoiceDetailView(APIView):
    permission_classes = [IsAuthenticatedActive]

    def get(self, request: Request, invoice_id: UUID) -> Response:
        grants = grants_for(request)
        actor = request_user(request)
        invoice = services.visible_invoice(actor=actor, grants=grants, invoice_id=invoice_id)
        can_review = services.can_review(grants) and invoice.user_id != actor.id
        can_pay = services.can_see_payment(grants) and invoice.user_id != actor.id
        return _with_etag(_detail(invoice, can_review=can_review, can_pay=can_pay), invoice.version)


class InvoiceCancelView(APIView):
    permission_classes = [_SUBMIT]

    def post(self, request: Request, invoice_id: UUID) -> Response:
        invoice = services.cancel_invoice(
            actor=request_user(request),
            invoice_id=invoice_id,
            expected_version=expected_version(request),
            ip=client_ip(request),
        )
        return _with_etag(InvoiceOut(invoice).data, invoice.version)


class InvoiceReviewView(APIView):
    permission_classes = [require(Perm.FEES_REVIEW)]

    def post(self, request: Request, invoice_id: UUID) -> Response:
        data = ReviewIn(data=request.data)
        data.is_valid(raise_exception=True)
        v = data.validated_data
        invoice = services.review_invoice(
            actor=request_user(request),
            grants=grants_for(request),
            invoice_id=invoice_id,
            expected_version=expected_version(request),
            decision=v["decision"],
            approved_amount=v["approved_amount"],
            note=v["note"],
            ip=client_ip(request),
        )
        return _with_etag(InvoiceOut(invoice).data, invoice.version)


class InvoicePaymentView(APIView):
    """Marcar como pagada (o corregir el pago): fecha y, en COP, la tasa USD/COP de cierre. Solo el CEO."""

    permission_classes = [require(Perm.FEES_REVIEW)]

    def post(self, request: Request, invoice_id: UUID) -> Response:
        data = PaymentIn(data=request.data)
        data.is_valid(raise_exception=True)
        v = data.validated_data
        invoice = services.record_payment(
            actor=request_user(request),
            grants=grants_for(request),
            invoice_id=invoice_id,
            expected_version=expected_version(request),
            paid_on=v["paid_on"],
            fx_usd_cop=v["fx_usd_cop"],
            note=v["note"],
            ip=client_ip(request),
        )
        return _with_etag(InvoiceOut(invoice, context={"finance": True}).data, invoice.version)


class InvoiceDocumentView(APIView):
    """Descarga del documento: dueño o quien revisa. Siempre como adjunto."""

    permission_classes = [IsAuthenticatedActive]

    def get(self, request: Request, invoice_id: UUID) -> FileResponse:
        invoice = services.visible_invoice(
            actor=request_user(request), grants=grants_for(request), invoice_id=invoice_id
        )
        return private_files.download(
            invoice.document_key, name=invoice.document_name, content_type=invoice.document_content_type
        )


class ReviewListView(APIView):
    """Cuentas de cobro de todo el equipo para validar el monto a pagar (`?status=SUBMITTED` por defecto)."""

    permission_classes = [require(Perm.FEES_REVIEW)]

    def get(self, request: Request) -> Response:
        wanted = request.query_params.get("status", FeeInvoice.Status.SUBMITTED)
        if wanted != "ALL" and wanted not in FeeInvoice.Status.values:
            raise ValidationError({"status": "Estado inválido."})
        rows = FeeInvoice.objects.select_related("user", "reviewed_by", "paid_by")
        if wanted != "ALL":
            rows = rows.filter(status=wanted)
        ordered = rows.order_by("created_at" if wanted == FeeInvoice.Status.SUBMITTED else "-created_at")[:_LIMIT]
        finance = services.can_see_payment(grants_for(request))
        return Response({"invoices": InvoiceOut(ordered, many=True, context={"finance": finance}).data})

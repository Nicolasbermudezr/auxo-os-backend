from __future__ import annotations

import calendar
import re
from datetime import date
from typing import Any
from uuid import UUID

from django.http import FileResponse
from django.utils import timezone
from rest_framework import status
from rest_framework.exceptions import ValidationError
from rest_framework.parsers import JSONParser, MultiPartParser
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from auxo.access.permissions import grants_for, require
from auxo.access.roles import Perm
from auxo.core import private_files as evidence
from auxo.core.concurrency import etag, expected_version
from auxo.core.http import client_ip
from auxo.identity.authentication import request_user
from auxo.timeoff import services
from auxo.timeoff.models import TimeOffEntry, TimeOffMakeup
from auxo.timeoff.serializers import EntryIn, EntryOut, MakeupIn, MakeupOut

# Registrar y consultar lo propio: cualquier persona con `timesheets.own` (todo el equipo, CTO y CEO).
_OWN = require(Perm.TIMESHEET_OWN, any_scope=True)
_HISTORY_LIMIT = 500
_MONTH = re.compile(r"(?P<y>\d{4})-(?P<m>\d{2})")


def _with_etag(data: Any, version: int, http_status: int = status.HTTP_200_OK) -> Response:
    response = Response(data, status=http_status)
    response["ETag"] = etag(version)
    return response


class MyTimeOffView(APIView):
    """Resumen propio (horas off, repuestas y pendientes) con el historial de permisos y reposiciones."""

    permission_classes = [_OWN]

    def get(self, request: Request) -> Response:
        user = request_user(request)
        entries = TimeOffEntry.objects.filter(user=user).order_by("-date", "-created_at")[:_HISTORY_LIMIT]
        makeups = TimeOffMakeup.objects.filter(user=user).order_by("-date", "-created_at")[:_HISTORY_LIMIT]
        return Response(
            {
                "summary": services.summary(user.id).as_dict(),
                "entries": EntryOut(entries, many=True).data,
                "makeups": MakeupOut(makeups, many=True).data,
            }
        )


class EntryCreateView(APIView):
    permission_classes = [_OWN]

    def post(self, request: Request) -> Response:
        data = EntryIn(data=request.data)
        data.is_valid(raise_exception=True)
        v = data.validated_data
        entries = services.register_time_off(
            actor=request_user(request),
            date_=v["date"],
            hours=v["hours"],
            category=v["category"],
            description=v["description"],
            end_date=v["end_date"],
            skip_weekends=v["skip_weekends"],
            ip=client_ip(request),
        )
        return Response({"entries": EntryOut(entries, many=True).data}, status=status.HTTP_201_CREATED)


class DailyTimeOffView(APIView):
    """Horas off y repuestas por día de un mes (`?month=AAAA-MM`; por defecto el mes actual)."""

    permission_classes = [_OWN]

    def get(self, request: Request) -> Response:
        raw = request.query_params.get("month") or timezone.localdate().strftime("%Y-%m")
        match = _MONTH.fullmatch(raw)
        if not match or not 1 <= int(match["m"]) <= 12 or not 2000 <= int(match["y"]) <= 2100:
            raise ValidationError({"month": "Use el formato AAAA-MM."})
        year, month = int(match["y"]), int(match["m"])
        first = date(year, month, 1)
        last = date(year, month, calendar.monthrange(year, month)[1])
        user = request_user(request)
        return Response({"month": raw, "days": services.daily(user.id, first, last)})


class EntryCancelView(APIView):
    permission_classes = [_OWN]

    def post(self, request: Request, entry_id: UUID) -> Response:
        entry = services.cancel_time_off(
            actor=request_user(request),
            entry_id=entry_id,
            expected_version=expected_version(request),
            ip=client_ip(request),
        )
        return _with_etag(EntryOut(entry).data, entry.version)


class MakeupCreateView(APIView):
    """Reposición de horas. Acepta multipart (con documento) o JSON (solo descripción)."""

    permission_classes = [_OWN]
    parser_classes = [MultiPartParser, JSONParser]

    def post(self, request: Request) -> Response:
        data = MakeupIn(data=request.data)
        data.is_valid(raise_exception=True)
        v = data.validated_data
        makeup = services.register_makeup(
            actor=request_user(request),
            date_=v["date"],
            hours=v["hours"],
            description=v["description"],
            document=v["evidence"],
            confirmed=v["confirmed"],
            ip=client_ip(request),
        )
        return _with_etag(MakeupOut(makeup).data, makeup.version, status.HTTP_201_CREATED)


class MakeupCancelView(APIView):
    permission_classes = [_OWN]

    def post(self, request: Request, makeup_id: UUID) -> Response:
        makeup = services.cancel_makeup(
            actor=request_user(request),
            makeup_id=makeup_id,
            expected_version=expected_version(request),
            ip=client_ip(request),
        )
        return _with_etag(MakeupOut(makeup).data, makeup.version)


class MakeupEvidenceView(APIView):
    """Descarga del documento propio. Siempre como adjunto y con el tipo detectado al subirlo."""

    permission_classes = [_OWN]

    def get(self, request: Request, makeup_id: UUID) -> FileResponse:
        makeup = services.own_makeup_with_evidence(actor=request_user(request), makeup_id=makeup_id)
        return evidence.download(
            makeup.evidence_key, name=makeup.evidence_name, content_type=makeup.evidence_content_type
        )


class TeamTimeOffView(APIView):
    """Totales por persona (sin motivos ni documentos) para CEO, CTO y líderes de proyecto."""

    permission_classes = [require(Perm.TIMESHEET_VIEW_OTHERS, any_scope=True)]

    def get(self, request: Request) -> Response:
        return Response({"people": services.team_summary(grants_for(request))})

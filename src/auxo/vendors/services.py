"""Gastos de proveedores (Brex) y su reparto entre proyectos. Solo el CEO (la vista exige `pricing.cost.view`)."""

from __future__ import annotations

import calendar
import json
import logging
import re
from collections import defaultdict
from datetime import UTC, date, datetime, time, timedelta
from decimal import ROUND_DOWN, Decimal, InvalidOperation
from typing import Any
from uuid import UUID
from zoneinfo import ZoneInfo

from django.conf import settings
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from rest_framework import status

from auxo.audit import services as audit
from auxo.audit.models import AuditEvent
from auxo.core.concurrency import check_version
from auxo.core.errors import NotFound, ProblemError
from auxo.core.throttling import first_in_window
from auxo.delivery.models import Project
from auxo.identity.models import User
from auxo.team.models import Allocation
from auxo.vendors import brex
from auxo.vendors.models import BrexSyncRun, BrexWebhookEvent, Vendor, VendorExpense

log = logging.getLogger(__name__)

# Los meses de los gastos se cuentan en hora de Colombia.
LOCAL_TZ = ZoneInfo("America/Bogota")
CENT = Decimal("0.01")
# Monedas sin decimales: su unidad mínima ya es la unidad.
_ZERO_DECIMAL = {"JPY", "KRW", "CLP", "VND", "ISK", "UGX", "PYG"}
# Estados que no son un costo real.
_NOT_COUNTING = {"VOID", "CANCELED", "CANCELLED", "SPLIT", "DECLINED"}
_DEFAULT_LOOKBACK = timedelta(days=90)
# Brex recomienda volver a pedir al menos un día hacia atrás (los gastos cambian de estado).
_OVERLAP = timedelta(days=2)
MAX_BODY = 256 * 1024


class WebhookRejected(ProblemError):
    def __init__(self, detail: str) -> None:
        super().__init__("brex-webhook-rejected", "Webhook rechazado", status.HTTP_401_UNAUTHORIZED, detail)


# --- Normalización de lo que llega de Brex --------------------------------------------------------------------


def _key(name: str) -> str:
    return re.sub(r"\s+", " ", name).strip().lower()[:200]


def _money(raw: Any) -> tuple[Decimal, str] | None:
    if not isinstance(raw, dict) or raw.get("amount") is None:
        return None
    currency = str(raw.get("currency") or "USD").upper()[:3]
    try:
        minor = Decimal(int(raw["amount"]))
    except (TypeError, ValueError, InvalidOperation):
        return None
    value = minor if currency in _ZERO_DECIMAL else minor / 100
    return value.quantize(CENT), currency


def _when(raw: Any) -> datetime | None:
    if not isinstance(raw, str):
        return None
    parsed = parse_datetime(raw)
    if parsed is None:
        return None
    return parsed if timezone.is_aware(parsed) else parsed.replace(tzinfo=UTC)


def _vendor(name: str) -> Vendor:
    clean = re.sub(r"\s+", " ", name).strip()[:200] or "Sin comercio"
    vendor, _ = Vendor.objects.get_or_create(key=_key(clean), defaults={"name": clean})
    return vendor


def _upsert(brex_id: str, fields: dict[str, Any]) -> bool:
    """Crea o actualiza el gasto. Devuelve True si es nuevo."""
    _, created = VendorExpense.objects.update_or_create(brex_id=brex_id, defaults=fields)
    return created


def _expense_fields(item: dict[str, Any]) -> dict[str, Any] | None:
    """Campos de un gasto de GET /v1/expenses (None si le faltan datos esenciales)."""
    billed = _money(item.get("billing_amount")) or _money(item.get("usd_equivalent_amount"))
    original = _money(item.get("original_amount"))
    purchased = _when(item.get("purchased_at"))
    if billed is None or purchased is None:
        return None
    merchant = item.get("merchant") if isinstance(item.get("merchant"), dict) else {}
    name = str((merchant or {}).get("raw_descriptor") or item.get("memo") or "")
    state = str(item.get("status") or "").upper()[:30]
    return {
        "vendor": _vendor(name),
        "memo": str(item.get("memo") or "")[:300],
        "amount": billed[0],
        "currency": billed[1],
        "original_amount": original[0] if original else None,
        "original_currency": original[1] if original else "",
        "purchased_at": purchased,
        "brex_status": state,
        "counts": state not in _NOT_COUNTING,
        "source": VendorExpense.Source.SYNC,
    }


# --- Sincronización ---------------------------------------------------------------------------------------------


def _default_since() -> datetime:
    last = BrexSyncRun.objects.filter(ok=True).order_by("-created_at").first()
    if last is not None:
        return last.created_at - _OVERLAP
    return timezone.now() - _DEFAULT_LOOKBACK


def sync(*, actor: User | None, since: date | None = None, ip: str | None = None) -> BrexSyncRun:
    """Trae de Brex los gastos desde `since` (por defecto, desde la última sincronización menos 2 días)."""
    brex.cfg()
    start = datetime.combine(since, time.min, tzinfo=LOCAL_TZ) if since else _default_since()
    run = BrexSyncRun.objects.create(started_by=actor, since=start)
    try:
        for item in brex.list_expenses(start):
            run.fetched += 1
            brex_id = str(item.get("id") or "")[:100]
            fields = _expense_fields(item)
            if not brex_id or fields is None:
                continue
            with transaction.atomic():
                if _upsert(brex_id, fields):
                    run.created += 1
                else:
                    run.updated += 1
        run.ok = True
    except brex.BrexError as exc:
        run.detail = str(exc.detail or "")[:300]
    run.save()
    audit.record(
        "vendors.brex.synced",
        actor_id=actor.id if actor else None,
        actor_type=AuditEvent.ActorType.USER if actor else AuditEvent.ActorType.SERVICE,
        entity_type="brex_sync",
        entity_id=run.id,
        changes={"since": start.isoformat(), "fetched": run.fetched, "created": run.created, "ok": run.ok},
        ip=ip,
    )
    return run


# --- Webhook ----------------------------------------------------------------------------------------------------


def receive_webhook(*, webhook_id: str, timestamp: str, signature: str, body: str) -> BrexWebhookEvent | None:
    """Verifica la firma y guarda el evento. Devuelve None si es un reintento ya recibido."""
    if not (webhook_id and timestamp and signature) or len(body) > MAX_BODY or len(webhook_id) > 100:
        raise WebhookRejected("Faltan los encabezados de la firma.")
    if not brex.timestamp_fresh(timestamp):
        raise WebhookRejected("El mensaje es demasiado antiguo o tiene la hora errada.")
    args = {"webhook_id": webhook_id, "timestamp": timestamp, "signature": signature, "body": body}
    valid = brex.signature_valid(**args, secrets=brex.webhook_secrets())
    if not valid and first_in_window("brex-secrets-refresh", settings.AUXO_BREX["SECRETS_REFRESH_COOLDOWN_SECONDS"]):
        # Puede ser una rotación del secreto: se vuelven a pedir, como máximo una vez por ventana (global).
        valid = brex.signature_valid(**args, secrets=brex.webhook_secrets(refresh=True))
    if not valid:
        log.warning("brex: webhook con firma inválida")
        raise WebhookRejected("La firma no es válida.")
    if BrexWebhookEvent.objects.filter(webhook_id=webhook_id).exists():
        return None
    try:
        payload = json.loads(body)
    except ValueError:
        payload = None
    if not isinstance(payload, dict):
        payload = {"raw": body[:2000]}
    event_type = str(payload.get("event_type") or "")[:60] or "DESCONOCIDO"
    result, detail, expense_id = _process(event_type, payload)
    try:
        with transaction.atomic():
            return BrexWebhookEvent.objects.create(
                webhook_id=webhook_id,
                event_type=event_type,
                sent_at=datetime.fromtimestamp(int(timestamp), tz=UTC),
                result=result,
                detail=detail[:300],
                expense_brex_id=expense_id[:100],
                payload=payload,
            )
    except IntegrityError:
        return None  # Llegó el mismo reintento en paralelo.


def _process(event_type: str, payload: dict[str, Any]) -> tuple[str, str, str]:
    R = BrexWebhookEvent.Result
    if event_type != brex.EXPENSE_EVENT:
        return R.IGNORED, "Tipo de evento que AUXO no usa.", ""
    expense_id = str(payload.get("expense_id") or "")
    billed = _money(payload.get("billing_amount")) or _money(payload.get("amount"))
    if not expense_id or billed is None:
        return R.FAILED, "Falta el id o el monto del gasto.", expense_id
    merchant = payload.get("merchant") if isinstance(payload.get("merchant"), dict) else {}
    name = str((merchant or {}).get("raw_descriptor") or payload.get("payment_description") or "")
    payment_status = str(payload.get("payment_status") or "").upper()[:30]
    payment_type = str(payload.get("payment_type") or "").upper()
    if payment_type in {"DECLINED"}:
        payment_status = "DECLINED"
    amount = -abs(billed[0]) if payment_type == "REFUND" else billed[0]
    original = _money(payload.get("original_amount"))
    fields = {
        "vendor": _vendor(name),
        "amount": amount,
        "currency": billed[1],
        "original_amount": original[0] if original else None,
        "original_currency": original[1] if original else "",
        "purchased_at": _when(payload.get("purchased_at")) or timezone.now(),
        "brex_status": payment_status,
        "counts": payment_status not in _NOT_COUNTING,
        "source": VendorExpense.Source.WEBHOOK,
    }
    with transaction.atomic():
        existing = VendorExpense.objects.select_for_update().filter(brex_id=expense_id).first()
        synced = existing is not None and existing.source == VendorExpense.Source.SYNC
        if synced and existing is not None and existing.counts == fields["counts"]:
            # La sincronización trae el estado contable completo: el webhook solo puede anularlo.
            return R.PROCESSED, "Gasto ya sincronizado; sin cambios.", expense_id
        created = _upsert(expense_id, fields)
    verb = "registrado" if created else "actualizado"
    return R.PROCESSED, f"Gasto {verb} ({payment_status or 'sin estado'}).", expense_id


# --- Proveedores ------------------------------------------------------------------------------------------------


def set_vendor(*, actor: User, vendor_id: UUID, expected_version: int, is_project_cost: bool, ip: str | None) -> Vendor:
    with transaction.atomic():
        vendor = Vendor.objects.select_for_update().filter(id=vendor_id).first()
        if vendor is None:
            raise NotFound()
        check_version(vendor.version, expected_version)
        before = vendor.is_project_cost
        vendor.is_project_cost = is_project_cost
        vendor.updated_by = actor
        vendor.version += 1
        vendor.save()
        audit.record(
            "vendors.vendor.updated",
            actor_id=actor.id,
            entity_type="vendor",
            entity_id=vendor.id,
            changes={"is_project_cost": [before, is_project_cost]},
            ip=ip,
        )
    return vendor


# --- Reparto del mes --------------------------------------------------------------------------------------------


def month_bounds(month: date) -> tuple[date, date]:
    first = month.replace(day=1)
    return first, first.replace(day=calendar.monthrange(first.year, first.month)[1])


def active_projects(month: date) -> list[Project]:
    """Proyectos con al menos una asignación que se cruza con el mes."""
    first, last = month_bounds(month)
    ids = (
        Allocation.objects.filter(start_date__lte=last)
        .filter(Q(end_date__isnull=True) | Q(end_date__gte=first))
        .values_list("project_id", flat=True)
        .distinct()
    )
    return list(Project.objects.filter(id__in=ids).select_related("client").order_by("code"))


def _split(total: Decimal, parts: int) -> list[Decimal]:
    """Partes iguales al centavo; los centavos sobrantes van a los primeros proyectos (la suma cuadra)."""
    share = (total / parts).quantize(CENT, rounding=ROUND_DOWN)
    rest = int(((total - share * parts) / CENT).to_integral_value())
    return [share + (CENT if i < rest else Decimal("0")) for i in range(parts)]


def _amount(value: Decimal) -> str:
    return str(value.quantize(CENT))


def overview(month: date) -> dict[str, Any]:
    """Proveedores, gastos y reparto entre proyectos de un mes, más el estado de la conexión con Brex."""
    first, last = month_bounds(month)
    start = datetime.combine(first, time.min, tzinfo=LOCAL_TZ)
    end = datetime.combine(last + timedelta(days=1), time.min, tzinfo=LOCAL_TZ)
    expenses = list(
        VendorExpense.objects.filter(purchased_at__gte=start, purchased_at__lt=end).select_related("vendor")
    )
    by_vendor: dict[UUID, dict[str, Decimal]] = defaultdict(lambda: defaultdict(Decimal))
    counts: dict[UUID, int] = defaultdict(int)
    to_split: dict[str, Decimal] = defaultdict(Decimal)
    for e in expenses:
        if not e.counts:
            continue
        by_vendor[e.vendor_id][e.currency] += e.amount
        counts[e.vendor_id] += 1
        if e.vendor.is_project_cost:
            to_split[e.currency] += e.amount

    vendors = list(Vendor.objects.all())
    projects = active_projects(month)
    shares: dict[str, list[Decimal]] = {c: _split(t, len(projects)) for c, t in to_split.items() if projects}
    last_sync = BrexSyncRun.objects.order_by("-created_at").first()
    return {
        "month": first.strftime("%Y-%m"),
        "brex": {
            "configured": brex.is_configured(),
            "last_sync": _sync_out(last_sync),
            "events": recent_events(10),
        },
        "vendors": [
            {
                "id": str(v.id),
                "name": v.name,
                "is_project_cost": v.is_project_cost,
                "month_total": _totals(by_vendor.get(v.id, {})),
                "month_expenses": counts.get(v.id, 0),
                "version": v.version,
            }
            for v in sorted(vendors, key=lambda v: (not by_vendor.get(v.id), v.name.lower()))
        ],
        "expenses": [
            {
                "id": str(e.id),
                "vendor": {"id": str(e.vendor_id), "name": e.vendor.name},
                "memo": e.memo,
                "amount": _amount(e.amount),
                "currency": e.currency,
                "original_amount": _amount(e.original_amount) if e.original_amount is not None else None,
                "original_currency": e.original_currency,
                "purchased_at": e.purchased_at.isoformat(),
                "purchased_on": e.purchased_at.astimezone(LOCAL_TZ).date().isoformat(),
                "brex_status": e.brex_status,
                "counts": e.counts,
                "is_project_cost": e.vendor.is_project_cost,
                "source": e.source,
            }
            for e in expenses
        ],
        "distribution": {
            "total": _totals(to_split),
            "active_projects": len(projects),
            "projects": [
                {
                    "id": str(p.id),
                    "code": p.code,
                    "name": p.name,
                    "client_name": p.client.name,
                    "share": [{"currency": c, "amount": _amount(s[i])} for c, s in sorted(shares.items())],
                }
                for i, p in enumerate(projects)
            ],
        },
    }


def recent_events(limit: int = 20) -> list[dict[str, Any]]:
    return [
        {
            "id": str(e.id),
            "webhook_id": e.webhook_id,
            "event_type": e.event_type,
            "result": e.result,
            "detail": e.detail,
            "expense_brex_id": e.expense_brex_id,
            "received_at": e.created_at.isoformat(),
        }
        for e in BrexWebhookEvent.objects.order_by("-created_at")[:limit]
    ]


def _totals(amounts: dict[str, Decimal]) -> list[dict[str, str]]:
    return [{"currency": c, "amount": _amount(v)} for c, v in sorted(amounts.items())]


def _sync_out(run: BrexSyncRun | None) -> dict[str, Any] | None:
    if run is None:
        return None
    return {
        "at": run.created_at.isoformat(),
        "since": run.since.isoformat(),
        "fetched": run.fetched,
        "created": run.created,
        "updated": run.updated,
        "ok": run.ok,
        "detail": run.detail,
    }

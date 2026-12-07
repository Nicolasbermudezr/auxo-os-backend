"""Comandos de honorarios (cuentas de cobro).

Reglas:
- Cada persona envía y anula solo las suyas; lo ajeno responde 404 (salvo a quien revisa).
- Período de máximo 31 días, no futuro (tolerancia de 1 día por zona horaria) ni de hace más de 12 meses.
- Las horas trabajadas por día las calcula el sistema: 8 h de lunes a viernes no festivos en Colombia,
  menos las horas off y más las horas repuestas registradas ese día en «Mis permisos».
- No se permiten dos cuentas vigentes (enviadas o aprobadas) con períodos que se crucen.
- El documento de la cuenta de cobro es obligatorio (PDF, PNG o JPG; ver `core.private_files`).
- Revisan CEO y CTO (`fees.invoice.review`, alcance global). Nadie valida su propia cuenta.
  Rechazar exige motivo; aprobar un monto distinto al cobrado también.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID

from django.core.files.uploadedfile import UploadedFile
from django.db import transaction
from django.utils import timezone
from rest_framework import status

from auxo.access import policy
from auxo.access.roles import Perm
from auxo.audit import services as audit
from auxo.core import holidays_co, private_files
from auxo.core.concurrency import check_version
from auxo.core.errors import Forbidden, NotFound, ProblemError
from auxo.events import services as events
from auxo.fees.models import FeeInvoice, FeeInvoiceLine
from auxo.identity.models import User
from auxo.timeoff import services as timeoff

S = FeeInvoice.Status
MAX_PERIOD_DAYS = 31
DAILY_HOURS = Decimal("8")  # Jornada máxima por día hábil.
MAX_AMOUNT = Decimal("999999999999.99")
_ACTIVE = (S.SUBMITTED, S.APPROVED)


class FeeRuleViolation(ProblemError):
    def __init__(self, detail: str) -> None:
        super().__init__(
            "fee-rule-violation", "Regla de honorarios incumplida", status.HTTP_422_UNPROCESSABLE_ENTITY, detail
        )


def can_review(grants: list[policy.Grant]) -> bool:
    return policy.authorize(grants, Perm.FEES_REVIEW)


def can_see_payment(grants: list[policy.Grant]) -> bool:
    """Registro del pago, tasa USD/COP y equivalente en dólares: costos, solo el CEO (`pricing.cost.view`)."""
    return policy.authorize(grants, Perm.COST_VIEW)


def _check_period(start: date, end: date) -> None:
    today = timezone.localdate()
    if end < start:
        raise FeeRuleViolation("La fecha final del período debe ser igual o posterior a la inicial.")
    if (end - start).days + 1 > MAX_PERIOD_DAYS:
        raise FeeRuleViolation(f"El período puede cubrir como máximo {MAX_PERIOD_DAYS} días.")
    if end > today + timedelta(days=1) or start < today - timedelta(days=365):
        raise FeeRuleViolation("El período no puede ser futuro ni de hace más de 12 meses.")


@dataclass(frozen=True)
class Day:
    date: date
    scheduled: Decimal
    off: Decimal
    made_up: Decimal
    worked: Decimal
    holiday: str

    @property
    def relevant(self) -> bool:
        """Día que se guarda en la cuenta de cobro: laborable o con permisos/reposiciones."""
        return self.scheduled > 0 or self.off > 0 or self.made_up > 0

    def as_dict(self) -> dict[str, Any]:
        return {
            "date": self.date.isoformat(),
            "scheduled_hours": f"{self.scheduled:.2f}",
            "off_hours": f"{self.off:.2f}",
            "made_up_hours": f"{self.made_up:.2f}",
            "hours": f"{self.worked:.2f}",
            "holiday": self.holiday,
        }


def compute_days(user_id: UUID, start: date, end: date) -> list[Day]:
    """Horas trabajadas por día, calculadas: jornada - horas off + horas repuestas (entre 0 y 24).

    Jornada: 8 h de lunes a viernes que no sean festivos en Colombia; 0 h en fines de semana y festivos.
    """
    timeoff_by_day = {row["date"]: row for row in timeoff.daily(user_id, start, end)}
    days = []
    current = start
    while current <= end:
        row = timeoff_by_day.get(current.isoformat(), {})
        scheduled = DAILY_HOURS if holidays_co.is_business_day(current) else Decimal("0")
        off = Decimal(row.get("hours_off", "0"))
        made_up = Decimal(row.get("hours_made_up", "0"))
        worked = min(max(scheduled - off + made_up, Decimal("0")), Decimal("24"))
        days.append(Day(current, scheduled, off, made_up, worked, holidays_co.holiday_name(current) or ""))
        current += timedelta(days=1)
    return days


def preview(user_id: UUID, start: date, end: date) -> dict[str, Any]:
    """Horas calculadas por día y resumen de permisos del período, para mostrar antes de enviar."""
    _check_period(start, end)
    days = compute_days(user_id, start, end)
    return {
        "timeoff": timeoff.period_summary(user_id, start, end),
        "days": [d.as_dict() for d in days],
        "total_hours": f"{sum((d.worked for d in days), Decimal('0')):.2f}",
        "business_days": sum(1 for d in days if d.scheduled > 0),
    }


def submit_invoice(
    *,
    actor: User,
    period_start: date,
    period_end: date,
    currency: str,
    amount_requested: Decimal,
    document: UploadedFile,
    notes: str = "",
    ip: str | None = None,
) -> FeeInvoice:
    """Envía la cuenta de cobro. Las horas por día las calcula el servidor (el cliente no las envía)."""
    _check_period(period_start, period_end)
    if not Decimal("0") < amount_requested <= MAX_AMOUNT:
        raise FeeRuleViolation("El monto a cobrar debe ser mayor que cero.")

    stored: private_files.StoredEvidence | None = None
    try:
        with transaction.atomic():
            User.objects.select_for_update().filter(id=actor.id).first()  # Serializa envíos de la misma persona.
            overlap = FeeInvoice.objects.filter(
                user_id=actor.id, status__in=_ACTIVE, period_start__lte=period_end, period_end__gte=period_start
            ).first()
            if overlap is not None:
                raise FeeRuleViolation(
                    f"Ya tienes una cuenta de cobro vigente del {overlap.period_start.isoformat()} al "
                    f"{overlap.period_end.isoformat()} que se cruza con este período."
                )
            snapshot = timeoff.period_summary(actor.id, period_start, period_end)
            # Calculado dentro de la transacción (con la fila del usuario bloqueada) para que coincida con la foto.
            days = compute_days(actor.id, period_start, period_end)
            total_hours = sum((d.worked for d in days), Decimal("0"))
            if total_hours <= 0:
                raise FeeRuleViolation(
                    "El período no tiene horas trabajadas (solo fines de semana, festivos o permisos)."
                )
            try:
                stored = private_files.save(document, actor.id, prefix="fees")
            except private_files.InvalidEvidence as exc:
                raise FeeRuleViolation(str(exc)) from exc
            invoice = FeeInvoice.objects.create(
                user=actor,
                period_start=period_start,
                period_end=period_end,
                total_hours=total_hours,
                amount_requested=amount_requested,
                currency=currency,
                notes=notes.strip(),
                document_key=stored.key,
                document_name=stored.name,
                document_content_type=stored.content_type,
                document_size=stored.size,
                document_sha256=stored.sha256,
                timeoff_hours_off=Decimal(snapshot["hours_off"]),
                timeoff_hours_made_up=Decimal(snapshot["hours_made_up"]),
                timeoff_pending_total=Decimal(snapshot["pending_total"]),
            )
            FeeInvoiceLine.objects.bulk_create(
                [
                    FeeInvoiceLine(
                        invoice=invoice,
                        date=d.date,
                        scheduled_hours=d.scheduled,
                        off_hours=d.off,
                        made_up_hours=d.made_up,
                        hours=d.worked,
                        holiday=d.holiday,
                    )
                    for d in days
                    if d.relevant
                ]
            )
            audit.record(
                "fees.invoice.submitted",
                actor_id=actor.id,
                entity_type="fee_invoice",
                entity_id=invoice.id,
                changes={
                    "period": f"{period_start.isoformat()}/{period_end.isoformat()}",
                    "total_hours": str(invoice.total_hours),
                    "amount_requested": str(amount_requested),
                    "currency": currency,
                    "document_sha256": stored.sha256,
                    "timeoff_pending_total": snapshot["pending_total"],
                },
                ip=ip,
            )
            events.publish("fees.invoice_submitted", "fee_invoice", invoice.id, {"user_id": str(actor.id)})
    except Exception:
        if stored is not None:
            private_files.delete(stored.key)
        raise
    return invoice


def cancel_invoice(*, actor: User, invoice_id: UUID, expected_version: int, ip: str | None = None) -> FeeInvoice:
    with transaction.atomic():
        invoice = FeeInvoice.objects.select_for_update().filter(id=invoice_id, user_id=actor.id).first()
        if invoice is None:
            raise NotFound()
        check_version(invoice.version, expected_version)
        if invoice.status != S.SUBMITTED:
            raise FeeRuleViolation("Solo se puede anular una cuenta de cobro que aún no ha sido revisada.")
        invoice.status = S.CANCELLED
        invoice.cancelled_at = timezone.now()
        invoice.version += 1
        invoice.save(update_fields=["status", "cancelled_at", "version", "updated_at"])
        audit.record(
            "fees.invoice.cancelled", actor_id=actor.id, entity_type="fee_invoice", entity_id=invoice.id, ip=ip
        )
        events.publish("fees.invoice_cancelled", "fee_invoice", invoice.id, {"user_id": str(actor.id)})
    return invoice


def review_invoice(
    *,
    actor: User,
    grants: list[policy.Grant],
    invoice_id: UUID,
    expected_version: int,
    decision: str,
    approved_amount: Decimal | None = None,
    note: str = "",
    ip: str | None = None,
) -> FeeInvoice:
    if not can_review(grants):
        raise Forbidden()
    note = note.strip()
    with transaction.atomic():
        invoice = FeeInvoice.objects.select_for_update().filter(id=invoice_id).first()
        if invoice is None:
            raise NotFound()
        if invoice.user_id == actor.id:
            raise Forbidden("No puedes validar tu propia cuenta de cobro.")
        check_version(invoice.version, expected_version)
        if invoice.status != S.SUBMITTED:
            raise FeeRuleViolation("La cuenta de cobro ya fue revisada o anulada.")
        if decision == "REJECT":
            if len(note) < 3:
                raise FeeRuleViolation("Indica el motivo del rechazo.")
            invoice.status = S.REJECTED
            invoice.approved_amount = None
        elif decision == "APPROVE":
            amount = invoice.amount_requested if approved_amount is None else approved_amount
            if not Decimal("0") < amount <= MAX_AMOUNT:
                raise FeeRuleViolation("El monto aprobado debe ser mayor que cero.")
            if amount != invoice.amount_requested and len(note) < 3:
                raise FeeRuleViolation("Explica por qué el monto aprobado es distinto al cobrado.")
            invoice.status = S.APPROVED
            invoice.approved_amount = amount
        else:
            raise FeeRuleViolation("Decisión inválida.")
        invoice.reviewed_by = actor
        invoice.reviewed_at = timezone.now()
        invoice.review_note = note
        invoice.version += 1
        invoice.save()
        audit.record(
            f"fees.invoice.{'approved' if decision == 'APPROVE' else 'rejected'}",
            actor_id=actor.id,
            entity_type="fee_invoice",
            entity_id=invoice.id,
            changes={
                "amount_requested": str(invoice.amount_requested),
                "approved_amount": str(invoice.approved_amount) if invoice.approved_amount is not None else None,
                "currency": invoice.currency,
            },
            justification=note,
            ip=ip,
        )
        events.publish(
            "fees.invoice_reviewed",
            "fee_invoice",
            invoice.id,
            {"user_id": str(invoice.user_id), "status": invoice.status},
        )
    return invoice


FX_MIN = Decimal("1000")  # Rango razonable de pesos por dólar: atrapa errores de digitación (p. ej. 4,1).
FX_MAX = Decimal("20000")


def record_payment(
    *,
    actor: User,
    grants: list[policy.Grant],
    invoice_id: UUID,
    expected_version: int,
    paid_on: date,
    fx_usd_cop: Decimal | None = None,
    note: str = "",
    ip: str | None = None,
) -> FeeInvoice:
    """Marca como pagada una cuenta aprobada (o corrige su pago). Solo el CEO (costos), nunca la propia.

    En COP la tasa USD/COP con que se cerró el pago es obligatoria; en USD no aplica.
    """
    if not can_see_payment(grants):
        raise Forbidden("El pago y su tasa USD/COP los registra el CEO.")
    today = timezone.localdate()
    if paid_on > today + timedelta(days=1) or paid_on < today - timedelta(days=730):
        raise FeeRuleViolation("La fecha de pago no puede ser futura ni de hace más de 2 años.")
    with transaction.atomic():
        invoice = FeeInvoice.objects.select_for_update().filter(id=invoice_id).first()
        if invoice is None:
            raise NotFound()
        if invoice.user_id == actor.id:
            raise Forbidden("No puedes registrar el pago de tu propia cuenta de cobro.")
        check_version(invoice.version, expected_version)
        if invoice.status != S.APPROVED or invoice.approved_amount is None:
            raise FeeRuleViolation("Solo se registra el pago de una cuenta de cobro aprobada.")
        if paid_on < invoice.period_start:
            raise FeeRuleViolation("La fecha de pago no puede ser anterior al período cobrado.")
        if invoice.currency == FeeInvoice.Currency.COP:
            if fx_usd_cop is None:
                raise FeeRuleViolation("Indica la tasa USD/COP con la que se cerró el pago.")
            if not FX_MIN <= fx_usd_cop <= FX_MAX:
                raise FeeRuleViolation("La tasa USD/COP debe estar entre 1.000 y 20.000 pesos por dólar.")
            usd = (invoice.approved_amount / fx_usd_cop).quantize(Decimal("0.01"))
        else:
            fx_usd_cop = None
            usd = invoice.approved_amount
        correction = invoice.paid_on is not None
        invoice.paid_on = paid_on
        invoice.paid_by = actor
        invoice.payment_fx_usd_cop = fx_usd_cop
        invoice.paid_amount_usd = usd
        invoice.payment_note = note.strip()[:300]
        invoice.version += 1
        invoice.save()
        audit.record(
            "fees.invoice.payment_corrected" if correction else "fees.invoice.paid",
            actor_id=actor.id,
            entity_type="fee_invoice",
            entity_id=invoice.id,
            changes={
                "paid_on": paid_on.isoformat(),
                "currency": invoice.currency,
                "amount": str(invoice.approved_amount),
                "fx_usd_cop": str(fx_usd_cop) if fx_usd_cop is not None else None,
                "amount_usd": str(usd),
            },
            ip=ip,
        )
        events.publish("fees.invoice_paid", "fee_invoice", invoice.id, {"user_id": str(invoice.user_id)})
    return invoice


def visible_invoice(*, actor: User, grants: list[policy.Grant], invoice_id: UUID) -> FeeInvoice:
    """La cuenta de cobro es visible para su dueño y para quien revisa; para los demás no existe."""
    invoice = FeeInvoice.objects.select_related("user", "reviewed_by", "paid_by").filter(id=invoice_id).first()
    if invoice is None or (invoice.user_id != actor.id and not can_review(grants)):
        raise NotFound()
    return invoice


def live_timeoff(invoice: FeeInvoice) -> dict[str, Any]:
    """Situación actual de permisos del período (puede diferir de la foto tomada al enviar)."""
    return timeoff.period_summary(invoice.user_id, invoice.period_start, invoice.period_end)

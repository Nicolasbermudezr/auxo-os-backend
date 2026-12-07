"""Comandos del módulo de permisos fuera del trabajo.

Reglas:
- Cada persona registra y anula solo lo suyo (lo ajeno responde 404, sin revelar que existe).
- Horas en múltiplos de 0,25 entre 0,25 y 24.
- Una reposición exige confirmación explícita (`confirmed=True`), evidencia (descripción o documento),
  una fecha no futura y no puede superar el saldo pendiente.
- Anular un permiso no puede dejar más horas repuestas que horas off.
- Las operaciones que cambian el saldo bloquean la fila del usuario para serializar el cálculo.
- Toda modificación deja auditoría y evento en la misma transacción.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID

from django.core.files.uploadedfile import UploadedFile
from django.db import transaction
from django.db.models import DecimalField, Q, Sum, Value
from django.db.models.functions import Coalesce
from django.utils import timezone
from rest_framework import status

from auxo.access import policy
from auxo.access.models import RoleAssignment
from auxo.access.roles import Perm, ScopeType
from auxo.audit import services as audit
from auxo.core import private_files as evidence
from auxo.core.concurrency import check_version
from auxo.core.errors import NotFound, ProblemError
from auxo.events import services as events
from auxo.identity.models import User
from auxo.timeoff.models import Status, TimeOffEntry, TimeOffMakeup

QUARTER = Decimal("0.25")
MIN_HOURS = Decimal("0.25")
MAX_HOURS = Decimal("24")
WINDOW = timedelta(days=365)


class TimeOffRuleViolation(ProblemError):
    def __init__(self, detail: str) -> None:
        super().__init__(
            "timeoff-rule-violation", "Regla de permisos incumplida", status.HTTP_422_UNPROCESSABLE_ENTITY, detail
        )


@dataclass(frozen=True)
class Summary:
    hours_off: Decimal
    hours_made_up: Decimal

    @property
    def pending(self) -> Decimal:
        return max(self.hours_off - self.hours_made_up, Decimal("0"))

    def as_dict(self) -> dict[str, str]:
        return {
            "hours_off": f"{self.hours_off:.2f}",
            "hours_made_up": f"{self.hours_made_up:.2f}",
            "pending": f"{self.pending:.2f}",
        }


_ZERO = Value(Decimal("0"), output_field=DecimalField(max_digits=10, decimal_places=2))


def summary(user_id: UUID) -> Summary:
    off = TimeOffEntry.objects.filter(user_id=user_id, status=Status.ACTIVE).aggregate(
        total=Coalesce(Sum("hours"), _ZERO)
    )["total"]
    made_up = TimeOffMakeup.objects.filter(user_id=user_id, status=Status.ACTIVE).aggregate(
        total=Coalesce(Sum("hours"), _ZERO)
    )["total"]
    return Summary(hours_off=off, hours_made_up=made_up)


def period_summary(user_id: UUID, first: date, last: date) -> dict[str, str]:
    """Horas off y repuestas vigentes dentro de [first, last], y el saldo pendiente total de la persona."""
    off = TimeOffEntry.objects.filter(user_id=user_id, status=Status.ACTIVE, date__range=(first, last)).aggregate(
        total=Coalesce(Sum("hours"), _ZERO)
    )["total"]
    made_up = TimeOffMakeup.objects.filter(user_id=user_id, status=Status.ACTIVE, date__range=(first, last)).aggregate(
        total=Coalesce(Sum("hours"), _ZERO)
    )["total"]
    return {
        "hours_off": f"{off:.2f}",
        "hours_made_up": f"{made_up:.2f}",
        "pending_total": f"{summary(user_id).pending:.2f}",
    }


def _check_hours(hours: Decimal) -> None:
    if hours < MIN_HOURS or hours > MAX_HOURS or hours % QUARTER != 0:
        raise TimeOffRuleViolation("Las horas deben estar entre 0,25 y 24, en múltiplos de 0,25 (15 minutos).")


def _lock_user(user_id: UUID) -> None:
    User.objects.select_for_update().filter(id=user_id).first()


def _fmt(hours: Decimal) -> str:
    return f"{hours:.2f}".rstrip("0").rstrip(".")


# --- Permisos (horas off) ------------------------------------------------------------------------


MAX_RANGE_DAYS = 31


def range_days(start: date, end: date | None, *, skip_weekends: bool) -> list[date]:
    """Días que cubre un registro: uno solo, o cada día del rango (opcionalmente sin sábados ni domingos)."""
    if end is None or end == start:
        return [start]
    if end < start:
        raise TimeOffRuleViolation("La fecha final debe ser posterior a la inicial.")
    if (end - start).days + 1 > MAX_RANGE_DAYS:
        raise TimeOffRuleViolation(f"Un rango puede cubrir como máximo {MAX_RANGE_DAYS} días.")
    days = [start + timedelta(days=i) for i in range((end - start).days + 1)]
    if skip_weekends:
        days = [d for d in days if d.weekday() < 5]
    if not days:
        raise TimeOffRuleViolation("El rango no contiene días hábiles.")
    return days


def register_time_off(
    *,
    actor: User,
    date_: date,
    hours: Decimal,
    category: str,
    description: str = "",
    end_date: date | None = None,
    skip_weekends: bool = True,
    ip: str | None = None,
) -> list[TimeOffEntry]:
    """Registra `hours` en un día, o `hours` en **cada** día del rango [date_, end_date] (un registro por día)."""
    _check_hours(hours)
    days = range_days(date_, end_date, skip_weekends=skip_weekends)
    today = timezone.localdate()
    if not (today - WINDOW <= days[0] and days[-1] <= today + WINDOW):
        raise TimeOffRuleViolation("Las fechas del permiso deben estar dentro de los últimos o próximos 12 meses.")
    description = description.strip()
    with transaction.atomic():
        _lock_user(actor.id)
        # Un mismo día no puede sumar más de 24 h off.
        taken = dict(
            TimeOffEntry.objects.filter(user_id=actor.id, status=Status.ACTIVE, date__in=days)
            .values("date")
            .annotate(total=Sum("hours"))
            .values_list("date", "total")
        )
        over = [d for d in days if taken.get(d, Decimal("0")) + hours > MAX_HOURS]
        if over:
            raise TimeOffRuleViolation(f"El {over[0].isoformat()} superaría 24 h off registradas en el día.")
        entries = TimeOffEntry.objects.bulk_create(
            [TimeOffEntry(user=actor, date=d, hours=hours, category=category, description=description) for d in days]
        )
        for entry in entries:
            audit.record(
                "timeoff.entry.created",
                actor_id=actor.id,
                entity_type="timeoff_entry",
                entity_id=entry.id,
                changes={"date": entry.date.isoformat(), "hours": str(hours), "category": category},
                ip=ip,
            )
        events.publish(
            "timeoff.entries_created",
            "user",
            actor.id,
            {"entry_ids": [str(e.id) for e in entries], "days": len(entries), "hours_per_day": str(hours)},
        )
    return entries


def daily(user_id: UUID, first: date, last: date) -> list[dict[str, str]]:
    """Horas off y repuestas por día (vigentes) entre `first` y `last`, incluidos los días en cero."""
    off = dict(
        TimeOffEntry.objects.filter(user_id=user_id, status=Status.ACTIVE, date__range=(first, last))
        .values("date")
        .annotate(total=Sum("hours"))
        .values_list("date", "total")
    )
    made_up = dict(
        TimeOffMakeup.objects.filter(user_id=user_id, status=Status.ACTIVE, date__range=(first, last))
        .values("date")
        .annotate(total=Sum("hours"))
        .values_list("date", "total")
    )
    out = []
    for i in range((last - first).days + 1):
        d = first + timedelta(days=i)
        out.append(
            {
                "date": d.isoformat(),
                "hours_off": f"{off.get(d) or Decimal('0'):.2f}",
                "hours_made_up": f"{made_up.get(d) or Decimal('0'):.2f}",
            }
        )
    return out


def cancel_time_off(*, actor: User, entry_id: UUID, expected_version: int, ip: str | None = None) -> TimeOffEntry:
    with transaction.atomic():
        _lock_user(actor.id)
        entry = TimeOffEntry.objects.select_for_update().filter(id=entry_id, user_id=actor.id).first()
        if entry is None:
            raise NotFound()
        check_version(entry.version, expected_version)
        if entry.status != Status.ACTIVE:
            raise TimeOffRuleViolation("El permiso ya está anulado.")
        current = summary(actor.id)
        if current.hours_off - entry.hours < current.hours_made_up:
            raise TimeOffRuleViolation(
                "No se puede anular: quedarían más horas repuestas que horas off. Anula primero una reposición."
            )
        entry.status = Status.CANCELLED
        entry.cancelled_at = timezone.now()
        entry.version += 1
        entry.save(update_fields=["status", "cancelled_at", "version", "updated_at"])
        audit.record(
            "timeoff.entry.cancelled",
            actor_id=actor.id,
            entity_type="timeoff_entry",
            entity_id=entry.id,
            changes={"hours": str(entry.hours)},
            ip=ip,
        )
        events.publish("timeoff.entry_cancelled", "timeoff_entry", entry.id, {"user_id": str(actor.id)})
    return entry


# --- Reposiciones ---------------------------------------------------------------------------------


def register_makeup(
    *,
    actor: User,
    date_: date,
    hours: Decimal,
    description: str = "",
    document: UploadedFile | None = None,
    confirmed: bool,
    ip: str | None = None,
) -> TimeOffMakeup:
    if not confirmed:
        raise TimeOffRuleViolation("Debes confirmar la reposición antes de registrarla.")
    _check_hours(hours)
    today = timezone.localdate()
    # +1 día de tolerancia por zonas horarias (el servidor trabaja en UTC).
    if not (today - WINDOW <= date_ <= today + timedelta(days=1)):
        raise TimeOffRuleViolation("La fecha de reposición no puede ser futura ni de hace más de 12 meses.")
    description = description.strip()
    if not description and document is None:
        raise TimeOffRuleViolation("Adjunta un documento de evidencia o escribe una descripción.")

    stored: evidence.StoredEvidence | None = None
    try:
        with transaction.atomic():
            _lock_user(actor.id)
            pending = summary(actor.id).pending
            if hours > pending:
                raise TimeOffRuleViolation(
                    f"Solo tienes {_fmt(pending)} h pendientes por reponer; no puedes reponer {_fmt(hours)} h."
                )
            if document is not None:
                try:
                    stored = evidence.save(document, actor.id)
                except evidence.InvalidEvidence as exc:
                    raise TimeOffRuleViolation(str(exc)) from exc
            makeup = TimeOffMakeup.objects.create(
                user=actor,
                date=date_,
                hours=hours,
                description=description,
                evidence_key=stored.key if stored else "",
                evidence_name=stored.name if stored else "",
                evidence_content_type=stored.content_type if stored else "",
                evidence_size=stored.size if stored else None,
                evidence_sha256=stored.sha256 if stored else "",
                confirmed_at=timezone.now(),
            )
            audit.record(
                "timeoff.makeup.created",
                actor_id=actor.id,
                entity_type="timeoff_makeup",
                entity_id=makeup.id,
                changes={
                    "date": date_.isoformat(),
                    "hours": str(hours),
                    "evidence_sha256": stored.sha256 if stored else "",
                    "has_description": bool(description),
                },
                ip=ip,
            )
            events.publish("timeoff.makeup_created", "timeoff_makeup", makeup.id, {"user_id": str(actor.id)})
    except Exception:
        # Si la transacción no se confirma, el archivo no debe quedar huérfano.
        if stored is not None:
            evidence.delete(stored.key)
        raise
    return makeup


def cancel_makeup(*, actor: User, makeup_id: UUID, expected_version: int, ip: str | None = None) -> TimeOffMakeup:
    with transaction.atomic():
        _lock_user(actor.id)
        makeup = TimeOffMakeup.objects.select_for_update().filter(id=makeup_id, user_id=actor.id).first()
        if makeup is None:
            raise NotFound()
        check_version(makeup.version, expected_version)
        if makeup.status != Status.ACTIVE:
            raise TimeOffRuleViolation("La reposición ya está anulada.")
        makeup.status = Status.CANCELLED
        makeup.cancelled_at = timezone.now()
        makeup.version += 1
        makeup.save(update_fields=["status", "cancelled_at", "version", "updated_at"])
        # El documento se conserva: la reposición anulada sigue siendo parte del historial auditado.
        audit.record(
            "timeoff.makeup.cancelled",
            actor_id=actor.id,
            entity_type="timeoff_makeup",
            entity_id=makeup.id,
            changes={"hours": str(makeup.hours)},
            ip=ip,
        )
        events.publish("timeoff.makeup_cancelled", "timeoff_makeup", makeup.id, {"user_id": str(actor.id)})
    return makeup


def own_makeup_with_evidence(*, actor: User, makeup_id: UUID) -> TimeOffMakeup:
    makeup = TimeOffMakeup.objects.filter(id=makeup_id, user_id=actor.id).exclude(evidence_key="").first()
    if makeup is None:
        raise NotFound()
    return makeup


# --- Resumen del equipo (solo totales; sin motivos ni documentos) -------------------------------------


def team_summary(grants: list[policy.Grant]) -> list[dict[str, Any]]:
    """Totales por persona visible: todas (alcance global) o los miembros de los proyectos a cargo."""
    projects = policy.scope_ids(grants, Perm.TIMESHEET_VIEW_OTHERS, ScopeType.PROJECT)
    users = User.objects.filter(status=User.Status.ACTIVE)
    if projects is not None:
        now = timezone.now()
        member_ids = (
            RoleAssignment.objects.filter(revoked_at__isnull=True, scope_type=ScopeType.PROJECT, scope_id__in=projects)
            .filter(Q(valid_until__isnull=True) | Q(valid_until__gt=now))
            .values("user_id")
        )
        users = users.filter(id__in=member_ids)

    off = dict(
        TimeOffEntry.objects.filter(status=Status.ACTIVE, user__in=users)
        .values("user_id")
        .annotate(total=Sum("hours"))
        .values_list("user_id", "total")
    )
    made_up = dict(
        TimeOffMakeup.objects.filter(status=Status.ACTIVE, user__in=users)
        .values("user_id")
        .annotate(total=Sum("hours"))
        .values_list("user_id", "total")
    )
    rows = []
    for user in users.order_by("full_name", "email"):
        if user.id not in off and user.id not in made_up:
            continue
        s = Summary(hours_off=off.get(user.id) or Decimal("0"), hours_made_up=made_up.get(user.id) or Decimal("0"))
        rows.append({"user_id": str(user.id), "name": user.display_name, **s.as_dict()})
    return rows

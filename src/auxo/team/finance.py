"""Finanzas del equipo (Finanzas: Equipo y márgenes). Solo el CEO (`pricing.cost.view`).

- **Roles del equipo** (`TeamRole`): margen objetivo obligatorio en % sobre la venta y costo de referencia.
- **Costo** por hora: el pactado con cada persona (vigente, team.services) o el propio de la asignación, en USD o COP.
- **Venta** por hora calculada: costo / (1 - margen), con el margen propio de la persona o, si no tiene, el de su
  rol (40 % sobre 30 USD/h = 50 USD/h). Queda en la moneda del costo.
- **Tarifario por cliente** (`ClientRoleRate`): lo que cada cliente paga por hora de cada rol.
- **Venta efectiva** de una persona en un proyecto: la propia de la asignación → la del tarifario del cliente para
  su rol → la calculada con costo + margen. Solo alimenta los márgenes: la factura al cliente sigue usando la
  tarifa del proyecto.
- **Tasa USD/COP** para pasar a dólares lo que se paga en pesos: la de los pagos cerrados del mes (Honorarios →
  «Marcar como pagada», ponderada por monto); si aún no hay pago, la tasa de referencia del mes (o la última).
- **Margen** = tarifa de venta - costo, por hora y por mes (horas asignadas al mes), todo en USD.
"""

from __future__ import annotations

import calendar
from collections import defaultdict
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any
from uuid import UUID

from django.db import IntegrityError, transaction
from django.db.models import Q
from django.utils import timezone

from auxo.access import policy
from auxo.audit import services as audit
from auxo.core.concurrency import check_version
from auxo.core.errors import ConflictError, NotFound
from auxo.delivery.models import Client
from auxo.fees.models import FeeInvoice
from auxo.identity.models import User
from auxo.team.models import (
    ALLOCATION_ROLES,
    Allocation,
    ClientRoleRate,
    CostRate,
    Currency,
    EmployeeProfile,
    FxReferenceRate,
    MemberFinance,
    TeamRole,
    default_role_margin,
)
from auxo.team.services import TeamRuleViolation, _effective, _name, _rates_by_user, _require_costs

CENT = Decimal("0.01")
ZERO = Decimal("0")
FX_MIN = Decimal("1000")
FX_MAX = Decimal("20000")
MAX_RATE = Decimal("9999999999.99")
MAX_MARGIN_PCT = Decimal("95")


def _money(value: Decimal | None) -> str | None:
    return None if value is None else f"{value.quantize(CENT, rounding=ROUND_HALF_UP):.2f}"


def _check_pair(amount: Decimal | None, currency: str, label: str) -> None:
    if (amount is None) != (not currency):
        raise TeamRuleViolation(f"Indica {label} y su moneda, o deja ambos vacíos.")
    if amount is not None and not ZERO < amount <= MAX_RATE:
        raise TeamRuleViolation(f"{label[0].upper()}{label[1:]} debe ser mayor que cero.")


def _check_margin(value: Decimal) -> None:
    if not ZERO < value <= MAX_MARGIN_PCT:
        raise TeamRuleViolation(f"El margen debe ser mayor que 0 % y como máximo {MAX_MARGIN_PCT} %.")


def _check_fx(value: Decimal) -> None:
    if not FX_MIN <= value <= FX_MAX:
        raise TeamRuleViolation("La tasa USD/COP debe estar entre 1.000 y 20.000 pesos por dólar.")


def month_bounds(month: date) -> tuple[date, date]:
    first = month.replace(day=1)
    return first, first.replace(day=calendar.monthrange(first.year, first.month)[1])


# --- Roles del equipo ------------------------------------------------------------------------------


def role_out(role: TeamRole, members: int = 0, *, default: Decimal | None = None) -> dict[str, Any]:
    return {
        "id": str(role.id),
        "name": role.name,
        "description": role.description,
        # Margen que rige (propio o el por defecto) y si sigue el por defecto (cambia cuando cambia la variable).
        "target_margin_pct": _money(role.effective_margin_pct(default)),
        "follows_default": role.follows_default_margin,
        "project_access": role.project_access,
        "reference_cost": _money(role.reference_cost),
        "reference_cost_currency": role.reference_cost_currency,
        "is_active": role.is_active,
        "members": members,
        "version": role.version,
    }


def list_roles(grants: list[policy.Grant]) -> list[dict[str, Any]]:
    _require_costs(grants)
    counts: dict[UUID, int] = defaultdict(int)
    for role_id in MemberFinance.objects.exclude(team_role=None).values_list("team_role_id", flat=True):
        counts[role_id] += 1
    roles = TeamRole.objects.order_by("-is_active", "name")
    default = default_role_margin()
    return [role_out(r, counts[r.id], default=default) for r in roles]


# --- Margen por defecto (variable editable en vivo, django-constance) ------------------------------


def get_default_margin(grants: list[policy.Grant]) -> dict[str, Any]:
    _require_costs(grants)
    return {
        "default_margin_pct": _money(default_role_margin()),
        "roles_following": TeamRole.objects.filter(target_margin_pct__isnull=True).count(),
    }


def set_default_margin(*, actor: User, grants: list[policy.Grant], value: Decimal, ip: str | None = None) -> None:
    """Cambia el margen por defecto: rige de inmediato en todos los roles sin margen propio."""
    from constance import config

    _require_costs(grants)
    _check_margin(value)
    before = default_role_margin()
    with transaction.atomic():
        config.DEFAULT_ROLE_MARGIN_PCT = value
        audit.record(
            "team.default_margin.set",
            actor_id=actor.id,
            entity_type="setting",
            entity_id="DEFAULT_ROLE_MARGIN_PCT",
            changes={"default_margin_pct": [_money(before), _money(value)]},
            ip=ip,
        )


def _role_fields(data: dict[str, Any]) -> dict[str, Any]:
    name = " ".join(str(data["name"]).split())[:80]
    if len(name) < 2:
        raise TeamRuleViolation("El rol necesita un nombre.")
    # Sin margen propio el rol sigue el margen por defecto (siempre tiene uno que rige).
    margin = data.get("target_margin_pct")
    if margin is not None:
        _check_margin(margin)
    access = data.get("project_access")
    if access not in {r.value for r in ALLOCATION_ROLES}:
        raise TeamRuleViolation("Elige el permiso que da el rol en un proyecto.")
    _check_pair(data.get("reference_cost"), data.get("reference_cost_currency", ""), "el costo de referencia")
    return {
        "name": name,
        "description": str(data.get("description", "")).strip()[:300],
        "target_margin_pct": margin,
        "project_access": access,
        "reference_cost": data.get("reference_cost"),
        "reference_cost_currency": data.get("reference_cost_currency", ""),
    }


def create_role(*, actor: User, grants: list[policy.Grant], data: dict[str, Any], ip: str | None = None) -> TeamRole:
    _require_costs(grants)
    fields = _role_fields(data)
    try:
        with transaction.atomic():
            role = TeamRole.objects.create(**fields, created_by=actor)
            audit.record(
                "team.role.created",
                actor_id=actor.id,
                entity_type="team_role",
                entity_id=role.id,
                changes={**{k: str(v) if v is not None else None for k, v in fields.items()}},
                ip=ip,
            )
    except IntegrityError as exc:
        raise ConflictError("Ya existe un rol con ese nombre.") from exc
    return role


def update_role(
    *,
    actor: User,
    grants: list[policy.Grant],
    role_id: UUID,
    expected_version: int,
    data: dict[str, Any],
    ip: str | None = None,
) -> TeamRole:
    _require_costs(grants)
    fields = _role_fields(data)
    try:
        with transaction.atomic():
            role = TeamRole.objects.select_for_update().filter(id=role_id).first()
            if role is None:
                raise NotFound()
            check_version(role.version, expected_version)
            before = {k: str(getattr(role, k)) if getattr(role, k) is not None else None for k in fields}
            for key, value in fields.items():
                setattr(role, key, value)
            role.is_active = bool(data.get("is_active", True))
            role.version += 1
            role.save()
            audit.record(
                "team.role.updated",
                actor_id=actor.id,
                entity_type="team_role",
                entity_id=role.id,
                changes={
                    "before": before,
                    "after": {k: str(v) if v is not None else None for k, v in fields.items()},
                    "is_active": role.is_active,
                },
                ip=ip,
            )
    except IntegrityError as exc:
        raise ConflictError("Ya existe un rol con ese nombre.") from exc
    return role


# --- Rol y margen de la persona -------------------------------------------------------------------


def set_member_finance(
    *,
    actor: User,
    grants: list[policy.Grant],
    user_id: UUID,
    expected_version: int,
    team_role_id: UUID,
    target_margin_pct: Decimal | None = None,
    extra_role_ids: list[UUID] | None = None,
    ip: str | None = None,
) -> MemberFinance:
    """Rol principal (obligatorio; de él sale el margen), otros roles que también cumple y margen propio (None = el
    de su rol principal). `expected_version` 0 = aún no tiene. `extra_role_ids` None = no cambian."""
    _require_costs(grants)
    if target_margin_pct is not None:
        _check_margin(target_margin_pct)
    with transaction.atomic():
        target = User.objects.select_for_update().filter(id=user_id).first()
        if target is None:
            raise NotFound()
        if target.status == User.Status.DEACTIVATED:
            raise TeamRuleViolation("La persona está desactivada.")
        role = TeamRole.objects.filter(id=team_role_id).first()
        if role is None:
            raise TeamRuleViolation("El rol no existe.")
        current = MemberFinance.objects.select_for_update().filter(user=target).first()
        check_version(current.version if current else 0, expected_version)
        if not role.is_active and (current is None or current.team_role_id != role.id):
            raise TeamRuleViolation("Ese rol está inactivo.")
        finance = current or MemberFinance(user=target, version=0, updated_by=actor)
        finance.team_role = role
        finance.target_margin_pct = target_margin_pct
        finance.updated_by = actor
        finance.version += 1
        finance.save()
        if extra_role_ids is not None:
            wanted = set(extra_role_ids) - {role.id}
            kept = {r.id for r in finance.extra_roles.all()}
            extras = list(TeamRole.objects.filter(id__in=wanted))
            if len(extras) != len(wanted):
                raise TeamRuleViolation("Alguno de los roles no existe.")
            if any(not r.is_active and r.id not in kept for r in extras):
                raise TeamRuleViolation("Alguno de los roles está inactivo.")
            finance.extra_roles.set(extras)
        audit.record(
            "team.member_finance.set",
            actor_id=actor.id,
            entity_type="user",
            entity_id=target.id,
            changes={
                "team_role": role.name,
                "extra_roles": sorted(r.name for r in finance.extra_roles.all()),
                "target_margin_pct": _money(target_margin_pct),
            },
            ip=ip,
        )
    return finance


# --- Tarifario por cliente ------------------------------------------------------------------------


def _client_rate_out(rate: ClientRoleRate) -> dict[str, Any]:
    return {
        "id": str(rate.id),
        "team_role": {"id": str(rate.team_role_id), "name": rate.team_role.name},
        "bill_rate": _money(rate.bill_rate),
        "bill_currency": rate.bill_currency,
        "note": rate.note,
        "updated_by": _name(rate.updated_by),
        "updated_at": rate.updated_at.isoformat(),
        "version": rate.version,
    }


def client_rates(grants: list[policy.Grant]) -> dict[str, Any]:
    """Clientes activos (y los inactivos con tarifas) con su tarifario por rol, y los roles para completarlo."""
    _require_costs(grants)
    by_client: dict[UUID, list[dict[str, Any]]] = defaultdict(list)
    for rate in ClientRoleRate.objects.select_related("team_role", "updated_by").order_by("team_role__name"):
        by_client[rate.client_id].append(_client_rate_out(rate))
    clients = Client.objects.filter(Q(status=Client.Status.ACTIVE) | Q(id__in=list(by_client))).order_by("name")
    return {
        "clients": [
            {"id": str(c.id), "code": c.code, "name": c.name, "status": c.status, "rates": by_client.get(c.id, [])}
            for c in clients
        ],
        "roles": list_roles(grants),
    }


def set_client_rate(
    *,
    actor: User,
    grants: list[policy.Grant],
    client_id: UUID,
    role_id: UUID,
    expected_version: int,
    bill_rate: Decimal,
    bill_currency: str,
    note: str = "",
    ip: str | None = None,
) -> ClientRoleRate:
    """Crea o cambia la tarifa del cliente para un rol. `expected_version` 0 = aún no existe."""
    _require_costs(grants)
    if not ZERO < bill_rate <= MAX_RATE:
        raise TeamRuleViolation("La tarifa debe ser mayor que cero.")
    with transaction.atomic():
        client = Client.objects.select_for_update().filter(id=client_id).first()
        role = TeamRole.objects.filter(id=role_id).first()
        if client is None or role is None:
            raise NotFound()
        current = ClientRoleRate.objects.select_for_update().filter(client=client, team_role=role).first()
        check_version(current.version if current else 0, expected_version)
        if current is None and not role.is_active:
            raise TeamRuleViolation("Ese rol está inactivo.")
        before = {"bill_rate": _money(current.bill_rate), "bill_currency": current.bill_currency} if current else None
        rate = current or ClientRoleRate(client=client, team_role=role, version=0, updated_by=actor)
        rate.bill_rate = bill_rate
        rate.bill_currency = bill_currency
        rate.note = note.strip()[:300]
        rate.updated_by = actor
        rate.version += 1
        rate.save()
        audit.record(
            "team.client_rate.set",
            actor_id=actor.id,
            entity_type="client",
            entity_id=client.id,
            company_id=client.company_id,
            changes={
                "team_role": role.name,
                "before": before,
                "after": {"bill_rate": _money(bill_rate), "bill_currency": bill_currency},
            },
            ip=ip,
        )
    return rate


def delete_client_rate(
    *,
    actor: User,
    grants: list[policy.Grant],
    client_id: UUID,
    role_id: UUID,
    expected_version: int,
    ip: str | None = None,
) -> None:
    """Quita la tarifa del cliente para un rol: vuelve a regir la venta calculada con costo + margen."""
    _require_costs(grants)
    with transaction.atomic():
        rate = (
            ClientRoleRate.objects.select_for_update()
            .select_related("client", "team_role")
            .filter(client_id=client_id, team_role_id=role_id)
            .first()
        )
        if rate is None:
            raise NotFound()
        check_version(rate.version, expected_version)
        audit.record(
            "team.client_rate.removed",
            actor_id=actor.id,
            entity_type="client",
            entity_id=rate.client_id,
            company_id=rate.client.company_id,
            changes={"team_role": rate.team_role.name, "bill_rate": _money(rate.bill_rate)},
            ip=ip,
        )
        rate.delete()


# --- Tasa USD/COP ---------------------------------------------------------------------------------


def set_reference_rate(
    *, actor: User, grants: list[policy.Grant], month: date, usd_cop: Decimal, note: str = "", ip: str | None = None
) -> FxReferenceRate:
    _require_costs(grants)
    _check_fx(usd_cop)
    first = month.replace(day=1)
    if first > timezone.localdate() + timedelta(days=366):
        raise TeamRuleViolation("El mes no puede ser de más de un año en el futuro.")
    with transaction.atomic():
        rate, created = FxReferenceRate.objects.update_or_create(
            month=first, defaults={"usd_cop": usd_cop, "note": note.strip()[:300], "set_by": actor}
        )
        audit.record(
            "team.fx_reference.set",
            actor_id=actor.id,
            entity_type="fx_reference",
            entity_id=rate.id,
            changes={"month": first.isoformat()[:7], "usd_cop": _money(usd_cop), "replaced": not created},
            ip=ip,
        )
    return rate


def _reference_for(month: date) -> FxReferenceRate | None:
    first = month.replace(day=1)
    return FxReferenceRate.objects.filter(month__lte=first).order_by("-month").first()


def fx_overview(grants: list[policy.Grant]) -> dict[str, Any]:
    _require_costs(grants)
    refs = FxReferenceRate.objects.select_related("set_by").order_by("-month")[:24]
    paid = (
        FeeInvoice.objects.filter(currency=FeeInvoice.Currency.COP, paid_on__isnull=False)
        .select_related("user")
        .order_by("-paid_on")[:50]
    )
    return {
        "reference": [
            {
                "month": r.month.isoformat()[:7],
                "usd_cop": _money(r.usd_cop),
                "note": r.note,
                "set_by": _name(r.set_by),
                "updated_at": r.updated_at.isoformat(),
            }
            for r in refs
        ],
        "payments": [
            {
                "invoice_id": str(i.id),
                "user_id": str(i.user_id),
                "user_name": _name(i.user),
                "period_start": i.period_start.isoformat(),
                "period_end": i.period_end.isoformat(),
                "amount_cop": _money(i.approved_amount),
                "fx_usd_cop": _money(i.payment_fx_usd_cop),
                "amount_usd": _money(i.paid_amount_usd),
                "paid_on": i.paid_on.isoformat() if i.paid_on else None,
            }
            for i in paid
        ],
    }


@dataclass(frozen=True)
class Fx:
    rate: Decimal
    source: str  # "payment" (pago cerrado del mes) o "reference" (tasa de referencia)


def _payment_fx(user_ids: list[UUID], first: date, last: date) -> dict[UUID, Fx]:
    """Tasa de los pagos en pesos cerrados que cubren el mes, ponderada por monto (por persona)."""
    sums: dict[UUID, tuple[Decimal, Decimal]] = {}
    rows = FeeInvoice.objects.filter(
        user_id__in=user_ids,
        currency=FeeInvoice.Currency.COP,
        paid_on__isnull=False,
        payment_fx_usd_cop__isnull=False,
        period_start__lte=last,
        period_end__gte=first,
    ).values_list("user_id", "approved_amount", "paid_amount_usd")
    for user_id, cop, usd in rows:
        if cop is None or not usd:
            continue
        total_cop, total_usd = sums.get(user_id, (ZERO, ZERO))
        sums[user_id] = (total_cop + cop, total_usd + usd)
    return {uid: Fx(cop / usd, "payment") for uid, (cop, usd) in sums.items() if usd > 0}


def _to_usd(amount: Decimal | None, currency: str, fx: Fx | None) -> Decimal | None:
    if amount is None or not currency:
        return None
    if currency == Currency.USD:
        return amount
    return amount / fx.rate if fx else None


# --- Márgenes -------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Rate:
    amount: Decimal
    currency: str
    source: str


def _member_margin(finance: MemberFinance | None, default: Decimal) -> tuple[Decimal, str] | None:
    """Margen que rige para la persona y su origen: el propio («person») o el de su rol («role»; si el rol no tiene
    uno propio, el margen por defecto `default`)."""
    if finance is None:
        return None
    if finance.target_margin_pct is not None:
        return finance.target_margin_pct, "person"
    if finance.team_role is not None:
        return finance.team_role.effective_margin_pct(default), "role"
    return None


def _member_bill(finance: MemberFinance | None, cost: Rate | None, default: Decimal) -> Rate | None:
    """Venta por hora calculada: `cost` / (1 - margen), en la moneda del costo. Sin costo o sin rol, no hay."""
    margin = _member_margin(finance, default)
    if margin is None or cost is None:
        return None
    pct, source = margin
    return Rate(cost.amount / (1 - pct / 100), cost.currency, source)


def _allocation_cost(allocation: Allocation, rates: list[CostRate], on: date) -> Rate | None:
    if allocation.hourly_cost_override is not None:
        return Rate(allocation.hourly_cost_override, allocation.override_currency, "allocation")
    rate = _effective(rates, on)
    return Rate(rate.hourly_cost, rate.currency, "person") if rate else None


def _pct(margin: Decimal | None, revenue: Decimal | None) -> str | None:
    if margin is None or not revenue:
        return None
    return f"{(margin / revenue * 100).quantize(Decimal('0.1'), rounding=ROUND_HALF_UP):.1f}"


def _rate_out(rate: Rate | None) -> dict[str, Any] | None:
    return None if rate is None else {"amount": _money(rate.amount), "currency": rate.currency, "source": rate.source}


def margins(grants: list[policy.Grant], month: date | None = None, user_id: UUID | None = None) -> dict[str, Any]:
    """Margen por persona y por asignación del mes (horas asignadas al mes), en USD."""
    _require_costs(grants)
    default = default_role_margin()  # Se lee una vez (variable editable en vivo).
    first, last = month_bounds(month or timezone.localdate())
    users_qs = User.objects.exclude(status=User.Status.DEACTIVATED).order_by("full_name", "email")
    if user_id is not None:
        users_qs = User.objects.filter(id=user_id)
    users = list(users_qs)
    if user_id is not None and not users:
        raise NotFound()
    ids = [u.id for u in users]
    rates = _rates_by_user(ids)
    finances = {
        f.user_id: f
        for f in MemberFinance.objects.filter(user_id__in=ids)
        .select_related("team_role")
        .prefetch_related("extra_roles")
    }
    profiles = {p.user_id: p for p in EmployeeProfile.objects.filter(user_id__in=ids)}
    reference = _reference_for(first)
    ref_fx = Fx(reference.usd_cop, "reference") if reference else None
    paid_fx = _payment_fx(ids, first, last)
    allocations: dict[UUID, list[Allocation]] = defaultdict(list)
    for a in (
        Allocation.objects.filter(user_id__in=ids, start_date__lte=last)
        .exclude(end_date__lt=first)
        .select_related("project", "project__client")
        .order_by("project__code")
    ):
        allocations[a.user_id].append(a)
    client_ids = {a.project.client_id for rows in allocations.values() for a in rows}
    client_rates_map = {
        (r.client_id, r.team_role_id): r for r in ClientRoleRate.objects.filter(client_id__in=client_ids)
    }

    # Costo vigente de la persona: hoy si es el mes en curso; el último día si es pasado; el primero si es futuro.
    cost_day = min(max(first, timezone.localdate()), last)
    members = []
    totals = {"revenue": ZERO, "cost": ZERO, "hours": ZERO}
    incomplete = 0
    for user in users:
        user_rates = rates.get(user.id, [])
        finance = finances.get(user.id)
        person_cost = _effective(user_rates, cost_day)
        person_cost_rate = Rate(person_cost.hourly_cost, person_cost.currency, "person") if person_cost else None
        person_bill = _member_bill(finance, person_cost_rate, default)
        fx = paid_fx.get(user.id) or ref_fx
        rows = []
        m_revenue = m_cost = m_hours = ZERO
        missing = False
        for a in allocations[user.id]:
            on = max(first, a.start_date)
            cost = _allocation_cost(a, user_rates, on)
            # Tarifario del cliente: el rol con que está en este proyecto (o el principal, en asignaciones antiguas).
            project_role_id = a.team_role_id or (finance.team_role_id if finance else None)
            client_rate = client_rates_map.get((a.project.client_id, project_role_id)) if project_role_id else None
            if a.bill_rate_override is not None:
                bill: Rate | None = Rate(a.bill_rate_override, a.bill_override_currency, "allocation")
            elif client_rate is not None:
                bill = Rate(client_rate.bill_rate, client_rate.bill_currency, "client")
            else:
                bill = _member_bill(finance, cost, default)  # Sobre el costo de esta asignación.
            uses_cop = (cost and cost.currency == Currency.COP) or (bill and bill.currency == Currency.COP)
            row_fx = fx if uses_cop else None
            cost_usd = _to_usd(cost.amount, cost.currency, fx) if cost else None
            bill_usd = _to_usd(bill.amount, bill.currency, fx) if bill else None
            margin_h = bill_usd - cost_usd if bill_usd is not None and cost_usd is not None else None
            hours = a.monthly_hours
            revenue = bill_usd * hours if bill_usd is not None else None
            cost_m = cost_usd * hours if cost_usd is not None else None
            margin_m = revenue - cost_m if revenue is not None and cost_m is not None else None
            if margin_m is None:
                missing = True
            else:
                m_revenue += revenue or ZERO
                m_cost += cost_m or ZERO
                m_hours += hours
            rows.append(
                {
                    "allocation_id": str(a.id),
                    "project": {"id": str(a.project_id), "code": a.project.code, "name": a.project.name},
                    "client_name": a.project.client.name,
                    "monthly_hours": _money(hours),
                    "status": a.status,
                    "cost": _rate_out(cost),
                    "bill": _rate_out(bill),
                    "fx": {"rate": _money(row_fx.rate), "source": row_fx.source} if row_fx else None,
                    "cost_usd": _money(cost_usd),
                    "bill_usd": _money(bill_usd),
                    "margin_hour_usd": _money(margin_h),
                    "margin_pct": _pct(margin_h, bill_usd),
                    "revenue_usd": _money(revenue),
                    "cost_month_usd": _money(cost_m),
                    "margin_month_usd": _money(margin_m),
                    "bill_rate_override": _money(a.bill_rate_override),
                    "bill_override_currency": a.bill_override_currency,
                }
            )
        cost_usd = _to_usd(person_cost.hourly_cost, person_cost.currency, fx) if person_cost else None
        bill_usd = _to_usd(person_bill.amount, person_bill.currency, fx) if person_bill else None
        margin_h = bill_usd - cost_usd if bill_usd is not None and cost_usd is not None else None
        needs_fx = (person_cost and person_cost.currency == Currency.COP) or (
            person_bill and person_bill.currency == Currency.COP
        )
        if missing or person_cost is None or person_bill is None:
            incomplete += 1
        totals["revenue"] += m_revenue
        totals["cost"] += m_cost
        totals["hours"] += m_hours
        profile = profiles.get(user.id)
        role = finance.team_role if finance else None
        target = _member_margin(finance, default)
        members.append(
            {
                "id": str(user.id),
                "name": _name(user),
                "email": user.email,
                "status": user.status,
                "has_photo": bool(profile and profile.photo_key),
                "photo_version": profile.photo_sha256[:12] if profile else "",
                "position": profile.position if profile else "",
                "team_role": {
                    "id": str(role.id),
                    "name": role.name,
                    "target_margin_pct": _money(role.effective_margin_pct(default)),
                }
                if role
                else None,
                # Otros roles que cumple (además del principal); con ellos también se le asigna a proyectos.
                "extra_roles": sorted(
                    ({"id": str(r.id), "name": r.name} for r in finance.extra_roles.all()), key=lambda r: r["name"]
                )
                if finance
                else [],
                "finance_version": finance.version if finance else 0,
                # Margen propio (None = el del rol) y el que rige con su origen.
                "own_margin_pct": _money(finance.target_margin_pct) if finance else None,
                "target_margin_pct": _money(target[0]) if target else None,
                "margin_source": target[1] if target else None,
                "cost": _rate_out(person_cost_rate),
                "bill": _rate_out(person_bill),
                "fx": {"rate": _money(fx.rate), "source": fx.source} if (fx and needs_fx) else None,
                "needs_fx": bool(needs_fx) and fx is None,
                "cost_usd": _money(cost_usd),
                "bill_usd": _money(bill_usd),
                "margin_hour_usd": _money(margin_h),
                "margin_pct": _pct(margin_h, bill_usd),
                "hours": _money(m_hours),
                "revenue_usd": _money(m_revenue),
                "cost_month_usd": _money(m_cost),
                "margin_month_usd": _money(m_revenue - m_cost),
                "incomplete": missing,
                "allocations": rows,
            }
        )
    margin = totals["revenue"] - totals["cost"]
    return {
        "month": first.isoformat()[:7],
        "reference_fx": {"month": reference.month.isoformat()[:7], "usd_cop": _money(reference.usd_cop)}
        if reference
        else None,
        "totals": {
            "hours": _money(totals["hours"]),
            "revenue_usd": _money(totals["revenue"]),
            "cost_usd": _money(totals["cost"]),
            "margin_usd": _money(margin),
            "margin_pct": _pct(margin, totals["revenue"]),
            "incomplete_members": incomplete,
        },
        "roles": [role_out(r, default=default) for r in TeamRole.objects.filter(is_active=True).order_by("name")],
        "default_margin_pct": _money(default),
        "members": members,
    }

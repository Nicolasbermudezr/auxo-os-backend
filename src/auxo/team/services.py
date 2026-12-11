"""Comandos y consultas de Equipo (costo por hora y asignación a proyectos).

Reglas:
- Solo quien tiene `people.team.manage` con alcance global (CEO y CTO) ve o cambia algo de este módulo.
- Los costos (costo por hora, costos y tarifas propios de asignaciones, costo mensual) solo los ve y cambia
  quien tiene `pricing.cost.view` (el CEO), también dentro del proyecto. Al CTO le llegan vacíos.
- Una sola asignación activa por persona y proyecto. No se asigna a proyectos cerrados ni a personas
  desactivadas.
- Asignar da acceso: si la persona no ve ya el proyecto, se le otorga el rol elegido con alcance a ese
  proyecto (vence con la fecha de fin). Terminar la asignación revoca solo el rol que ella otorgó.
- Nadie se da acceso a sí mismo ni revoca su propio rol (igual que en `access.services`).
- Costo de una asignación = horas al mes por (costo propio de la asignación o costo vigente de la persona).
"""

from __future__ import annotations

import calendar
from collections import defaultdict
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID

from django.core.files.uploadedfile import UploadedFile
from django.db import IntegrityError, transaction
from django.db.models import Count, Sum
from django.utils import timezone
from rest_framework import status

from auxo.access import policy
from auxo.access.models import RoleAssignment
from auxo.access.roles import Perm, Role, ScopeType
from auxo.audit import services as audit
from auxo.core import holidays_co
from auxo.core import private_files as files
from auxo.core.concurrency import check_version
from auxo.core.errors import ConflictError, Forbidden, NotFound, ProblemError, ReauthenticationRequired
from auxo.delivery.models import Project, Task
from auxo.events import services as events
from auxo.identity.models import User
from auxo.team.models import (
    ALLOCATION_ROLES,
    MAX_MONTHLY_HOURS,
    Allocation,
    CostRate,
    EmployeeProfile,
    MemberFinance,
    TeamRole,
)
from auxo.timeoff.models import Status as TimeOffStatus
from auxo.timeoff.models import TimeOffEntry, TimeOffMakeup

A = Allocation.Status
DAILY_HOURS = Decimal("8")
CENT = Decimal("0.01")


class TeamRuleViolation(ProblemError):
    def __init__(self, detail: str) -> None:
        super().__init__(
            "team-rule-violation", "Regla de equipo incumplida", status.HTTP_422_UNPROCESSABLE_ENTITY, detail
        )


def can_manage(grants: list[policy.Grant]) -> bool:
    return policy.authorize(grants, Perm.TEAM_MANAGE)


def _require(grants: list[policy.Grant]) -> None:
    if not can_manage(grants):
        raise Forbidden()


def can_see_costs(grants: list[policy.Grant]) -> bool:
    """Costos por hora, costos propios de asignaciones, tarifas de venta y márgenes: solo el CEO
    (`pricing.cost.view`, decisión de Dirección 2026-12-06). El CTO asigna personas y horas sin verlos."""
    return policy.authorize(grants, Perm.COST_VIEW)


def _require_costs(grants: list[policy.Grant]) -> None:
    if not can_see_costs(grants):
        raise Forbidden("Los costos y márgenes solo los ve y gestiona el CEO.")


def _name(user: User) -> str:
    return user.display_name


def _money(value: Decimal) -> str:
    return f"{value.quantize(CENT):.2f}"


def month_capacity(on: date | None = None) -> Decimal:
    """Horas disponibles del mes: 8 h por día hábil (lunes a viernes sin festivos de Colombia)."""
    today = on or timezone.localdate()
    last = calendar.monthrange(today.year, today.month)[1]
    days = sum(1 for d in range(1, last + 1) if holidays_co.is_business_day(date(today.year, today.month, d)))
    return DAILY_HOURS * days


# --- Costo por hora ------------------------------------------------------------------------------


def _rates_by_user(user_ids: list[UUID]) -> dict[UUID, list[CostRate]]:
    rows: dict[UUID, list[CostRate]] = defaultdict(list)
    for rate in CostRate.objects.filter(user_id__in=user_ids).select_related("created_by").order_by("-valid_from"):
        rows[rate.user_id].append(rate)
    return rows


def _effective(rates: list[CostRate], on: date) -> CostRate | None:
    """Tarifa vigente en `on` (las tarifas vienen ordenadas de la más reciente a la más antigua)."""
    return next((r for r in rates if r.valid_from <= on), None)


def hourly_costs(project_id: UUID, items: list[tuple[UUID, date]]) -> dict[tuple[UUID, date], tuple[Decimal, str]]:
    """Costo por hora de cada (persona, fecha) trabajada en el proyecto, con su moneda.

    Rige el costo propio de la asignación al proyecto vigente en esa fecha; si no hay, el costo de la persona
    vigente en esa fecha. Las parejas sin costo registrado no aparecen en el resultado. Uso interno de módulos
    C-level (Facturación): la autorización la hace quien llama.
    """
    user_ids = list({user_id for user_id, _ in items})
    rates = _rates_by_user(user_ids)
    overrides: dict[UUID, list[Allocation]] = defaultdict(list)
    for allocation in Allocation.objects.filter(
        project_id=project_id, user_id__in=user_ids, hourly_cost_override__isnull=False
    ):
        overrides[allocation.user_id].append(allocation)
    out: dict[tuple[UUID, date], tuple[Decimal, str]] = {}
    for user_id, on in set(items):
        override = next(
            (a for a in overrides.get(user_id, []) if a.start_date <= on and (a.end_date is None or on <= a.end_date)),
            None,
        )
        if override is not None and override.hourly_cost_override is not None:
            out[(user_id, on)] = (override.hourly_cost_override, override.override_currency)
            continue
        rate = _effective(rates.get(user_id, []), on)
        if rate is not None:
            out[(user_id, on)] = (rate.hourly_cost, rate.currency)
    return out


def set_rate(
    *,
    actor: User,
    grants: list[policy.Grant],
    user_id: UUID,
    hourly_cost: Decimal,
    currency: str,
    valid_from: date,
    note: str = "",
    ip: str | None = None,
) -> CostRate:
    """Registra el costo por hora de la persona desde `valid_from`. Si ya hay uno con esa fecha, lo reemplaza."""
    _require_costs(grants)
    if hourly_cost <= 0:
        raise TeamRuleViolation("El costo por hora debe ser mayor que cero.")
    if valid_from > timezone.localdate() + timedelta(days=366):
        raise TeamRuleViolation("La vigencia no puede empezar a más de un año.")
    with transaction.atomic():
        target = User.objects.select_for_update().filter(id=user_id).first()
        if target is None:
            raise NotFound()
        if target.status == User.Status.DEACTIVATED:
            raise TeamRuleViolation("La persona está desactivada.")
        previous = CostRate.objects.filter(user=target, valid_from=valid_from).first()
        changes: dict[str, Any] = {
            "hourly_cost": _money(hourly_cost),
            "currency": currency,
            "valid_from": valid_from.isoformat(),
        }
        if previous is not None:
            changes["replaced"] = {"hourly_cost": _money(previous.hourly_cost), "currency": previous.currency}
            previous.hourly_cost = hourly_cost
            previous.currency = currency
            previous.note = note.strip()
            previous.created_by = actor
            previous.save()
            rate = previous
        else:
            rate = CostRate.objects.create(
                user=target,
                hourly_cost=hourly_cost,
                currency=currency,
                valid_from=valid_from,
                note=note.strip(),
                created_by=actor,
            )
        audit.record(
            "team.rate.set", actor_id=actor.id, entity_type="user", entity_id=target.id, changes=changes, ip=ip
        )
        events.publish("team.rate_set", "user", target.id, {"valid_from": valid_from.isoformat()})
    return rate


# --- Asignaciones -------------------------------------------------------------------------------


def _end_of_day(day: date) -> datetime:
    return timezone.make_aware(datetime.combine(day + timedelta(days=1), time.min))


def _sees_project(user_id: UUID, project: Project) -> bool:
    resource = policy.Resource(company_id=project.company_id, project_id=project.id)
    return policy.authorize(policy.active_grants(user_id), Perm.PROJECT_VIEW, resource)


def _check_override(cost: Decimal | None, currency: str) -> None:
    if (cost is None) != (not currency):
        raise TeamRuleViolation("Indica el costo por hora propio y su moneda, o deja ambos vacíos.")
    if cost is not None and cost <= 0:
        raise TeamRuleViolation("El costo por hora propio debe ser mayor que cero.")


def _check_bill_override(rate: Decimal | None, currency: str) -> None:
    if (rate is None) != (not currency):
        raise TeamRuleViolation("Indica la tarifa de venta propia y su moneda, o deja ambos vacíos.")
    if rate is not None and rate <= 0:
        raise TeamRuleViolation("La tarifa de venta propia debe ser mayor que cero.")


def _check_hours(hours: Decimal) -> None:
    if not Decimal("0") < hours <= MAX_MONTHLY_HOURS:
        raise TeamRuleViolation(f"Las horas al mes deben estar entre 0 y {MAX_MONTHLY_HOURS}.")


def _grant_project_role(
    *, actor: User, target: User, project: Project, role: Role, end_date: date | None, ip: str | None
) -> RoleAssignment:
    if target.id == actor.id:
        raise TeamRuleViolation("Nadie puede darse acceso a sí mismo: pide a otra persona de dirección que te asigne.")
    now = timezone.now()
    # Un rol igual ya vencido (no revocado) bloquearía el índice único: se cierra antes de otorgar el nuevo.
    RoleAssignment.objects.filter(
        user=target,
        role=role,
        scope_type=ScopeType.PROJECT,
        scope_id=project.id,
        revoked_at__isnull=True,
        valid_until__lte=now,
    ).update(revoked_at=now, revoked_by=actor, updated_at=now)
    try:
        with transaction.atomic():
            assignment = RoleAssignment.objects.create(
                user=target,
                role=role,
                scope_type=ScopeType.PROJECT,
                scope_id=project.id,
                granted_by=actor,
                valid_until=_end_of_day(end_date) if end_date else None,
            )
    except IntegrityError as exc:
        raise ConflictError("La persona ya tiene ese rol en el proyecto.") from exc
    changes = {"role": role.value, "scope_type": ScopeType.PROJECT.value, "scope_id": str(project.id), "via": "team"}
    audit.record(
        "access.role.granted", actor_id=actor.id, entity_type="user", entity_id=target.id, changes=changes, ip=ip
    )
    events.publish("access.role_granted", "user", target.id, {**changes, "granted_by": str(actor.id)})
    return assignment


def _revoke_linked_role(*, actor: User, allocation: Allocation, ip: str | None) -> None:
    if allocation.role_assignment_id is None:
        return
    assignment = (
        RoleAssignment.objects.select_for_update()
        .filter(id=str(allocation.role_assignment_id), revoked_at__isnull=True)
        .first()
    )
    if assignment is None:
        return  # Ya revocado a mano desde Usuarios y roles.
    if assignment.user_id == actor.id:
        raise TeamRuleViolation("Nadie puede revocar su propio rol: pide a otra persona de dirección que lo haga.")
    assignment.revoked_at = timezone.now()
    assignment.revoked_by = actor
    assignment.save(update_fields=["revoked_at", "revoked_by", "updated_at"])
    changes = {
        "role": assignment.role,
        "scope_type": assignment.scope_type,
        "scope_id": str(assignment.scope_id or ""),
        "via": "team",
    }
    audit.record(
        "access.role.revoked",
        actor_id=actor.id,
        entity_type="user",
        entity_id=assignment.user_id,
        changes=changes,
        ip=ip,
    )
    events.publish("access.role_revoked", "user", assignment.user_id, {**changes, "revoked_by": str(actor.id)})


def role_options(grants: list[policy.Grant]) -> list[dict[str, str]]:
    """Roles globales activos para asignar a un proyecto (sin márgenes: los ve también el CTO)."""
    _require(grants)
    return [
        {"id": str(r.id), "name": r.name, "project_access": r.project_access}
        for r in TeamRole.objects.filter(is_active=True).order_by("name")
    ]


def person_roles(user_ids: list[UUID]) -> dict[UUID, list[TeamRole]]:
    """Roles globales de cada persona: el principal primero y luego los demás por nombre."""
    out: dict[UUID, list[TeamRole]] = defaultdict(list)
    finances = (
        MemberFinance.objects.filter(user_id__in=user_ids).select_related("team_role").prefetch_related("extra_roles")
    )
    for f in finances:
        extras = sorted((r for r in f.extra_roles.all() if r.id != f.team_role_id), key=lambda r: r.name)
        out[f.user_id] = ([f.team_role] if f.team_role else []) + extras
    return out


def _roles_out(roles: list[TeamRole]) -> list[dict[str, Any]]:
    return [
        {"id": str(r.id), "name": r.name, "project_access": r.project_access, "principal": i == 0}
        for i, r in enumerate(roles)
    ]


def _allocation_team_role(user_id: UUID, team_role_id: UUID | None) -> TeamRole:
    """Sin rol: el principal de la persona. Con rol: debe ser uno de los suyos (si tiene roles definidos)."""
    own = person_roles([user_id]).get(user_id, [])
    if team_role_id is None:
        if not own:
            raise TeamRuleViolation("Elige el rol de la persona en el proyecto.")
        if not own[0].is_active:
            raise TeamRuleViolation("El rol de la persona está inactivo; elige otro.")
        return own[0]
    if own and team_role_id not in {r.id for r in own}:
        raise TeamRuleViolation("Elige uno de los roles de la persona (se definen en Equipo y márgenes).")
    team_role = TeamRole.objects.filter(id=team_role_id, is_active=True).first()
    if team_role is None:
        raise TeamRuleViolation("Elige un rol activo.")
    return team_role


def create_allocation(
    *,
    actor: User,
    grants: list[policy.Grant],
    user_id: UUID,
    project_id: UUID,
    monthly_hours: Decimal,
    start_date: date,
    team_role_id: UUID | None = None,
    end_date: date | None = None,
    hourly_cost_override: Decimal | None = None,
    override_currency: str = "",
    bill_rate_override: Decimal | None = None,
    bill_override_currency: str = "",
    notes: str = "",
    ip: str | None = None,
) -> Allocation:
    """El rol es el global (Equipo y márgenes); sin indicarlo se usa el de la persona. El permiso que recibe en el
    proyecto es el `project_access` de ese rol."""
    _require(grants)
    if not can_see_costs(grants) and (hourly_cost_override is not None or bill_rate_override is not None):
        raise Forbidden("El costo y la tarifa propios de la asignación solo los define el CEO.")
    team_role = _allocation_team_role(user_id, team_role_id)
    role = Role(team_role.project_access)
    if role not in ALLOCATION_ROLES:
        raise TeamRuleViolation("Ese rol no se puede dar con alcance a un proyecto.")
    _check_hours(monthly_hours)
    _check_override(hourly_cost_override, override_currency)
    _check_bill_override(bill_rate_override, bill_override_currency)
    today = timezone.localdate()
    if end_date is not None and end_date < start_date:
        raise TeamRuleViolation("La fecha de fin debe ser igual o posterior a la de inicio.")
    if end_date is not None and end_date < today:
        raise TeamRuleViolation("La fecha de fin no puede estar en el pasado.")

    with transaction.atomic():
        target = User.objects.select_for_update().filter(id=user_id).first()
        if target is None:
            raise NotFound()
        if target.status == User.Status.DEACTIVATED:
            raise TeamRuleViolation("La persona está desactivada.")
        project = Project.objects.select_related("client").filter(id=project_id).first()
        if project is None:
            raise NotFound()
        if project.status == Project.Status.CLOSED:
            raise TeamRuleViolation("El proyecto está cerrado.")
        if Allocation.objects.filter(user=target, project=project, status=A.ACTIVE).exists():
            raise ConflictError("La persona ya está asignada a este proyecto; edita esa asignación.")

        linked = None
        if not _sees_project(target.id, project):
            linked = _grant_project_role(
                actor=actor, target=target, project=project, role=role, end_date=end_date, ip=ip
            )
        try:
            with transaction.atomic():
                allocation = Allocation.objects.create(
                    user=target,
                    project=project,
                    role=role,
                    team_role=team_role,
                    monthly_hours=monthly_hours,
                    start_date=start_date,
                    end_date=end_date,
                    hourly_cost_override=hourly_cost_override,
                    override_currency=override_currency,
                    bill_rate_override=bill_rate_override,
                    bill_override_currency=bill_override_currency,
                    notes=notes.strip(),
                    role_assignment=linked,
                    created_by=actor,
                )
        except IntegrityError as exc:
            raise ConflictError("La persona ya está asignada a este proyecto; edita esa asignación.") from exc
        audit.record(
            "team.allocation.created",
            actor_id=actor.id,
            entity_type="allocation",
            entity_id=allocation.id,
            company_id=project.company_id,
            changes={
                "user_id": str(target.id),
                "project_id": str(project.id),
                "role": role.value,
                "team_role": team_role.name,
                "monthly_hours": _money(monthly_hours),
                "start_date": start_date.isoformat(),
                "end_date": end_date.isoformat() if end_date else None,
                "hourly_cost_override": _money(hourly_cost_override) if hourly_cost_override is not None else None,
                "override_currency": override_currency,
                "bill_rate_override": _money(bill_rate_override) if bill_rate_override is not None else None,
                "bill_override_currency": bill_override_currency,
                "access_granted": linked is not None,
            },
            ip=ip,
        )
        events.publish(
            "team.allocation_created",
            "allocation",
            allocation.id,
            {"user_id": str(target.id), "project_id": str(project.id)},
        )
    return allocation


def update_allocation(
    *,
    actor: User,
    grants: list[policy.Grant],
    allocation_id: UUID,
    expected_version: int,
    monthly_hours: Decimal,
    end_date: date | None,
    hourly_cost_override: Decimal | None,
    override_currency: str,
    notes: str = "",
    bill_rate_override: Decimal | None = None,
    bill_override_currency: str = "",
    recent_auth: bool = False,
    ip: str | None = None,
) -> Allocation:
    _require(grants)
    costs = can_see_costs(grants)
    if not costs and (hourly_cost_override is not None or bill_rate_override is not None):
        raise Forbidden("El costo y la tarifa propios de la asignación solo los define el CEO.")
    _check_hours(monthly_hours)
    _check_override(hourly_cost_override, override_currency)
    _check_bill_override(bill_rate_override, bill_override_currency)
    with transaction.atomic():
        allocation = Allocation.objects.select_for_update().filter(id=allocation_id).first()
        if allocation is None:
            raise NotFound()
        check_version(allocation.version, expected_version)
        if allocation.user_id == actor.id:
            raise Forbidden("Nadie puede modificar su propia asignación.")
        # Cambiar el fin cambia la vigencia del rol que otorgó la asignación: exige sesión reciente.
        changes_role_validity = end_date != allocation.end_date and allocation.role_assignment_id is not None
        if changes_role_validity and not recent_auth:
            raise ReauthenticationRequired()
        if not costs:
            # Quien no ve costos edita horas, fin y notas: los costos y tarifas propios se conservan.
            hourly_cost_override, override_currency = allocation.hourly_cost_override, allocation.override_currency
            bill_rate_override, bill_override_currency = (
                allocation.bill_rate_override,
                allocation.bill_override_currency,
            )
        if allocation.status != A.ACTIVE:
            raise TeamRuleViolation("La asignación ya terminó.")
        if end_date is not None and end_date < allocation.start_date:
            raise TeamRuleViolation("La fecha de fin debe ser igual o posterior a la de inicio.")
        if end_date is not None and end_date < timezone.localdate():
            raise TeamRuleViolation("Para terminar la asignación hoy o antes usa «Terminar asignación».")
        before = {
            "monthly_hours": _money(allocation.monthly_hours),
            "end_date": allocation.end_date.isoformat() if allocation.end_date else None,
            "hourly_cost_override": _money(allocation.hourly_cost_override)
            if allocation.hourly_cost_override is not None
            else None,
            "override_currency": allocation.override_currency,
            "bill_rate_override": _money(allocation.bill_rate_override)
            if allocation.bill_rate_override is not None
            else None,
            "bill_override_currency": allocation.bill_override_currency,
        }
        if changes_role_validity:
            old_valid_until = (
                RoleAssignment.objects.filter(id=str(allocation.role_assignment_id))
                .values_list("valid_until", flat=True)
                .first()
            )
            before["role_valid_until"] = old_valid_until.isoformat() if old_valid_until else None
            # El acceso otorgado por la asignación vence con ella.
            RoleAssignment.objects.filter(id=str(allocation.role_assignment_id), revoked_at__isnull=True).update(
                valid_until=_end_of_day(end_date) if end_date else None, updated_at=timezone.now()
            )
        allocation.monthly_hours = monthly_hours
        allocation.end_date = end_date
        allocation.hourly_cost_override = hourly_cost_override
        allocation.override_currency = override_currency
        allocation.bill_rate_override = bill_rate_override
        allocation.bill_override_currency = bill_override_currency
        allocation.notes = notes.strip()
        allocation.version += 1
        allocation.save()
        after = {
            "monthly_hours": _money(monthly_hours),
            "end_date": end_date.isoformat() if end_date else None,
            "hourly_cost_override": _money(hourly_cost_override) if hourly_cost_override is not None else None,
            "override_currency": override_currency,
            "bill_rate_override": _money(bill_rate_override) if bill_rate_override is not None else None,
            "bill_override_currency": bill_override_currency,
        }
        if changes_role_validity:
            after["role_valid_until"] = _end_of_day(end_date).isoformat() if end_date else None
        audit.record(
            "team.allocation.updated",
            actor_id=actor.id,
            entity_type="allocation",
            entity_id=allocation.id,
            changes={"before": before, "after": after},
            ip=ip,
        )
    return allocation


def end_allocation(
    *,
    actor: User,
    grants: list[policy.Grant],
    allocation_id: UUID,
    expected_version: int,
    end_date: date | None = None,
    ip: str | None = None,
) -> Allocation:
    """Termina la asignación (por defecto hoy) y revoca el rol que ella otorgó."""
    _require(grants)
    today = timezone.localdate()
    end = end_date or today
    with transaction.atomic():
        allocation = Allocation.objects.select_for_update().filter(id=allocation_id).first()
        if allocation is None:
            raise NotFound()
        check_version(allocation.version, expected_version)
        if allocation.status != A.ACTIVE:
            raise TeamRuleViolation("La asignación ya terminó.")
        if end > today:
            raise TeamRuleViolation("Para terminarla en el futuro, edita su fecha de fin.")
        if end < allocation.start_date:
            raise TeamRuleViolation("La fecha de fin no puede ser anterior a la de inicio.")
        _revoke_linked_role(actor=actor, allocation=allocation, ip=ip)
        allocation.status = A.ENDED
        allocation.end_date = end
        allocation.ended_at = timezone.now()
        allocation.ended_by = actor
        allocation.version += 1
        allocation.save()
        audit.record(
            "team.allocation.ended",
            actor_id=actor.id,
            entity_type="allocation",
            entity_id=allocation.id,
            changes={"end_date": end.isoformat()},
            ip=ip,
        )
        events.publish("team.allocation_ended", "allocation", allocation.id, {"user_id": str(allocation.user_id)})
    return allocation


# --- Ficha del empleado (Administración) ---------------------------------------------------------

PHOTO_MAX_BYTES = 2 * 1024 * 1024
PROFILE_FIELDS = ("position", "area", "phone", "city", "start_date", "end_date", "contract_type")


def _profile_out(profile: EmployeeProfile | None) -> dict[str, Any]:
    if profile is None:
        return {
            "position": "",
            "area": "",
            "phone": "",
            "city": "",
            "start_date": None,
            "end_date": None,
            "contract_type": "",
            "has_photo": False,
            "photo_version": "",
            "version": 0,
        }
    return {
        "position": profile.position,
        "area": profile.area,
        "phone": profile.phone,
        "city": profile.city,
        "start_date": profile.start_date.isoformat() if profile.start_date else None,
        "end_date": profile.end_date.isoformat() if profile.end_date else None,
        "contract_type": profile.contract_type,
        "has_photo": bool(profile.photo_key),
        # Cambia con cada foto nueva: el navegador la vuelve a pedir en lugar de usar la anterior en caché.
        "photo_version": profile.photo_sha256[:12],
        "version": profile.version,
    }


def _locked_profile(user_id: UUID) -> tuple[User, EmployeeProfile | None]:
    target = User.objects.select_for_update().filter(id=user_id).first()
    if target is None:
        raise NotFound()
    return target, EmployeeProfile.objects.select_for_update().filter(user=target).first()


def update_profile(
    *,
    actor: User,
    grants: list[policy.Grant],
    user_id: UUID,
    expected_version: int,
    data: dict[str, Any],
    ip: str | None = None,
) -> EmployeeProfile:
    """Crea o reemplaza los datos básicos. `expected_version` 0 = la ficha aún no existe."""
    _require(grants)
    if data.get("start_date") and data["start_date"] > timezone.localdate() + timedelta(days=366):
        raise TeamRuleViolation("La fecha de ingreso no puede ser de más de un año en el futuro.")
    data = {**data, "end_date": data.get("end_date")}
    if data["end_date"] and data.get("start_date") and data["end_date"] < data["start_date"]:
        raise TeamRuleViolation("La fecha de retiro debe ser igual o posterior a la de ingreso.")
    with transaction.atomic():
        target, profile = _locked_profile(user_id)
        check_version(profile.version if profile else 0, expected_version)
        if profile is None:
            profile = EmployeeProfile(user=target, version=0)
        clean = {f: data[f].strip() if isinstance(data[f], str) else data[f] for f in PROFILE_FIELDS}
        changed = [f for f in PROFILE_FIELDS if getattr(profile, f) != clean[f]]
        for f in PROFILE_FIELDS:
            setattr(profile, f, clean[f])
        profile.updated_by = actor
        profile.version += 1
        profile.save()
        # Datos personales: en la auditoría quedan los campos cambiados, no sus valores.
        audit.record(
            "team.profile.updated",
            actor_id=actor.id,
            entity_type="user",
            entity_id=target.id,
            changes={"fields": changed},
            ip=ip,
        )
    return profile


def set_photo(
    *, actor: User, grants: list[policy.Grant], user_id: UUID, upload: UploadedFile, ip: str | None = None
) -> EmployeeProfile:
    """Reemplaza la foto (PNG o JPG, máx. 2 MB; tipo verificado por la firma del archivo)."""
    _require_self_or_manager(actor, grants, user_id)
    stored: files.StoredEvidence | None = None
    old_key = ""
    try:
        with transaction.atomic():
            target, profile = _locked_profile(user_id)
            if target.status == User.Status.DEACTIVATED:
                raise TeamRuleViolation("La persona está desactivada.")
            try:
                stored = files.save(
                    upload, target.id, prefix="photos", allowed=files.IMAGE_TYPES, max_bytes=PHOTO_MAX_BYTES
                )
            except files.InvalidEvidence as exc:
                raise TeamRuleViolation(str(exc)) from exc
            if profile is None:
                profile = EmployeeProfile(user=target, version=0)
            old_key = profile.photo_key
            profile.photo_key = stored.key
            profile.photo_content_type = stored.content_type
            profile.photo_sha256 = stored.sha256
            profile.updated_by = actor
            profile.version += 1
            profile.save()
            audit.record(
                "team.photo.set",
                actor_id=actor.id,
                entity_type="user",
                entity_id=target.id,
                changes={"sha256": stored.sha256},
                ip=ip,
            )
    except Exception:
        if stored is not None:
            files.delete(stored.key)  # Sin transacción confirmada no debe quedar un archivo huérfano.
        raise
    if old_key:
        files.delete(old_key)
    return profile


def _require_self_or_manager(actor: User, grants: list[policy.Grant], user_id: UUID) -> None:
    """La foto la cambia la propia persona (cualquier usuario activo) o Dirección (C-level)."""
    if actor.id != user_id and not can_manage(grants):
        raise Forbidden()


def remove_photo(*, actor: User, grants: list[policy.Grant], user_id: UUID, ip: str | None = None) -> None:
    _require_self_or_manager(actor, grants, user_id)
    with transaction.atomic():
        target, profile = _locked_profile(user_id)
        if profile is None or not profile.photo_key:
            raise NotFound()
        old_key = profile.photo_key
        profile.photo_key = profile.photo_content_type = profile.photo_sha256 = ""
        profile.updated_by = actor
        profile.version += 1
        profile.save()
        audit.record("team.photo.removed", actor_id=actor.id, entity_type="user", entity_id=target.id, ip=ip)
    files.delete(old_key)


def photo(user_id: UUID) -> EmployeeProfile:
    """Foto de una persona para cualquier usuario activo (avatar). Sin foto: 404."""
    profile = EmployeeProfile.objects.filter(user_id=user_id).exclude(photo_key="").first()
    if profile is None:
        raise NotFound()
    return profile


def _timeoff_by_user(user_ids: list[UUID]) -> dict[UUID, dict[str, str]]:
    """Horas off, repuestas y por reponer (vigentes) de cada persona. Solo totales: sin motivos ni documentos."""

    def totals(model: type[TimeOffEntry] | type[TimeOffMakeup]) -> dict[UUID, Decimal]:
        rows = (
            model.objects.filter(user_id__in=user_ids, status=TimeOffStatus.ACTIVE)
            .values("user_id")
            .annotate(total=Sum("hours"))
            .values_list("user_id", "total")
        )
        return {uid: total or Decimal("0") for uid, total in rows}

    off, made_up = totals(TimeOffEntry), totals(TimeOffMakeup)
    out = {}
    for uid in user_ids:
        o, m = off.get(uid, Decimal("0")), made_up.get(uid, Decimal("0"))
        out[uid] = {
            "hours_off": _money(o),
            "hours_made_up": _money(m),
            "pending_hours": _money(max(o - m, Decimal("0"))),
        }
    return out


# --- Consultas ----------------------------------------------------------------------------------


def _is_current(allocation: Allocation, today: date) -> bool:
    return allocation.status == A.ACTIVE and (allocation.end_date is None or allocation.end_date >= today)


_COST_KEYS = {
    "hourly_cost_override": None,
    "override_currency": "",
    "bill_rate_override": None,
    "bill_override_currency": "",
    "hourly_cost": None,
    "currency": "",
    "cost_source": "hidden",
    "monthly_cost": None,
}


def _allocation_out(
    allocation: Allocation, rates: list[CostRate], today: date, *, costs: bool = True
) -> dict[str, Any]:
    out = _allocation_full(allocation, rates, today)
    return out if costs else {**out, **_COST_KEYS}


def _allocation_full(allocation: Allocation, rates: list[CostRate], today: date) -> dict[str, Any]:
    if allocation.hourly_cost_override is not None:
        cost: Decimal | None = allocation.hourly_cost_override
        currency = allocation.override_currency
        source = "allocation"
    else:
        # Activas: tarifa vigente hoy (o al empezar, si aún no empieza). Terminadas: la de su inicio.
        on = max(today, allocation.start_date) if allocation.status == A.ACTIVE else allocation.start_date
        rate = _effective(rates, on)
        cost, currency, source = (rate.hourly_cost, rate.currency, "person") if rate else (None, "", "none")
    project = allocation.project
    return {
        "id": str(allocation.id),
        "user": str(allocation.user_id),
        "user_name": _name(allocation.user),
        "project": str(project.id),
        "project_code": project.code,
        "project_name": project.name,
        "client_name": project.client.name,
        "role": allocation.role,
        "team_role": {"id": str(allocation.team_role.id), "name": allocation.team_role.name}
        if allocation.team_role
        else None,
        "monthly_hours": _money(allocation.monthly_hours),
        "start_date": allocation.start_date.isoformat(),
        "end_date": allocation.end_date.isoformat() if allocation.end_date else None,
        "hourly_cost_override": _money(allocation.hourly_cost_override)
        if allocation.hourly_cost_override is not None
        else None,
        "override_currency": allocation.override_currency,
        "bill_rate_override": _money(allocation.bill_rate_override)
        if allocation.bill_rate_override is not None
        else None,
        "bill_override_currency": allocation.bill_override_currency,
        "hourly_cost": _money(cost) if cost is not None else None,
        "currency": currency,
        "cost_source": source,
        "monthly_cost": _money(cost * allocation.monthly_hours) if cost is not None else None,
        "notes": allocation.notes,
        "status": allocation.status,
        "current": _is_current(allocation, today),
        "grants_access": allocation.role_assignment_id is not None,
        "version": allocation.version,
    }


def _rate_out(rate: CostRate | None) -> dict[str, Any] | None:
    if rate is None:
        return None
    return {
        "id": str(rate.id),
        "hourly_cost": _money(rate.hourly_cost),
        "currency": rate.currency,
        "valid_from": rate.valid_from.isoformat(),
        "note": rate.note,
        "created_by_name": _name(rate.created_by),
        "created_at": rate.created_at.isoformat(),
    }


def _totals(allocations: list[dict[str, Any]]) -> tuple[str, list[dict[str, str]]]:
    hours = Decimal("0")
    costs: dict[str, Decimal] = defaultdict(Decimal)
    for a in allocations:
        if not a["current"]:
            continue
        hours += Decimal(a["monthly_hours"])
        if a["monthly_cost"] is not None:
            costs[a["currency"]] += Decimal(a["monthly_cost"])
    return _money(hours), [{"currency": c, "amount": _money(v)} for c, v in sorted(costs.items())]


def _allocations(**filters: Any) -> list[Allocation]:
    return list(
        Allocation.objects.filter(**filters)
        .select_related("user", "project", "project__client", "team_role")
        .order_by("-status", "-start_date")  # ACTIVE antes que ENDED.
    )


def overview(grants: list[policy.Grant]) -> dict[str, Any]:
    """Todas las personas (no desactivadas) con su costo vigente, horas asignadas y costo mensual."""
    _require(grants)
    costs = can_see_costs(grants)
    today = timezone.localdate()
    users = list(User.objects.exclude(status=User.Status.DEACTIVATED).order_by("full_name", "email"))
    ids = [u.id for u in users]
    rates = _rates_by_user(ids) if costs else defaultdict(list)
    profiles = {p.user_id: p for p in EmployeeProfile.objects.filter(user_id__in=ids)}
    timeoff = _timeoff_by_user(ids)
    by_user: dict[UUID, list[dict[str, Any]]] = defaultdict(list)
    for allocation in _allocations(user_id__in=ids, status=A.ACTIVE):
        by_user[allocation.user_id].append(_allocation_out(allocation, rates[allocation.user_id], today, costs=costs))
    roles = person_roles(ids)
    open_tasks = _open_tasks(ids)
    members = []
    idle = []
    for user in users:
        current = [a for a in by_user[user.id] if a["current"]]
        hours, cost = _totals(current)
        profile = profiles.get(user.id)
        retired = bool(profile and profile.end_date and profile.end_date < today)
        tasks = open_tasks.get(user.id, 0)
        members.append(
            {
                "id": str(user.id),
                "full_name": user.full_name,
                "email": user.email,
                "status": user.status,
                "profile": _profile_out(profile),
                "team_roles": _roles_out(roles.get(user.id, [])),
                "rate": _rate_out(_effective(rates[user.id], today)),
                "allocated_hours": hours,
                "monthly_cost": cost,
                "projects": [{"id": a["project"], "code": a["project_code"]} for a in current],
                "open_tasks": tasks,
                "retired": retired,
                **timeoff[user.id],
            }
        )
        if user.status == User.Status.ACTIVE and not retired and tasks == 0:
            idle.append({"id": str(user.id), "name": _name(user), "projects": len(current)})
    return {
        "members": members,
        # Alerta para C-level: personas activas sin tareas abiertas asignadas (asignarlas a un proyecto o retirarlas).
        "idle_members": idle,
        "month_capacity_hours": _money(month_capacity(today)),
        "can_see_costs": costs,
    }


def _open_tasks(user_ids: list[UUID]) -> dict[UUID, int]:
    """Tareas sin terminar asignadas a cada persona, en cualquier proyecto."""
    rows = (
        Task.objects.filter(assignee_id__in=user_ids)
        .exclude(status=Task.Status.DONE)
        .values("assignee_id")
        .annotate(n=Count("id"))
    )
    return {r["assignee_id"]: r["n"] for r in rows}


def member_detail(grants: list[policy.Grant], user_id: UUID) -> dict[str, Any]:
    _require(grants)
    costs = can_see_costs(grants)
    user = User.objects.filter(id=user_id).first()
    if user is None:
        raise NotFound()
    today = timezone.localdate()
    rates = (
        list(CostRate.objects.filter(user=user).select_related("created_by").order_by("-valid_from")) if costs else []
    )
    allocations = [_allocation_out(a, rates, today, costs=costs) for a in _allocations(user=user)]
    hours, cost = _totals(allocations)
    roles = person_roles([user.id]).get(user.id, [])
    return {
        # Rol principal (por defecto al asignarla) y todos sus roles (para elegir con cuál entra a un proyecto).
        "team_role": {"id": str(roles[0].id), "name": roles[0].name} if roles else None,
        "team_roles": _roles_out(roles),
        "open_tasks": _open_tasks([user.id]).get(user.id, 0),
        "profile": _profile_out(EmployeeProfile.objects.filter(user=user).first()),
        **_timeoff_by_user([user.id])[user.id],
        "rate": _rate_out(_effective(rates, today)),
        "rates": [_rate_out(r) for r in rates],
        "allocations": allocations,
        "allocated_hours": hours,
        "monthly_cost": cost,
        "month_capacity_hours": _money(month_capacity(today)),
        "can_see_costs": costs,
    }


def project_team(grants: list[policy.Grant], project_id: UUID) -> dict[str, Any]:
    """Equipo asignado a un proyecto (activas e históricas); el costo mensual solo para el CEO."""
    _require(grants)
    costs = can_see_costs(grants)
    if not Project.objects.filter(id=project_id).exists():
        raise NotFound()
    today = timezone.localdate()
    rows = _allocations(project_id=project_id)
    rates = _rates_by_user(list({a.user_id for a in rows})) if costs else defaultdict(list)
    allocations = [_allocation_out(a, rates[a.user_id], today, costs=costs) for a in rows]
    hours, cost = _totals(allocations)
    return {"allocations": allocations, "allocated_hours": hours, "monthly_cost": cost, "can_see_costs": costs}

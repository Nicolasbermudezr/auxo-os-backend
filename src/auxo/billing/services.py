"""Comandos y consultas de Facturación (Administración, solo C-level).

Reglas:
- Ver y operar = `billing.manage` (CEO y CTO). Conectar o desconectar QuickBooks = `billing.quickbooks.connect`
  (solo CEO).
- Se factura lo estimado: horas estimadas de la tarea por la tarifa por hora del proyecto vigente. Las horas
  reales solo alimentan la auditoría interna (margen o pérdida de AUXO).
- Solo funcionalidades y mejoras con horas estimadas entran a un desglose; cada tarea, una sola vez.
- Un desglose se edita solo en borrador. Al crear la factura en QuickBooks queda cerrado; anular un desglose
  libera sus tareas.
- QuickBooks solo para sociedades de EE. UU. en USD (AUXO LLC) y proyectos en esa moneda.
"""

from __future__ import annotations

import hashlib
import secrets
from collections import defaultdict
from datetime import date, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any
from uuid import UUID

from django.db import IntegrityError, transaction
from django.db.models import Max, Sum
from django.utils import timezone
from rest_framework import status

from auxo.access import policy
from auxo.access.roles import Perm
from auxo.audit import services as audit
from auxo.billing import crypto, quickbooks
from auxo.billing.models import (
    Breakdown,
    BreakdownLine,
    CustomerLink,
    ProjectRate,
    QuickBooksAuthAttempt,
    QuickBooksConnection,
)
from auxo.core.concurrency import check_version
from auxo.core.errors import ConflictError, Forbidden, NotFound, ProblemError
from auxo.delivery.models import Project, Task, TaskTimeLog
from auxo.events import services as events
from auxo.identity.models import User
from auxo.organization.models import Company
from auxo.team import services as team

CENT = Decimal("0.01")
ZERO = Decimal("0")
BILLABLE_KINDS = (Task.Kind.FEATURE, Task.Kind.IMPROVEMENT)
B = Breakdown.Status
MAX_LINES = 200


class BillingRuleViolation(ProblemError):
    def __init__(self, detail: str) -> None:
        super().__init__(
            "billing-rule-violation", "Regla de facturación incumplida", status.HTTP_422_UNPROCESSABLE_ENTITY, detail
        )


def _money(value: Decimal) -> Decimal:
    return value.quantize(CENT, rounding=ROUND_HALF_UP)


def _str(value: Decimal | None) -> str | None:
    return None if value is None else f"{_money(value):.2f}"


def _resource(project: Project) -> policy.Resource:
    return policy.Resource(company_id=project.company_id, project_id=project.id)


def _project(actor: User, project_id: UUID, *, lock: bool = False) -> Project:
    qs = Project.objects.select_related("client", "company")
    project = (qs.select_for_update(of=("self",)) if lock else qs).filter(id=project_id).first()
    grants = policy.active_grants(actor.id)
    if project is None or not policy.authorize(grants, Perm.BILLING_MANAGE, _resource(project)):
        # Para quien no es C-level la facturación no existe (sin distinguir «no existe» de «no puede»).
        raise NotFound()
    return project


def can_manage(actor: User) -> bool:
    return policy.has_any_scope(policy.active_grants(actor.id), Perm.BILLING_MANAGE)


# --- Tarifa del proyecto ---------------------------------------------------------------------------


def current_rate(project: Project, on: date | None = None) -> ProjectRate | None:
    day = on or timezone.localdate()
    return ProjectRate.objects.filter(project=project, valid_from__lte=day).order_by("-valid_from").first()


def project_rates(*, actor: User, project_id: UUID) -> list[ProjectRate]:
    project = _project(actor, project_id)
    return list(ProjectRate.objects.filter(project=project).select_related("created_by").order_by("-valid_from"))


def set_project_rate(
    *, actor: User, project_id: UUID, hourly_rate: Decimal, valid_from: date, note: str = "", ip: str | None = None
) -> ProjectRate:
    if hourly_rate <= 0:
        raise BillingRuleViolation("hourly_rate: la tarifa debe ser mayor que cero.")
    if valid_from > timezone.localdate() + timedelta(days=366):
        raise BillingRuleViolation("valid_from: la vigencia no puede empezar a más de un año.")
    with transaction.atomic():
        project = _project(actor, project_id, lock=True)
        rate, created = ProjectRate.objects.update_or_create(
            project=project,
            valid_from=valid_from,
            defaults={
                "hourly_rate": _money(hourly_rate),
                "currency": project.currency,
                "note": note.strip(),
                "created_by": actor,
            },
        )
        audit.record(
            "billing.rate.set",
            actor_id=actor.id,
            entity_type="project",
            entity_id=project.id,
            company_id=project.company_id,
            changes={
                "hourly_rate": _str(rate.hourly_rate),
                "currency": rate.currency,
                "valid_from": valid_from.isoformat(),
                "replaced": not created,
            },
            ip=ip,
        )
    return rate


# --- Auditoría: estimado vs. real por tipo de tarea ------------------------------------------------


def project_audit(*, actor: User, project_id: UUID) -> dict[str, Any]:
    """Por tipo (funcionalidad, mejora, bug): horas estimadas y reales, valor facturable (estimado por tarifa),
    costo interno (horas reales por costo de cada persona), margen, horas de más, y lo ya facturado."""
    project = _project(actor, project_id)
    rate = current_rate(project)
    tasks = list(Task.objects.filter(project=project).only("id", "number", "title", "kind", "estimated_hours"))
    logs = list(
        TaskTimeLog.objects.filter(task__project=project).values_list("task_id", "user_id", "work_date", "hours")
    )
    costs = team.hourly_costs(project.id, [(user_id, day) for _, user_id, day, _ in logs])

    logged: dict[UUID, Decimal] = defaultdict(lambda: ZERO)
    cost: dict[UUID, Decimal] = defaultdict(lambda: ZERO)
    uncosted: dict[UUID, Decimal] = defaultdict(lambda: ZERO)
    for task_id, user_id, day, hours in logs:
        logged[task_id] += hours
        found = costs.get((user_id, day))
        if found is not None and found[1] == project.currency:
            cost[task_id] += hours * found[0]
        else:
            uncosted[task_id] += hours

    lines = BreakdownLine.objects.filter(active=True, breakdown__project=project).values_list(
        "task_id", "amount", "breakdown__status"
    )
    billed: dict[UUID, Decimal] = {}
    in_draft: dict[UUID, Decimal] = {}
    for task_id, amount, breakdown_status in lines:
        (billed if breakdown_status == B.INVOICED else in_draft)[task_id] = amount

    def empty() -> dict[str, Any]:
        return {
            "tasks": 0,
            "unestimated_tasks": 0,
            "estimated_hours": ZERO,
            "logged_hours": ZERO,
            "over_hours": ZERO,
            "billable_value": ZERO,
            "internal_cost": ZERO,
            "uncosted_hours": ZERO,
            "billed": ZERO,
            "in_draft": ZERO,
            "pending_to_bill": ZERO,
        }

    rows: dict[str, dict[str, Any]] = {kind: empty() for kind in Task.Kind.values}
    overruns: list[dict[str, Any]] = []
    for task in tasks:
        row = rows[task.kind]
        estimated = task.estimated_hours
        real = logged[task.id]
        row["tasks"] += 1
        row["logged_hours"] += real
        row["internal_cost"] += cost[task.id]
        row["uncosted_hours"] += uncosted[task.id]
        if estimated is None:
            row["unestimated_tasks"] += 1
        else:
            row["estimated_hours"] += estimated
            if real > estimated:
                row["over_hours"] += real - estimated
                overruns.append(
                    {
                        "id": str(task.id),
                        "number": task.number,
                        "title": task.title,
                        "kind": task.kind,
                        "estimated_hours": _str(estimated),
                        "logged_hours": _str(real),
                        "over_hours": _str(real - estimated),
                    }
                )
        billable = task.kind in BILLABLE_KINDS
        if billable and estimated is not None and rate is not None:
            row["billable_value"] += _money(estimated * rate.hourly_rate)
            if task.id not in billed and task.id not in in_draft:
                row["pending_to_bill"] += _money(estimated * rate.hourly_rate)
        row["billed"] += billed.get(task.id, ZERO)
        row["in_draft"] += in_draft.get(task.id, ZERO)

    total = empty()
    for row in rows.values():
        for key in total:
            total[key] += row[key]

    # Costo interno y margen: solo el CEO (`pricing.cost.view`). Al CTO le llegan vacíos.
    sees_costs = policy.has_any_scope(policy.active_grants(actor.id), Perm.COST_VIEW)

    def out(row: dict[str, Any]) -> dict[str, Any]:
        result: dict[str, Any] = {k: (v if isinstance(v, int) else _str(v)) for k, v in row.items()}
        # Margen sobre lo facturable: lo que se le cobra al cliente menos lo que le costó a AUXO.
        result["margin"] = _str(row["billable_value"] - row["internal_cost"])
        if not sees_costs:
            result["internal_cost"] = result["margin"] = result["uncosted_hours"] = None
        return result

    overruns.sort(key=lambda r: Decimal(r["over_hours"]), reverse=True)
    return {
        "project": {"id": str(project.id), "code": project.code, "name": project.name, "currency": project.currency},
        "rate": _str(rate.hourly_rate) if rate else None,
        "by_kind": {kind: out(row) for kind, row in rows.items()},
        "total": out(total),
        "overruns": overruns[:15],
        "can_see_costs": sees_costs,
    }


# --- Desgloses de facturación ---------------------------------------------------------------------


def _locked_breakdown(actor: User, breakdown_id: UUID) -> Breakdown:
    peek = Breakdown.objects.filter(id=breakdown_id).values_list("project_id", flat=True).first()
    if peek is None:
        raise NotFound()
    _project(actor, peek, lock=True)
    return Breakdown.objects.select_for_update().select_related("project", "project__client").get(id=breakdown_id)


def _require_draft(breakdown: Breakdown) -> None:
    if breakdown.status != B.DRAFT:
        raise BillingRuleViolation("Solo se modifica un desglose en borrador.")


def _bump(breakdown: Breakdown) -> None:
    breakdown.version += 1
    breakdown.save(update_fields=["version", "updated_at"])


def list_breakdowns(*, actor: User, project_id: UUID) -> list[Breakdown]:
    project = _project(actor, project_id)
    return list(Breakdown.objects.filter(project=project).order_by("-number"))


def breakdown_totals(breakdown_ids: list[UUID]) -> dict[UUID, Decimal]:
    rows = (
        BreakdownLine.objects.filter(breakdown_id__in=breakdown_ids, active=True)
        .values("breakdown_id")
        .annotate(total=Sum("amount"))
    )
    return {row["breakdown_id"]: row["total"] for row in rows}


def get_breakdown(*, actor: User, breakdown_id: UUID) -> Breakdown:
    breakdown = Breakdown.objects.select_related("project").filter(id=breakdown_id).first()
    if breakdown is None:
        raise NotFound()
    _project(actor, breakdown.project_id)
    return breakdown


def breakdown_lines(breakdown: Breakdown) -> list[BreakdownLine]:
    return list(breakdown.lines.filter(active=breakdown.status != B.CANCELLED).order_by("task_number"))


def billable_tasks(*, actor: User, project_id: UUID) -> list[Task]:
    """Funcionalidades y mejoras con horas estimadas que aún no están en ningún desglose vigente."""
    project = _project(actor, project_id)
    taken = BreakdownLine.objects.filter(active=True, task__project=project).values("task_id")
    return list(
        Task.objects.filter(project=project, kind__in=BILLABLE_KINDS, estimated_hours__isnull=False)
        .exclude(id__in=taken)
        .order_by("number")
    )


def create_breakdown(*, actor: User, project_id: UUID, title: str, ip: str | None = None) -> Breakdown:
    with transaction.atomic():
        project = _project(actor, project_id, lock=True)
        number = (Breakdown.objects.filter(project=project).aggregate(n=Max("number"))["n"] or 0) + 1
        breakdown = Breakdown.objects.create(
            company_id=project.company_id,
            project=project,
            number=number,
            title=title.strip(),
            currency=project.currency,
            created_by=actor,
        )
        audit.record(
            "billing.breakdown.created",
            actor_id=actor.id,
            entity_type="breakdown",
            entity_id=breakdown.id,
            company_id=project.company_id,
            changes={"project_id": str(project.id), "number": number, "title": breakdown.title},
            ip=ip,
        )
    return breakdown


def add_lines(
    *, actor: User, breakdown_id: UUID, expected_version: int, task_ids: list[UUID], ip: str | None = None
) -> Breakdown:
    if not task_ids:
        raise BillingRuleViolation("task_ids: elige al menos una tarea.")
    with transaction.atomic():
        breakdown = _locked_breakdown(actor, breakdown_id)
        check_version(breakdown.version, expected_version)
        _require_draft(breakdown)
        rate = current_rate(breakdown.project)
        if rate is None:
            raise BillingRuleViolation("El proyecto no tiene tarifa por hora vigente; regístrala primero.")
        if rate.currency != breakdown.currency:
            raise BillingRuleViolation("La tarifa vigente está en otra moneda que el desglose.")
        if breakdown.lines.filter(active=True).count() + len(task_ids) > MAX_LINES:
            raise BillingRuleViolation(f"Un desglose admite máximo {MAX_LINES} tareas.")
        tasks = {t.id: t for t in Task.objects.select_for_update().filter(id__in=task_ids, project=breakdown.project)}
        for task_id in task_ids:
            task = tasks.get(task_id)
            if task is None:
                raise BillingRuleViolation("Una de las tareas no existe en este proyecto.")
            if task.kind not in BILLABLE_KINDS:
                raise BillingRuleViolation(f"T-{task.number} es un bug: solo se facturan funcionalidades y mejoras.")
            if task.estimated_hours is None:
                raise BillingRuleViolation(f"T-{task.number} no tiene horas estimadas.")
        try:
            with transaction.atomic():
                for task_id in dict.fromkeys(task_ids):
                    task = tasks[task_id]
                    hours = task.estimated_hours or ZERO
                    BreakdownLine.objects.create(
                        breakdown=breakdown,
                        task=task,
                        task_number=task.number,
                        task_title=task.title,
                        kind=task.kind,
                        hours=hours,
                        hourly_rate=rate.hourly_rate,
                        amount=_money(hours * rate.hourly_rate),
                    )
        except IntegrityError as exc:
            raise ConflictError("Alguna de las tareas ya está en otro desglose.") from exc
        _bump(breakdown)
        audit.record(
            "billing.breakdown.lines_added",
            actor_id=actor.id,
            entity_type="breakdown",
            entity_id=breakdown.id,
            company_id=breakdown.company_id,
            changes={"tasks": sorted(tasks[t].number for t in dict.fromkeys(task_ids))},
            ip=ip,
        )
    return breakdown


def _locked_line(actor: User, line_id: UUID, expected_version: int) -> tuple[Breakdown, BreakdownLine]:
    breakdown_id = BreakdownLine.objects.filter(id=line_id).values_list("breakdown_id", flat=True).first()
    if breakdown_id is None:
        raise NotFound()
    breakdown = _locked_breakdown(actor, breakdown_id)
    check_version(breakdown.version, expected_version)
    _require_draft(breakdown)
    return breakdown, BreakdownLine.objects.select_for_update().get(id=line_id)


def adjust_line(
    *,
    actor: User,
    line_id: UUID,
    expected_version: int,
    amount: Decimal,
    reason: str,
    ip: str | None = None,
) -> Breakdown:
    """Ajusta el monto de una línea (descuento, cortesía, acuerdo con el cliente). Exige motivo si cambia."""
    if amount < 0:
        raise BillingRuleViolation("amount: el monto no puede ser negativo.")
    with transaction.atomic():
        breakdown, line = _locked_line(actor, line_id, expected_version)
        computed = _money(line.hours * line.hourly_rate)
        amount = _money(amount)
        reason = reason.strip()
        if amount != computed and not reason:
            raise BillingRuleViolation("reason: escribe el motivo del ajuste.")
        previous = line.amount
        line.amount = amount
        line.adjustment_reason = reason if amount != computed else ""
        line.save(update_fields=["amount", "adjustment_reason", "updated_at"])
        _bump(breakdown)
        audit.record(
            "billing.breakdown.line_adjusted",
            actor_id=actor.id,
            entity_type="breakdown",
            entity_id=breakdown.id,
            company_id=breakdown.company_id,
            changes={"task": line.task_number, "from": _str(previous), "to": _str(amount)},
            justification=line.adjustment_reason,
            ip=ip,
        )
    return breakdown


def remove_line(*, actor: User, line_id: UUID, expected_version: int, ip: str | None = None) -> Breakdown:
    with transaction.atomic():
        breakdown, line = _locked_line(actor, line_id, expected_version)
        number = line.task_number
        line.delete()
        _bump(breakdown)
        audit.record(
            "billing.breakdown.line_removed",
            actor_id=actor.id,
            entity_type="breakdown",
            entity_id=breakdown.id,
            company_id=breakdown.company_id,
            changes={"task": number},
            ip=ip,
        )
    return breakdown


def cancel_breakdown(
    *, actor: User, breakdown_id: UUID, expected_version: int, reason: str, ip: str | None = None
) -> Breakdown:
    if not reason.strip():
        raise BillingRuleViolation("reason: escribe el motivo de la anulación.")
    with transaction.atomic():
        breakdown = _locked_breakdown(actor, breakdown_id)
        check_version(breakdown.version, expected_version)
        if breakdown.status != B.DRAFT:
            raise BillingRuleViolation(
                "Solo se anula un desglose en borrador. Si la factura ya está en QuickBooks, anúlala allí."
            )
        breakdown.lines.update(active=False)
        breakdown.status = B.CANCELLED
        breakdown.version += 1
        breakdown.save(update_fields=["status", "version", "updated_at"])
        audit.record(
            "billing.breakdown.cancelled",
            actor_id=actor.id,
            entity_type="breakdown",
            entity_id=breakdown.id,
            company_id=breakdown.company_id,
            justification=reason.strip(),
            ip=ip,
        )
    return breakdown


# --- QuickBooks: conexión --------------------------------------------------------------------------


def _sha256(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def _connect_company(actor: User, company_id: UUID) -> Company:
    grants = policy.active_grants(actor.id)
    resource = policy.Resource(company_id=company_id)
    if not policy.authorize(grants, Perm.BILLING_CONNECT, resource):
        raise Forbidden("Solo el CEO conecta o desconecta QuickBooks.")
    company = Company.objects.filter(id=company_id, is_active=True).first()
    if company is None:
        raise NotFound()
    if company.country != Company.Country.US or company.default_currency != "USD":
        raise BillingRuleViolation("QuickBooks se conecta solo para la sociedad de EE. UU. en USD (AUXO LLC).")
    return company


def _context(connection: QuickBooksConnection, which: str) -> str:
    return f"{connection.company_id}:{connection.realm_id}:{which}"


def connection_status(*, actor: User) -> dict[str, Any]:
    if not can_manage(actor):
        raise Forbidden()
    connections = QuickBooksConnection.objects.select_related("company", "connected_by")
    return {
        "configured": quickbooks.is_configured(),
        "environment": quickbooks.cfg()["ENVIRONMENT"] if quickbooks.is_configured() else None,
        "can_connect": policy.has_any_scope(policy.active_grants(actor.id), Perm.BILLING_CONNECT),
        "companies": [
            {"id": str(c.id), "short_name": c.short_name}
            for c in Company.objects.filter(is_active=True, country=Company.Country.US, default_currency="USD")
        ],
        "connections": [
            {
                "company_id": str(c.company_id),
                "company": c.company.short_name,
                "environment": c.environment,
                # Solo los últimos dígitos: suficiente para reconocer la compañía sin exponer el identificador.
                "realm_hint": f"…{c.realm_id[-4:]}",
                "connected_by": c.connected_by.display_name,
                "connected_at": c.created_at.isoformat(),
                "refresh_expires_at": c.refresh_expires_at.isoformat() if c.refresh_expires_at else None,
            }
            for c in connections
        ],
    }


def start_connect(*, actor: User, company_id: UUID, ip: str | None = None) -> str:
    company = _connect_company(actor, company_id)
    conf = quickbooks.cfg()
    state = secrets.token_urlsafe(32)
    QuickBooksAuthAttempt.objects.create(
        state_hash=_sha256(state),
        company=company,
        user=actor,
        expires_at=timezone.now() + conf["AUTH_ATTEMPT_TTL"],
    )
    audit.record(
        "billing.quickbooks.connect_started",
        actor_id=actor.id,
        entity_type="company",
        entity_id=company.id,
        company_id=company.id,
        ip=ip,
    )
    return quickbooks.authorization_url(state)


def complete_connect(*, actor: User, code: str, state: str, realm_id: str, ip: str | None = None) -> Company:
    """Callback de Intuit (reenviado por la web): `state` de un solo uso y del mismo usuario que inició."""
    conf = quickbooks.cfg()
    with transaction.atomic():
        attempt = QuickBooksAuthAttempt.objects.select_for_update().filter(state_hash=_sha256(state)).first()
        if attempt is None or attempt.consumed_at is not None:
            raise BillingRuleViolation("La autorización no es válida o ya se usó; vuelve a conectar.")
        attempt.consumed_at = timezone.now()
        attempt.save(update_fields=["consumed_at", "updated_at"])
    if attempt.user_id != actor.id or attempt.expires_at <= attempt.consumed_at:
        raise BillingRuleViolation("La autorización venció o la inició otra persona; vuelve a conectar.")
    company = _connect_company(actor, attempt.company_id)
    if not realm_id.isdigit() or len(realm_id) > 40:
        raise BillingRuleViolation("QuickBooks devolvió una compañía inválida.")

    tokens = quickbooks.exchange_code(code)
    now = timezone.now()
    with transaction.atomic():
        if QuickBooksConnection.objects.filter(realm_id=realm_id).exclude(company=company).exists():
            raise BillingRuleViolation("Esa compañía de QuickBooks ya está conectada a otra sociedad.")
        existing = QuickBooksConnection.objects.select_for_update().filter(company=company).first()
        connection = existing or QuickBooksConnection(company=company)
        if existing is not None:
            connection.version += 1
            if existing.realm_id != realm_id:
                connection.service_item_id = ""  # Otra compañía de QuickBooks: el producto se vuelve a buscar.
        connection.environment = conf["ENVIRONMENT"]
        connection.realm_id = realm_id
        connection.connected_by = actor
        _store_tokens(connection, tokens, now)
        connection.save()
        audit.record(
            "billing.quickbooks.connected",
            actor_id=actor.id,
            entity_type="company",
            entity_id=company.id,
            company_id=company.id,
            changes={"environment": connection.environment, "realm_hint": realm_id[-4:]},
            ip=ip,
        )
        events.publish("billing.quickbooks_connected", "company", company.id, {"environment": connection.environment})
    return company


def _store_tokens(connection: QuickBooksConnection, tokens: quickbooks.Tokens, now: Any) -> None:
    key = quickbooks.cfg()["TOKEN_ENCRYPTION_KEY"]
    connection.access_token_enc = crypto.encrypt(key, tokens.access_token, _context(connection, "access"))
    connection.refresh_token_enc = crypto.encrypt(key, tokens.refresh_token, _context(connection, "refresh"))
    # Margen de 2 minutos: se renueva antes de que QuickBooks lo rechace.
    connection.access_expires_at = now + timedelta(seconds=max(tokens.expires_in - 120, 60))
    connection.refresh_expires_at = (
        now + timedelta(seconds=tokens.refresh_expires_in) if tokens.refresh_expires_in else None
    )


def disconnect(*, actor: User, company_id: UUID, ip: str | None = None) -> None:
    company = _connect_company(actor, company_id)
    with transaction.atomic():
        connection = QuickBooksConnection.objects.select_for_update().filter(company=company).first()
        if connection is None:
            raise NotFound()
        try:
            refresh_token = crypto.decrypt(
                quickbooks.cfg()["TOKEN_ENCRYPTION_KEY"], connection.refresh_token_enc, _context(connection, "refresh")
            )
        except (crypto.TokenCipherError, quickbooks.NotConfigured):
            refresh_token = ""
        connection.delete()
        audit.record(
            "billing.quickbooks.disconnected",
            actor_id=actor.id,
            entity_type="company",
            entity_id=company.id,
            company_id=company.id,
            ip=ip,
        )
    if refresh_token:
        quickbooks.revoke(refresh_token)  # Fuera de la transacción: no retiene bloqueos esperando a Intuit.


def _api(company_id: UUID) -> tuple[quickbooks.Api, QuickBooksConnection]:
    """Cliente con access token vigente; lo renueva (y guarda el refresh token rotado) si está por vencer."""
    conf = quickbooks.cfg()
    key = conf["TOKEN_ENCRYPTION_KEY"]
    with transaction.atomic():
        connection = QuickBooksConnection.objects.select_for_update().filter(company_id=company_id).first()
        if connection is None:
            raise BillingRuleViolation("QuickBooks no está conectado para esta sociedad.")
        if connection.environment != conf["ENVIRONMENT"]:
            raise BillingRuleViolation("La conexión es de otro ambiente de QuickBooks; vuelve a conectar.")
        try:
            if connection.access_expires_at > timezone.now():
                access = crypto.decrypt(key, connection.access_token_enc, _context(connection, "access"))
                return quickbooks.Api(connection.realm_id, access), connection
            refresh_token = crypto.decrypt(key, connection.refresh_token_enc, _context(connection, "refresh"))
        except crypto.TokenCipherError as exc:
            raise BillingRuleViolation(
                "No se pudieron leer los tokens guardados; vuelve a conectar QuickBooks."
            ) from exc
        tokens = quickbooks.refresh(refresh_token)
        _store_tokens(connection, tokens, timezone.now())
        connection.save(
            update_fields=[
                "access_token_enc",
                "refresh_token_enc",
                "access_expires_at",
                "refresh_expires_at",
                "updated_at",
            ]
        )
    return quickbooks.Api(connection.realm_id, tokens.access_token), connection


# --- QuickBooks: facturas --------------------------------------------------------------------------


def _customer_id(api: quickbooks.Api, connection: QuickBooksConnection, project: Project) -> str:
    client = project.client
    link = CustomerLink.objects.filter(client=client, realm_id=connection.realm_id).first()
    if link is not None:
        return link.qbo_customer_id
    name = client.name.strip()[:100]
    # Consulta a QuickBooks (no a nuestra base); el valor va escapado con quickbooks.quote.
    sql = f"select Id, DisplayName from Customer where DisplayName = {quickbooks.quote(name)}"  # noqa: S608
    found = api.query(sql)
    customers = found.get("Customer") or []
    if customers:
        customer_id = str(customers[0]["Id"])
    else:
        created = api.create("customer", {"DisplayName": name, "CompanyName": name})
        customer_id = str(created["Customer"]["Id"])
    CustomerLink.objects.create(
        client=client, realm_id=connection.realm_id, qbo_customer_id=customer_id, display_name=name
    )
    return customer_id


def _service_item_id(api: quickbooks.Api, connection: QuickBooksConnection) -> str:
    if connection.service_item_id:
        return connection.service_item_id
    name = quickbooks.cfg()["SERVICE_ITEM_NAME"]
    found = api.query(f"select Id, Name from Item where Name = {quickbooks.quote(name)}")  # noqa: S608
    items = found.get("Item") or []
    if not items:
        raise BillingRuleViolation(
            f"En QuickBooks no existe el producto o servicio «{name}». Créalo allí (tipo Servicio) o cambia "
            "QBO_SERVICE_ITEM_NAME en la configuración del backend."
        )
    item_id = str(items[0]["Id"])
    QuickBooksConnection.objects.filter(id=connection.id).update(service_item_id=item_id)
    return item_id


def _invoice_line(line: BreakdownLine, item_id: str) -> dict[str, Any]:
    kind = Task.Kind(line.kind).label
    description = f"T-{line.task_number} · {line.task_title} ({kind}) · {line.hours} h"
    exact = line.hours * line.hourly_rate
    if line.amount == exact:
        qty, unit_price = line.hours, line.hourly_rate
    else:
        # Monto ajustado o con más de 2 decimales: una unidad por el monto (QuickBooks exige Amount = Qty por precio).
        qty, unit_price = Decimal(1), line.amount
    return {
        "DetailType": "SalesItemLineDetail",
        "Amount": float(line.amount),
        "Description": description[:4000],
        "SalesItemLineDetail": {"ItemRef": {"value": item_id}, "Qty": float(qty), "UnitPrice": float(unit_price)},
    }


def _payment_status(total: Decimal, balance: Decimal) -> str:
    if total <= 0:
        return Breakdown.PaymentStatus.VOIDED
    if balance <= 0:
        return Breakdown.PaymentStatus.PAID
    if balance < total:
        return Breakdown.PaymentStatus.PARTIAL
    return Breakdown.PaymentStatus.PENDING


def create_invoice(*, actor: User, breakdown_id: UUID, expected_version: int, ip: str | None = None) -> Breakdown:
    """Crea la factura en QuickBooks SIN enviarla al cliente (queda como borrador para revisarla allí).

    Se mantiene bloqueado el desglose durante la llamada: dos clics simultáneos no crean dos facturas, y
    `requestid` (id del desglose + versión) hace idempotente un reintento tras un corte de red.
    """
    # Autoriza antes de tocar QuickBooks, y renueva el token en su propia transacción: si la factura falla,
    # el refresh token rotado no se pierde.
    company_id = get_breakdown(actor=actor, breakdown_id=breakdown_id).company_id
    company = Company.objects.get(id=company_id)
    if company.country != Company.Country.US or company.default_currency != "USD":
        raise BillingRuleViolation("Solo se facturan en QuickBooks proyectos de AUXO LLC en USD.")
    api, connection = _api(company.id)
    with transaction.atomic():
        breakdown = _locked_breakdown(actor, breakdown_id)
        check_version(breakdown.version, expected_version)
        _require_draft(breakdown)
        project = breakdown.project
        lines = list(breakdown.lines.filter(active=True).order_by("task_number"))
        if not lines:
            raise BillingRuleViolation("El desglose no tiene tareas.")
        if breakdown.currency != company.default_currency:
            raise BillingRuleViolation("Solo se facturan en QuickBooks proyectos de AUXO LLC en USD.")
        customer_id = _customer_id(api, connection, project)
        item_id = _service_item_id(api, connection)
        payload = {
            "CustomerRef": {"value": customer_id},
            "TxnDate": timezone.localdate().isoformat(),
            "Line": [_invoice_line(line, item_id) for line in lines],
            "CustomerMemo": {"value": breakdown.title[:1000]},
            "PrivateNote": f"AUXO OS · {project.code} · Desglose #{breakdown.number}"[:4000],
        }
        result = api.create("invoice", payload, request_id=f"auxo-{breakdown.id}-v{breakdown.version}")
        invoice = result.get("Invoice") or {}
        try:
            total = Decimal(str(invoice["TotalAmt"]))
            balance = Decimal(str(invoice.get("Balance", invoice["TotalAmt"])))
            invoice_id = str(invoice["Id"])
        except (KeyError, ArithmeticError) as exc:
            raise quickbooks.QuickBooksError("Respuesta de QuickBooks inesperada al crear la factura.") from exc
        now = timezone.now()
        breakdown.status = B.INVOICED
        breakdown.qbo_invoice_id = invoice_id
        breakdown.qbo_doc_number = str(invoice.get("DocNumber", ""))[:40]
        breakdown.qbo_total = total
        breakdown.qbo_balance = balance
        breakdown.payment_status = _payment_status(total, balance)
        breakdown.invoiced_at = now
        breakdown.invoiced_by = actor
        breakdown.synced_at = now
        breakdown.version += 1
        breakdown.save()
        audit.record(
            "billing.invoice.created",
            actor_id=actor.id,
            entity_type="breakdown",
            entity_id=breakdown.id,
            company_id=breakdown.company_id,
            changes={
                "qbo_invoice_id": invoice_id,
                "doc_number": breakdown.qbo_doc_number,
                "total": _str(total),
                "lines": len(lines),
            },
            ip=ip,
        )
        events.publish(
            "billing.invoice_created", "breakdown", breakdown.id, {"project_id": str(project.id), "total": _str(total)}
        )
    return breakdown


def sync_invoice(*, actor: User | None, breakdown_id: UUID, ip: str | None = None) -> Breakdown:
    """Lee saldo y total de la factura en QuickBooks y actualiza el estado de pago. `actor=None` = tarea programada."""
    if actor is not None:
        company_id = get_breakdown(actor=actor, breakdown_id=breakdown_id).company_id
    else:
        company_id = Breakdown.objects.values_list("company_id", flat=True).get(id=breakdown_id)
    api, _ = _api(company_id)
    with transaction.atomic():
        if actor is not None:
            breakdown = _locked_breakdown(actor, breakdown_id)
        else:
            breakdown = Breakdown.objects.select_for_update().get(id=breakdown_id)
        if breakdown.status != B.INVOICED or not breakdown.qbo_invoice_id:
            raise BillingRuleViolation("El desglose no tiene factura en QuickBooks.")
        invoice = api.get("invoice", breakdown.qbo_invoice_id).get("Invoice") or {}
        try:
            total = Decimal(str(invoice["TotalAmt"]))
            balance = Decimal(str(invoice.get("Balance", 0)))
        except (KeyError, ArithmeticError) as exc:
            raise quickbooks.QuickBooksError("Respuesta de QuickBooks inesperada al leer la factura.") from exc
        before = breakdown.payment_status
        breakdown.qbo_total = total
        breakdown.qbo_balance = balance
        breakdown.qbo_doc_number = str(invoice.get("DocNumber", breakdown.qbo_doc_number))[:40]
        breakdown.payment_status = _payment_status(total, balance)
        breakdown.synced_at = timezone.now()
        breakdown.save()
        if before != breakdown.payment_status:
            audit.record(
                "billing.invoice.status_changed",
                actor_id=actor.id if actor else None,
                entity_type="breakdown",
                entity_id=breakdown.id,
                company_id=breakdown.company_id,
                changes={"from": before, "to": breakdown.payment_status, "balance": _str(balance)},
                ip=ip,
            )
            events.publish(
                "billing.invoice_status_changed", "breakdown", breakdown.id, {"to": breakdown.payment_status}
            )
    return breakdown


def open_invoices() -> list[UUID]:
    return list(
        Breakdown.objects.filter(status=B.INVOICED)
        .exclude(payment_status__in=[Breakdown.PaymentStatus.PAID, Breakdown.PaymentStatus.VOIDED])
        .values_list("id", flat=True)
    )

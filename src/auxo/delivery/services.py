"""Comandos del módulo de entrega. Toda modificación pasa por aquí (auditoría + evento en la misma transacción)."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Any
from uuid import UUID

from django.db import IntegrityError, transaction
from django.db.models import Q, QuerySet, Sum
from django.utils import timezone
from rest_framework import status

from auxo.access import policy
from auxo.access.models import RoleAssignment
from auxo.access.roles import Perm, Role, ScopeType
from auxo.audit import services as audit
from auxo.core.concurrency import check_version
from auxo.core.errors import ConflictError, Forbidden, NotFound, ProblemError
from auxo.delivery import client_codes, task_import
from auxo.delivery.models import Client, Feature, FeatureStatusChange, Project, Task, TaskTimeLog
from auxo.events import services as events
from auxo.identity.models import User
from auxo.organization.models import Company

S = Feature.Status


class DeliveryRuleViolation(ProblemError):
    def __init__(self, detail: str) -> None:
        super().__init__(
            "delivery-rule-violation", "Regla de negocio incumplida", status.HTTP_422_UNPROCESSABLE_ENTITY, detail
        )


# --- Visibilidad --------------------------------------------------------------------------------


def project_resource(project: Project) -> policy.Resource:
    return policy.Resource(company_id=project.company_id, project_id=project.id)


def feature_resource(feature: Feature) -> policy.Resource:
    return policy.Resource(company_id=feature.company_id, project_id=feature.project_id)


def visible_projects(grants: list[policy.Grant], perm: Perm = Perm.PROJECT_VIEW) -> QuerySet[Project]:
    """Proyectos sobre los que `grants` concede `perm` (global, por sociedad o por proyecto)."""
    qs = Project.objects.all()
    companies = policy.scope_ids(grants, perm, ScopeType.COMPANY)
    if companies is None:
        return qs
    projects = policy.scope_ids(grants, perm, ScopeType.PROJECT) or set()
    return qs.filter(Q(company_id__in=companies) | Q(id__in=projects))


def _active_user(user_id: UUID | None, field: str) -> User | None:
    if user_id is None:
        return None
    user = User.objects.filter(id=user_id, status=User.Status.ACTIVE).first()
    if user is None:
        raise DeliveryRuleViolation(f"{field}: el usuario no existe o no está activo.")
    return user


def _jsonable(changes: dict[str, Any]) -> dict[str, Any]:
    return {k: (str(v) if isinstance(v, UUID | date | datetime | Decimal) else v) for k, v in changes.items()}


# --- Clientes -----------------------------------------------------------------------------------


def create_client(*, actor: User, company_id: UUID, name: str, tax_id: str = "", ip: str | None = None) -> Client:
    grants = policy.active_grants(actor.id)
    if not policy.authorize(grants, Perm.CLIENT_MANAGE, policy.Resource(company_id=company_id)):
        raise Forbidden()
    if not Company.objects.filter(id=company_id, is_active=True).exists():
        raise DeliveryRuleViolation("La sociedad indicada no existe o está inactiva.")
    name = name.strip()
    with transaction.atomic():
        if Client.objects.filter(company_id=company_id, name__iexact=name).exists():
            raise ConflictError("Ya existe un cliente con ese nombre en la sociedad.")
        client: Client | None = None
        for _ in range(3):  # Otro alta simultánea pudo tomar el mismo código: se genera otro.
            taken = Client.objects.filter(company_id=company_id).values_list("code", flat=True)
            code = client_codes.generate(name, taken)
            try:
                with transaction.atomic():
                    client = Client.objects.create(
                        company_id=company_id, name=name, code=code, tax_id=tax_id.strip(), created_by=actor
                    )
                break
            except IntegrityError as exc:
                if Client.objects.filter(company_id=company_id, name__iexact=name).exists():
                    raise ConflictError("Ya existe un cliente con ese nombre en la sociedad.") from exc
        if client is None:
            raise ConflictError("No se pudo asignar un código al cliente; inténtalo de nuevo.")
        audit.record(
            "delivery.client.created",
            actor_id=actor.id,
            entity_type="client",
            entity_id=client.id,
            company_id=company_id,
            changes={"name": client.name, "code": client.code},
            ip=ip,
        )
        events.publish("delivery.client_created", "client", client.id, {"company_id": str(company_id)})
    return client


_CLIENT_EDITABLE = {"name", "tax_id", "status"}


def update_client(
    *, actor: User, client_id: UUID, expected_version: int, changes: dict[str, Any], ip: str | None = None
) -> Client:
    unknown = set(changes) - _CLIENT_EDITABLE
    if unknown:
        raise DeliveryRuleViolation(f"Campos no editables: {', '.join(sorted(unknown))}.")
    grants = policy.active_grants(actor.id)
    with transaction.atomic():
        client = Client.objects.select_for_update().filter(id=client_id).first()
        if client is None or not policy.authorize(
            grants, Perm.CLIENT_VIEW, policy.Resource(company_id=client.company_id)
        ):
            raise NotFound()
        if not policy.authorize(grants, Perm.CLIENT_MANAGE, policy.Resource(company_id=client.company_id)):
            raise Forbidden()
        check_version(client.version, expected_version)
        for field in ("name", "tax_id", "status"):
            if field in changes:
                value = changes[field]
                setattr(client, field, value.strip() if isinstance(value, str) else value)
        client.version += 1
        try:
            with transaction.atomic():
                client.save()
        except IntegrityError as exc:
            raise ConflictError("Ya existe un cliente con ese nombre en la sociedad.") from exc
        audit.record(
            "delivery.client.updated",
            actor_id=actor.id,
            entity_type="client",
            entity_id=client.id,
            company_id=client.company_id,
            changes=_jsonable(changes),
            ip=ip,
        )
        events.publish("delivery.client_updated", "client", client.id, {"fields": sorted(changes)})
    return client


# --- Proyectos ----------------------------------------------------------------------------------

_PROJECT_EDITABLE = {"name", "leader_id", "status", "start_date", "target_end_date", "billing_model"}


def create_project(
    *,
    actor: User,
    company_id: UUID,
    client_id: UUID,
    name: str,
    code: str,
    billing_model: str,
    currency: str,
    leader_id: UUID | None = None,
    start_date: date | None = None,
    target_end_date: date | None = None,
    ip: str | None = None,
) -> Project:
    grants = policy.active_grants(actor.id)
    if not policy.authorize(grants, Perm.PROJECT_MANAGE, policy.Resource(company_id=company_id)):
        raise Forbidden()
    client = Client.objects.filter(id=client_id, company_id=company_id, status=Client.Status.ACTIVE).first()
    if client is None:
        raise DeliveryRuleViolation("El cliente no existe, está inactivo o pertenece a otra sociedad.")
    leader = _active_user(leader_id, "leader_id")
    if start_date and target_end_date and target_end_date < start_date:
        raise DeliveryRuleViolation("La fecha objetivo no puede ser anterior al inicio.")

    with transaction.atomic():
        try:
            with transaction.atomic():
                project = Project.objects.create(
                    company_id=company_id,
                    client=client,
                    name=name.strip(),
                    code=code.strip().upper(),
                    billing_model=billing_model,
                    currency=currency,
                    leader=leader,
                    start_date=start_date,
                    target_end_date=target_end_date,
                    created_by=actor,
                )
        except IntegrityError as exc:
            raise ConflictError("Ya existe un proyecto con ese código en la sociedad.") from exc
        changes = {"code": project.code, "name": project.name, "client_id": client.id, "leader_id": leader_id}
        audit.record(
            "delivery.project.created",
            actor_id=actor.id,
            entity_type="project",
            entity_id=project.id,
            company_id=company_id,
            changes=_jsonable(changes),
            ip=ip,
        )
        events.publish("delivery.project_created", "project", project.id, {"company_id": str(company_id)})
    return project


def update_project(
    *, actor: User, project_id: UUID, expected_version: int, changes: dict[str, Any], ip: str | None = None
) -> Project:
    unknown = set(changes) - _PROJECT_EDITABLE
    if unknown:
        raise DeliveryRuleViolation(f"Campos no editables: {', '.join(sorted(unknown))}.")
    grants = policy.active_grants(actor.id)
    with transaction.atomic():
        project = Project.objects.select_for_update().filter(id=project_id).first()
        if project is None or not policy.authorize(grants, Perm.PROJECT_VIEW, project_resource(project)):
            raise NotFound()
        if not policy.authorize(grants, Perm.PROJECT_MANAGE, project_resource(project)):
            raise Forbidden()
        check_version(project.version, expected_version)

        if "leader_id" in changes:
            project.leader = _active_user(changes["leader_id"], "leader_id")
        for field in ("name", "status", "start_date", "target_end_date", "billing_model"):
            if field in changes:
                setattr(project, field, changes[field])
        if project.start_date and project.target_end_date and project.target_end_date < project.start_date:
            raise DeliveryRuleViolation("La fecha objetivo no puede ser anterior al inicio.")

        project.version += 1
        project.save()
        audit.record(
            "delivery.project.updated",
            actor_id=actor.id,
            entity_type="project",
            entity_id=project.id,
            company_id=project.company_id,
            changes=_jsonable(changes),
            ip=ip,
        )
        events.publish("delivery.project_updated", "project", project.id, {"fields": sorted(changes)})
    return project


# --- Funcionalidades ----------------------------------------------------------------------------

_FEATURE_EDITABLE = {"title", "summary", "priority", "due_date", "owner_id", "source_reference"}
_FINAL_STATES = {S.CLOSED, S.CANCELLED, S.CLIENT_REJECTED}


@dataclass(frozen=True)
class TransitionRule:
    perm: Perm
    note_required: bool = False


# Transiciones permitidas por API. Las de precio (ESTIMATING → PRICE_*, PRICE_PENDING → *) las hará
# exclusivamente el módulo de precios al enviar/aprobar una estimación; no se exponen aquí.
TRANSITIONS: dict[tuple[str, str], TransitionRule] = {
    (S.REGISTERED, S.ESTIMATING): TransitionRule(Perm.FEATURE_EDIT),
    (S.REGISTERED, S.CANCELLED): TransitionRule(Perm.FEATURE_EDIT, note_required=True),
    (S.ESTIMATING, S.CANCELLED): TransitionRule(Perm.FEATURE_EDIT, note_required=True),
    # Aceptación comercial: decisión de Dirección con evidencia (correo, acta, mensaje).
    (S.PRICE_APPROVED, S.CLIENT_ACCEPTED): TransitionRule(Perm.PRICE_APPROVE, note_required=True),
    (S.PRICE_APPROVED, S.CLIENT_REJECTED): TransitionRule(Perm.PRICE_APPROVE, note_required=True),
    (S.CLIENT_ACCEPTED, S.IN_PROGRESS): TransitionRule(Perm.FEATURE_EDIT),
    (S.IN_PROGRESS, S.IN_QA): TransitionRule(Perm.FEATURE_WORK),
    (S.IN_PROGRESS, S.ON_HOLD): TransitionRule(Perm.FEATURE_EDIT, note_required=True),
    (S.ON_HOLD, S.IN_PROGRESS): TransitionRule(Perm.FEATURE_EDIT),
    (S.IN_QA, S.IN_PROGRESS): TransitionRule(Perm.FEATURE_QA, note_required=True),
    (S.IN_QA, S.DELIVERED): TransitionRule(Perm.FEATURE_QA),
    (S.DELIVERED, S.CLOSED): TransitionRule(Perm.FEATURE_EDIT),
}


def available_transitions(grants: list[policy.Grant], feature: Feature) -> list[dict[str, Any]]:
    resource = feature_resource(feature)
    return [
        {"to": to, "label": S(to).label, "note_required": rule.note_required}
        for (src, to), rule in TRANSITIONS.items()
        if src == feature.status and policy.authorize(grants, rule.perm, resource)
    ]


def _locked_visible_feature(grants: list[policy.Grant], feature_id: UUID) -> Feature:
    feature = Feature.objects.select_for_update().filter(id=feature_id).first()
    if feature is None or not policy.authorize(grants, Perm.PROJECT_VIEW, feature_resource(feature)):
        raise NotFound()
    return feature


def create_feature(
    *,
    actor: User,
    project_id: UUID,
    title: str,
    source_channel: str,
    summary: str = "",
    source_reference: str = "",
    requested_at: datetime | None = None,
    priority: str = Feature.Priority.MEDIUM,
    due_date: date | None = None,
    owner_id: UUID | None = None,
    ip: str | None = None,
) -> Feature:
    grants = policy.active_grants(actor.id)
    now = timezone.now()
    if requested_at is not None and requested_at > now + timedelta(minutes=5):
        raise DeliveryRuleViolation("La fecha de solicitud no puede ser futura.")
    owner = _active_user(owner_id, "owner_id")

    with transaction.atomic():
        # Bloquear el proyecto serializa la numeración de funcionalidades.
        project = Project.objects.select_for_update().filter(id=project_id).first()
        if project is None or not policy.authorize(grants, Perm.PROJECT_VIEW, project_resource(project)):
            raise NotFound()
        if not policy.authorize(grants, Perm.FEATURE_EDIT, project_resource(project)):
            raise Forbidden()
        if project.status != Project.Status.ACTIVE:
            raise DeliveryRuleViolation("Solo se registran funcionalidades en proyectos activos.")

        number = project.next_feature_number
        project.next_feature_number = number + 1
        project.save(update_fields=["next_feature_number", "updated_at"])
        feature = Feature.objects.create(
            company_id=project.company_id,
            project=project,
            number=number,
            title=title.strip(),
            summary=summary.strip(),
            source_channel=source_channel,
            source_reference=source_reference.strip(),
            requested_at=requested_at or now,
            priority=priority,
            due_date=due_date,
            owner=owner,
            created_by=actor,
        )
        FeatureStatusChange.objects.create(feature=feature, to_status=feature.status, actor=actor)
        audit.record(
            "delivery.feature.created",
            actor_id=actor.id,
            entity_type="feature",
            entity_id=feature.id,
            company_id=project.company_id,
            changes={"project_id": str(project.id), "number": number, "title": feature.title},
            ip=ip,
        )
        events.publish(
            "delivery.feature_registered",
            "feature",
            feature.id,
            {"project_id": str(project.id), "source_channel": source_channel},
        )
    return feature


def update_feature(
    *, actor: User, feature_id: UUID, expected_version: int, changes: dict[str, Any], ip: str | None = None
) -> Feature:
    unknown = set(changes) - _FEATURE_EDITABLE
    if unknown:
        raise DeliveryRuleViolation(f"Campos no editables: {', '.join(sorted(unknown))}.")
    grants = policy.active_grants(actor.id)
    with transaction.atomic():
        feature = _locked_visible_feature(grants, feature_id)
        if not policy.authorize(grants, Perm.FEATURE_EDIT, feature_resource(feature)):
            raise Forbidden()
        check_version(feature.version, expected_version)
        if feature.status in _FINAL_STATES:
            raise DeliveryRuleViolation("La funcionalidad está en un estado final y no se puede editar.")

        if "owner_id" in changes:
            feature.owner = _active_user(changes["owner_id"], "owner_id")
        for field in ("title", "summary", "priority", "due_date", "source_reference"):
            if field in changes:
                value = changes[field]
                setattr(feature, field, value.strip() if isinstance(value, str) else value)
        feature.version += 1
        feature.save()
        audit.record(
            "delivery.feature.updated",
            actor_id=actor.id,
            entity_type="feature",
            entity_id=feature.id,
            company_id=feature.company_id,
            changes=_jsonable(changes),
            ip=ip,
        )
        events.publish("delivery.feature_updated", "feature", feature.id, {"fields": sorted(changes)})
    return feature


def transition_feature(
    *, actor: User, feature_id: UUID, expected_version: int, to_status: str, note: str = "", ip: str | None = None
) -> Feature:
    grants = policy.active_grants(actor.id)
    with transaction.atomic():
        feature = _locked_visible_feature(grants, feature_id)
        rule = TRANSITIONS.get((feature.status, to_status))
        if rule is None:
            raise DeliveryRuleViolation(f"No se puede pasar de «{S(feature.status).label}» a «{S(to_status).label}».")
        if not policy.authorize(grants, rule.perm, feature_resource(feature)):
            raise Forbidden()
        check_version(feature.version, expected_version)
        note = note.strip()
        if rule.note_required and len(note) < 3:
            raise DeliveryRuleViolation("Esta transición requiere una nota (motivo o evidencia).")

        from_status = feature.status
        feature.status = to_status
        feature.version += 1
        feature.save(update_fields=["status", "version", "updated_at"])
        FeatureStatusChange.objects.create(
            feature=feature, from_status=from_status, to_status=to_status, actor=actor, note=note
        )
        changes = {"from": from_status, "to": to_status}
        audit.record(
            "delivery.feature.transitioned",
            actor_id=actor.id,
            entity_type="feature",
            entity_id=feature.id,
            company_id=feature.company_id,
            changes=changes,
            justification=note,
            ip=ip,
        )
        events.publish(
            "delivery.feature_status_changed",
            "feature",
            feature.id,
            {**changes, "project_id": str(feature.project_id)},
        )
    return feature


# --- Tareas (tablero Kanban) ----------------------------------------------------------------------
#
# Permisos: ver = PROJECT_VIEW; crear, editar, asignar y mover = FEATURE_WORK (todo el equipo del proyecto:
# Project, Desarrollo, QA, Diseño, DevOps, CTO, CEO). Las tareas no se borran: se mueven o se editan.

_TASK_EDITABLE = {
    "title",
    "description",
    "priority",
    "due_date",
    "assignee_id",
    "feature_id",
    "kind",
    "estimated_hours",
}
# Campos que alimentan el desglose de facturación: cambiarlos exige FEATURE_EDIT (PM, CTO, CEO).
_TASK_BILLABLE_FIELDS = ("kind", "estimated_hours")
MAX_TASKS_PER_PROJECT = 2000

# Guardas de congelamiento registradas por otros módulos (p. ej. peticiones, que delivery no puede importar):
# reciben la tarea y devuelven el motivo del bloqueo, o None si se puede editar.
_billable_freeze_guards: list[Callable[[Task], str | None]] = []


def register_billable_freeze_guard(guard: Callable[[Task], str | None]) -> None:
    if guard not in _billable_freeze_guards:
        _billable_freeze_guards.append(guard)


def task_resource(task: Task) -> policy.Resource:
    return policy.Resource(company_id=task.company_id, project_id=task.project_id)


def project_members(project: Project, perm: Perm = Perm.FEATURE_WORK) -> list[User]:
    """Usuarios activos con `perm` sobre el proyecto. Por defecto FEATURE_WORK: los asignables a una tarea.
    Con PROJECT_VIEW: todos los que ven el proyecto (p. ej. los participantes de su chat)."""
    now = timezone.now()
    rows = (
        RoleAssignment.objects.filter(revoked_at__isnull=True, user__status=User.Status.ACTIVE)
        .filter(Q(valid_until__isnull=True) | Q(valid_until__gt=now))
        .select_related("user")
    )
    grants: dict[UUID, list[policy.Grant]] = {}
    users: dict[UUID, User] = {}
    for row in rows:
        grants.setdefault(row.user_id, []).append(policy.Grant(Role(row.role), ScopeType(row.scope_type), row.scope_id))
        users[row.user_id] = row.user
    resource = project_resource(project)
    members = [users[uid] for uid, g in grants.items() if policy.authorize(g, perm, resource)]
    return sorted(members, key=lambda u: u.display_name.lower())


def _assignee(project: Project, user_id: UUID | None) -> User | None:
    if user_id is None:
        return None
    if not any(m.id == user_id for m in project_members(project)):
        raise DeliveryRuleViolation("assignee_id: la persona no está activa o no forma parte del equipo del proyecto.")
    return User.objects.get(id=user_id)


def _task_feature(project: Project, feature_id: UUID | None) -> Feature | None:
    if feature_id is None:
        return None
    feature = Feature.objects.filter(id=feature_id, project=project).first()
    if feature is None:
        raise DeliveryRuleViolation("feature_id: la funcionalidad no existe en este proyecto.")
    return feature


def _require_active_project(project: Project) -> None:
    if project.status != Project.Status.ACTIVE:
        raise DeliveryRuleViolation("El tablero solo se modifica en proyectos activos.")


def create_task(
    *,
    actor: User,
    project_id: UUID,
    title: str,
    description: str = "",
    priority: str = Feature.Priority.MEDIUM,
    due_date: date | None = None,
    assignee_id: UUID | None = None,
    feature_id: UUID | None = None,
    kind: str = Task.Kind.FEATURE,
    estimated_hours: Decimal | None = None,
    ip: str | None = None,
) -> Task:
    grants = policy.active_grants(actor.id)
    with transaction.atomic():
        # Bloquear el proyecto serializa la numeración y el orden del tablero.
        project = Project.objects.select_for_update().filter(id=project_id).first()
        if project is None or not policy.authorize(grants, Perm.PROJECT_VIEW, project_resource(project)):
            raise NotFound()
        if not policy.authorize(grants, Perm.FEATURE_WORK, project_resource(project)):
            raise Forbidden()
        _require_active_project(project)
        if Task.objects.filter(project=project).count() >= MAX_TASKS_PER_PROJECT:
            raise DeliveryRuleViolation("El proyecto alcanzó el máximo de tareas.")
        task = _insert_task(
            actor=actor,
            project=project,
            title=title,
            description=description,
            priority=priority,
            due_date=due_date,
            assignee=_assignee(project, assignee_id),
            feature=_task_feature(project, feature_id),
            status=Task.Status.TODO,
            kind=kind,
            estimated_hours=estimated_hours,
            ip=ip,
        )
    return task


def _insert_task(
    *,
    actor: User,
    project: Project,
    title: str,
    description: str,
    priority: str,
    due_date: date | None,
    assignee: User | None,
    feature: Feature | None,
    status: str,
    ip: str | None,
    source: str = "",
    kind: str = Task.Kind.FEATURE,
    estimated_hours: Decimal | None = None,
) -> Task:
    """Crea la tarea al final de su columna. Requiere el proyecto bloqueado (select_for_update)."""
    number = project.next_task_number
    project.next_task_number = number + 1
    project.save(update_fields=["next_task_number", "updated_at"])
    last = Task.objects.filter(project=project, status=status).order_by("-position").first()
    task = Task.objects.create(
        company_id=project.company_id,
        project=project,
        feature=feature,
        number=number,
        title=title.strip(),
        description=description.strip(),
        priority=priority,
        status=status,
        due_date=due_date,
        assignee=assignee,
        kind=kind,
        estimated_hours=estimated_hours,
        position=(last.position + 1) if last else 0,
        created_by=actor,
    )
    changes: dict[str, Any] = {
        "project_id": project.id,
        "number": number,
        "title": task.title,
        "kind": kind,
        "estimated_hours": estimated_hours,
        "assignee_id": assignee.id if assignee else None,
    }
    if source:
        changes["source"] = source
    audit.record(
        "delivery.task.created",
        actor_id=actor.id,
        entity_type="task",
        entity_id=task.id,
        company_id=project.company_id,
        changes=_jsonable(changes),
        ip=ip,
    )
    events.publish("delivery.task_created", "task", task.id, {"project_id": str(project.id)})
    return task


def _match_member(members: list[User], text: str) -> tuple[User | None, str | None]:
    """Busca al responsable por correo o por nombre completo (sin tildes ni mayúsculas)."""
    if not text:
        return None, None
    wanted = text.strip().lower()
    by_email = [m for m in members if m.email.lower() == wanted]
    if by_email:
        return by_email[0], None
    key = task_import.normalize(text)
    by_name = [m for m in members if m.full_name and task_import.normalize(m.full_name) == key]
    if len(by_name) == 1:
        return by_name[0], None
    if len(by_name) > 1:
        return None, f"Hay varias personas llamadas «{text}»; usa su correo."
    return None, f"«{text}» no está activo en el equipo del proyecto; elige el responsable en la lista."


def import_tasks(
    *,
    actor: User,
    project_id: UUID,
    text: str,
    assignees: list[UUID | None] | None = None,
    commit: bool = False,
    ip: str | None = None,
) -> dict[str, Any]:
    """Lee las tareas de una hoja y devuelve la vista previa fila por fila; con `commit` las crea todas o ninguna.

    `assignees` (alineada con las filas) reemplaza el responsable de la hoja: así quien carga puede asignar o
    corregir el responsable de cada tarea en la vista previa sin editar la hoja.
    """
    grants = policy.active_grants(actor.id)
    with transaction.atomic():
        project = Project.objects.select_for_update().filter(id=project_id).first()
        if project is None or not policy.authorize(grants, Perm.PROJECT_VIEW, project_resource(project)):
            raise NotFound()
        if not policy.authorize(grants, Perm.FEATURE_WORK, project_resource(project)):
            raise Forbidden()
        _require_active_project(project)
        try:
            rows = task_import.parse_sheet(text)
        except task_import.SheetError as exc:
            raise DeliveryRuleViolation(str(exc)) from exc
        if assignees is not None and len(assignees) != len(rows):
            raise DeliveryRuleViolation("assignees: debe traer un responsable (o vacío) por cada fila de la hoja.")

        members = project_members(project)
        members_by_id = {m.id: m for m in members}
        features = {f.number: f for f in Feature.objects.filter(project=project)}
        existing_titles = {t.lower() for t in Task.objects.filter(project=project).values_list("title", flat=True)}
        seen_titles: set[str] = set()

        preview: list[dict[str, Any]] = []
        resolved: list[tuple[task_import.ParsedRow, User | None, Feature | None]] = []
        for index, row in enumerate(rows):
            errors = list(row.errors)
            warnings: list[str] = []
            assignee_error: str | None = None
            if assignees is not None:
                chosen = assignees[index]
                assignee = members_by_id.get(chosen) if chosen else None
                if chosen and assignee is None:
                    errors.append("El responsable elegido no forma parte del equipo del proyecto.")
            else:
                # Aparte de `errors`: se resuelve eligiendo al responsable en la vista previa, sin editar la hoja.
                assignee, assignee_error = _match_member(members, row.assignee_text)

            feature: Feature | None = None
            if row.feature_text:
                try:
                    number = task_import.feature_number(row.feature_text)
                except ValueError:
                    errors.append(f"Funcionalidad «{row.feature_text}» no válida (usa su número, p. ej. 3).")
                else:
                    feature = features.get(number)
                    if feature is None:
                        errors.append(f"La funcionalidad #{number} no existe en este proyecto.")

            title_key = row.title.lower()
            if title_key and title_key in existing_titles:
                warnings.append("Ya hay una tarea con este título en el tablero.")
            elif title_key and title_key in seen_titles:
                warnings.append("Título repetido en la hoja.")
            seen_titles.add(title_key)

            resolved.append((row, assignee, feature))
            preview.append(
                {
                    "line": row.line,
                    "title": row.title,
                    "description": row.description,
                    "priority": row.priority,
                    "due_date": row.due_date.isoformat() if row.due_date else None,
                    "status": row.status,
                    "assignee_text": row.assignee_text,
                    "assignee_id": str(assignee.id) if assignee else None,
                    "assignee_name": assignee.display_name if assignee else None,
                    "feature_number": feature.number if feature else None,
                    "assignee_error": assignee_error,
                    "errors": errors,
                    "warnings": warnings,
                }
            )

        error_count = sum(1 for r in preview if r["errors"] or r["assignee_error"])
        result: dict[str, Any] = {
            "rows": preview,
            "error_count": error_count,
            "members": [{"id": str(m.id), "name": m.display_name} for m in members],
            "created": [],
        }
        if not commit:
            return result
        if error_count:
            raise DeliveryRuleViolation(
                f"La hoja tiene {error_count} fila(s) con errores; corrígelas antes de cargar las tareas."
            )
        if Task.objects.filter(project=project).count() + len(rows) > MAX_TASKS_PER_PROJECT:
            raise DeliveryRuleViolation("La carga supera el máximo de tareas del proyecto.")
        created = [
            _insert_task(
                actor=actor,
                project=project,
                title=row.title,
                description=row.description,
                priority=row.priority,
                due_date=row.due_date,
                assignee=assignee,
                feature=feature,
                status=row.status,
                ip=ip,
                source="import",
            )
            for row, assignee, feature in resolved
        ]
        audit.record(
            "delivery.task.imported",
            actor_id=actor.id,
            entity_type="project",
            entity_id=project.id,
            company_id=project.company_id,
            changes={"count": len(created), "numbers": [t.number for t in created]},
            ip=ip,
        )
        result["created"] = [t.number for t in created]
    return result


def _locked_task(grants: list[policy.Grant], task_id: UUID) -> tuple[Project, Task]:
    """Bloquea proyecto y tarea (en ese orden, igual que create_task, para evitar interbloqueos)."""
    peek = Task.objects.filter(id=task_id).values_list("project_id", flat=True).first()
    if peek is None:
        raise NotFound()
    project = Project.objects.select_for_update().get(id=peek)
    task = Task.objects.select_for_update().get(id=task_id)
    if not policy.authorize(grants, Perm.PROJECT_VIEW, task_resource(task)):
        raise NotFound()
    if not policy.authorize(grants, Perm.FEATURE_WORK, task_resource(task)):
        raise Forbidden()
    return project, task


def update_task(
    *, actor: User, task_id: UUID, expected_version: int, changes: dict[str, Any], ip: str | None = None
) -> Task:
    unknown = set(changes) - _TASK_EDITABLE
    if unknown:
        raise DeliveryRuleViolation(f"Campos no editables: {', '.join(sorted(unknown))}.")
    grants = policy.active_grants(actor.id)
    with transaction.atomic():
        project, task = _locked_task(grants, task_id)
        check_version(task.version, expected_version)
        _require_active_project(project)
        before = {f: getattr(task, f) for f in _TASK_BILLABLE_FIELDS if f in changes}
        before = {f: v for f, v in before.items() if v != changes[f]}
        if before:
            # Tipo y horas estimadas definen qué y cuánto se factura: solo quien edita funcionalidades.
            if not policy.authorize(grants, Perm.FEATURE_EDIT, task_resource(task)):
                raise Forbidden()
            for guard in _billable_freeze_guards:
                reason = guard(task)
                if reason:
                    raise DeliveryRuleViolation(reason)
        if "assignee_id" in changes:
            task.assignee = _assignee(project, changes["assignee_id"])
        if "feature_id" in changes:
            task.feature = _task_feature(project, changes["feature_id"])
        for field in ("title", "description", "priority", "due_date", "kind", "estimated_hours"):
            if field in changes:
                value = changes[field]
                setattr(task, field, value.strip() if isinstance(value, str) else value)
        task.version += 1
        task.save()
        audit.record(
            "delivery.task.updated",
            actor_id=actor.id,
            entity_type="task",
            entity_id=task.id,
            company_id=task.company_id,
            changes={**_jsonable(changes), **({"before": _jsonable(before)} if before else {})},
            ip=ip,
        )
        events.publish("delivery.task_updated", "task", task.id, {"fields": sorted(changes)})
    return task


def move_task(
    *, actor: User, task_id: UUID, expected_version: int, to_status: str, position: int, ip: str | None = None
) -> Task:
    """Mueve la tarjeta a `to_status`, en el índice `position` de esa columna (0 = arriba)."""
    if to_status not in Task.Status.values:
        raise DeliveryRuleViolation("Columna inválida.")
    grants = policy.active_grants(actor.id)
    with transaction.atomic():
        project, task = _locked_task(grants, task_id)
        check_version(task.version, expected_version)
        _require_active_project(project)

        column = list(Task.objects.filter(project=project, status=to_status).exclude(id=task.id).order_by("position"))
        index = max(0, min(position, len(column)))
        column.insert(index, task)
        from_status = task.status
        task.status = to_status
        task.version += 1
        task.save(update_fields=["status", "version", "updated_at"])
        renumbered = []
        for i, item in enumerate(column):
            if item.position != i:
                item.position = i
                renumbered.append(item)
        Task.objects.bulk_update(renumbered, ["position"])

        changes = {"from": from_status, "to": to_status, "position": index}
        audit.record(
            "delivery.task.moved",
            actor_id=actor.id,
            entity_type="task",
            entity_id=task.id,
            company_id=task.company_id,
            changes=changes,
            ip=ip,
        )
        if from_status != to_status:
            events.publish(
                "delivery.task_status_changed",
                "task",
                task.id,
                {"from": from_status, "to": to_status, "project_id": str(project.id)},
            )
    task.refresh_from_db()
    return task


# --- Horas reales por tarea -----------------------------------------------------------------------
#
# Uso interno: al cliente se le factura lo estimado; las horas reales muestran si AUXO se demoró de más.
# Cada persona del equipo del proyecto (FEATURE_WORK) registra sus propias horas. Borra el registro su autor
# o un C-level (TEAM_MANAGE).

TIME_LOG_MAX_AGE_DAYS = 60
MAX_HOURS_PER_DAY = Decimal("24")


def logged_hours(task_ids: list[UUID]) -> dict[UUID, Decimal]:
    rows = TaskTimeLog.objects.filter(task_id__in=task_ids).values("task_id").annotate(total=Sum("hours"))
    return {row["task_id"]: row["total"] for row in rows}


def task_time_logs(*, actor: User, task_id: UUID) -> list[TaskTimeLog]:
    task = Task.objects.filter(id=task_id).first()
    grants = policy.active_grants(actor.id)
    if task is None or not policy.authorize(grants, Perm.PROJECT_VIEW, task_resource(task)):
        raise NotFound()
    logs = TaskTimeLog.objects.filter(task=task).select_related("user")
    # Las horas y notas de otras personas son de quien tiene TIMESHEET_VIEW_OTHERS; el resto ve solo las suyas.
    if not policy.authorize(grants, Perm.TIMESHEET_VIEW_OTHERS, task_resource(task)):
        logs = logs.filter(user=actor)
    return list(logs.order_by("-work_date", "-created_at"))


def log_time(
    *, actor: User, task_id: UUID, work_date: date, hours: Decimal, note: str = "", ip: str | None = None
) -> TaskTimeLog:
    today = timezone.localdate()
    if work_date > today:
        raise DeliveryRuleViolation("work_date: no se registran horas en fechas futuras.")
    if work_date < today - timedelta(days=TIME_LOG_MAX_AGE_DAYS):
        raise DeliveryRuleViolation(f"work_date: solo se registran horas de los últimos {TIME_LOG_MAX_AGE_DAYS} días.")
    if hours <= 0 or hours > MAX_HOURS_PER_DAY:
        raise DeliveryRuleViolation("hours: deben ser más de 0 y máximo 24.")
    grants = policy.active_grants(actor.id)
    with transaction.atomic():
        project, task = _locked_task(grants, task_id)
        _require_active_project(project)
        day_total = TaskTimeLog.objects.filter(user=actor, work_date=work_date).aggregate(t=Sum("hours"))["t"]
        if (day_total or Decimal(0)) + hours > MAX_HOURS_PER_DAY:
            raise DeliveryRuleViolation("hours: superan 24 horas registradas en ese día.")
        log = TaskTimeLog.objects.create(task=task, user=actor, work_date=work_date, hours=hours, note=note.strip())
        audit.record(
            "delivery.task.time_logged",
            actor_id=actor.id,
            entity_type="task",
            entity_id=task.id,
            company_id=task.company_id,
            changes=_jsonable({"log_id": log.id, "work_date": work_date, "hours": hours}),
            ip=ip,
        )
        events.publish("delivery.task_time_logged", "task", task.id, {"project_id": str(project.id)})
    return log


def delete_time_log(*, actor: User, log_id: UUID, ip: str | None = None) -> None:
    grants = policy.active_grants(actor.id)
    with transaction.atomic():
        log = TaskTimeLog.objects.select_for_update().select_related("task").filter(id=log_id).first()
        if log is None or not policy.authorize(grants, Perm.PROJECT_VIEW, task_resource(log.task)):
            raise NotFound()
        if log.user_id != actor.id and not policy.authorize(grants, Perm.TEAM_MANAGE, task_resource(log.task)):
            raise Forbidden("Solo quien registró las horas (o Dirección) puede borrarlas.")
        audit.record(
            "delivery.task.time_log_deleted",
            actor_id=actor.id,
            entity_type="task",
            entity_id=log.task_id,
            company_id=log.task.company_id,
            changes=_jsonable(
                {"log_id": log.id, "user_id": log.user_id, "work_date": log.work_date, "hours": log.hours}
            ),
            ip=ip,
        )
        log.delete()

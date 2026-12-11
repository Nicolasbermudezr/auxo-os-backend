"""Comandos y consultas de Peticiones de clientes.

Reglas:
- Solo quien tiene `delivery.request.manage` sobre el proyecto (PM en sus proyectos; CTO y CEO en todos) ve o
  cambia algo. Para el resto la petición no existe (404, sin distinguir «no existe» de «no puede»).
- No se registran peticiones en proyectos cerrados.
- Máquina de estados (TRANSITIONS). Guardas:
  · «Estimada» exige al menos una tarea y que todas tengan horas estimadas; guarda el total presentado al cliente.
  · «En ejecución» exige al menos una tarea; «Entregada», que todas estén en «Hecho».
  · Esperar al cliente, rechazar, cancelar y volver a estimar exigen una nota.
  · «Aprobada» exige nota, evidencia adjunta y que no sea quien estimó (salvo con PRICE_APPROVE).
- Las tareas se agregan o quitan mientras la petición se analiza o estima, y durante la ejecución (trabajo
  adicional). Con la estimación presentada o aprobada, hay que volver a «En estimación» para cambiarlas.
- Evidencia: PDF, PNG o JPG subidos (almacenamiento privado, máx. 10 MB) o archivos vinculados de Google Drive
  (el enlace lo arma el api a partir del id: siempre apunta a Google).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal
from typing import Any
from uuid import UUID

from django.core.files.uploadedfile import UploadedFile
from django.db import transaction
from django.db.models import Count, Max, QuerySet, Sum
from django.utils import timezone
from rest_framework import status

from auxo.access import policy
from auxo.access.roles import Perm
from auxo.audit import services as audit
from auxo.core import private_files as files
from auxo.core.concurrency import check_version
from auxo.core.errors import ConflictError, NotFound, ProblemError
from auxo.delivery import services as delivery
from auxo.delivery.models import Feature, Project, Task
from auxo.events import services as events
from auxo.identity.models import User
from auxo.intake.models import ClientRequest, RequestEvidence, RequestStatusChange, RequestTask

S = ClientRequest.Status
EVIDENCE_MAX_BYTES = 10 * 1024 * 1024
MAX_EVIDENCE = 30
MAX_TASKS = 100


class IntakeRuleViolation(ProblemError):
    def __init__(self, detail: str) -> None:
        super().__init__(
            "request-rule-violation", "Regla de peticiones incumplida", status.HTTP_422_UNPROCESSABLE_ENTITY, detail
        )


@dataclass(frozen=True)
class Transition:
    to: str
    label: str
    note_required: bool = False


TRANSITIONS: dict[str, list[Transition]] = {
    S.RECEIVED: [
        Transition(S.ANALYSIS, "Empezar análisis"),
        Transition(S.WAITING_CLIENT, "Pedir información al cliente", True),
        Transition(S.CANCELLED, "Cancelar", True),
    ],
    S.ANALYSIS: [
        Transition(S.ESTIMATING, "Pasar a estimación"),
        Transition(S.WAITING_CLIENT, "Pedir información al cliente", True),
        Transition(S.CANCELLED, "Cancelar", True),
    ],
    S.WAITING_CLIENT: [
        Transition(S.ANALYSIS, "El cliente respondió: volver a análisis"),
        Transition(S.ESTIMATING, "El cliente respondió: pasar a estimación"),
        Transition(S.CANCELLED, "Cancelar", True),
    ],
    S.ESTIMATING: [
        Transition(S.ESTIMATED, "Cerrar estimación"),
        Transition(S.WAITING_CLIENT, "Pedir información al cliente", True),
        Transition(S.CANCELLED, "Cancelar", True),
    ],
    S.ESTIMATED: [
        Transition(S.APPROVED, "El cliente aprobó", True),
        Transition(S.REJECTED, "El cliente rechazó", True),
        Transition(S.ESTIMATING, "Volver a estimar", True),
        Transition(S.CANCELLED, "Cancelar", True),
    ],
    S.APPROVED: [
        Transition(S.IN_PROGRESS, "Iniciar ejecución"),
        Transition(S.CANCELLED, "Cancelar", True),
    ],
    S.IN_PROGRESS: [
        Transition(S.DELIVERED, "Marcar como entregada"),
        Transition(S.CANCELLED, "Cancelar", True),
    ],
    S.DELIVERED: [],
    S.REJECTED: [],
    S.CANCELLED: [],
}

CLOSED = {S.DELIVERED, S.REJECTED, S.CANCELLED}
TASKS_EDITABLE = {S.RECEIVED, S.ANALYSIS, S.WAITING_CLIENT, S.ESTIMATING, S.IN_PROGRESS}
FIELDS = ("title", "description", "source_channel", "requested_by", "requested_at", "priority", "due_date")


# --- Acceso -----------------------------------------------------------------------------------------


def managed_projects(grants: list[policy.Grant]) -> QuerySet[Project]:
    return delivery.visible_projects(grants, Perm.REQUEST_MANAGE)


def _can(grants: list[policy.Grant], project: Project) -> bool:
    return policy.authorize(grants, Perm.REQUEST_MANAGE, delivery.project_resource(project))


def _request(actor: User, request_id: UUID, *, lock: bool = False) -> ClientRequest:
    qs = ClientRequest.objects.select_related("project", "project__client", "owner", "created_by")
    if lock:
        qs = qs.select_for_update(of=("self",))
    req = qs.filter(id=request_id).first()
    if req is None or not _can(policy.active_grants(actor.id), req.project):
        raise NotFound()
    return req


def _name(user: User | None) -> str | None:
    return user.display_name if user else None


def _owner(project: Project, user_id: UUID | None) -> User | None:
    if user_id is None:
        return None
    user = User.objects.filter(id=user_id, status=User.Status.ACTIVE).first()
    if user is None or not _can(policy.active_grants(user.id), project):
        raise IntakeRuleViolation("El responsable debe ser un PM, CTO o CEO con acceso a las peticiones del proyecto.")
    return user


def _hours(value: Decimal | None) -> str | None:
    return None if value is None else f"{value:.2f}"


# --- Consultas --------------------------------------------------------------------------------------


def _row(req: ClientRequest, tasks: int = 0, hours: Decimal | None = None, evidence: int = 0) -> dict[str, Any]:
    project = req.project
    return {
        "id": str(req.id),
        "number": req.number,
        "title": req.title,
        "project": {"id": str(project.id), "code": project.code, "name": project.name},
        "client_name": project.client.name,
        "source_channel": req.source_channel,
        "requested_by": req.requested_by,
        "requested_at": req.requested_at.isoformat(),
        "priority": req.priority,
        "due_date": req.due_date.isoformat() if req.due_date else None,
        "status": req.status,
        "owner": {"id": str(req.owner_id), "name": _name(req.owner)} if req.owner_id else None,
        "estimated_hours": _hours(req.estimated_hours),
        "task_count": tasks,
        "task_hours": _hours(hours or Decimal("0")),
        "evidence_count": evidence,
        "updated_at": req.updated_at.isoformat(),
        "version": req.version,
    }


def list_requests(
    *, actor: User, project_id: UUID | None = None, status_filter: str = "", owner_id: UUID | None = None
) -> dict[str, Any]:
    grants = policy.active_grants(actor.id)
    projects = managed_projects(grants)
    # Proyecto y responsable acotan también los conteos por estado (el filtro de estado de la tabla).
    base = ClientRequest.objects.filter(project__in=projects)
    if project_id is not None:
        base = base.filter(project_id=project_id)
    if owner_id is not None:
        base = base.filter(owner_id=owner_id)
    counts = {s: 0 for s in S.values}
    for row in base.values("status").annotate(n=Count("id")):
        counts[row["status"]] = row["n"]
    qs = base.select_related("project", "project__client", "owner").annotate(
        n_tasks=Count("task_links", distinct=True),
        n_evidence=Count("evidence", distinct=True),
        hours=Sum("task_links__task__estimated_hours"),
    )
    if status_filter == "OPEN":
        qs = qs.exclude(status__in=CLOSED)
    elif status_filter in S.values:
        qs = qs.filter(status=status_filter)
    rows = qs.order_by("-updated_at")[:300]
    open_by_project = dict(
        ClientRequest.objects.filter(project__in=projects)
        .exclude(status__in=CLOSED)
        .values_list("project_id")
        .annotate(n=Count("id"))
        .values_list("project_id", "n")
    )
    return {
        "requests": [_row(r, r.n_tasks, r.hours, r.n_evidence) for r in rows],
        "counts": counts,
        "projects": [
            {
                "id": str(p.id),
                "code": p.code,
                "name": p.name,
                "client_name": p.client.name,
                "status": p.status,
                "open_requests": open_by_project.get(p.id, 0),
            }
            for p in projects.select_related("client").order_by("client__name", "code")
        ],
    }


def available_transitions(req: ClientRequest) -> list[dict[str, Any]]:
    return [{"to": t.to, "label": t.label, "note_required": t.note_required} for t in TRANSITIONS[req.status]]


def _task_row(task: Task) -> dict[str, Any]:
    return {
        "id": str(task.id),
        "number": task.number,
        "title": task.title,
        "kind": task.kind,
        "status": task.status,
        "priority": task.priority,
        "estimated_hours": _hours(task.estimated_hours),
        "assignee": {"id": str(task.assignee_id), "name": _name(task.assignee)} if task.assignee_id else None,
        "due_date": task.due_date.isoformat() if task.due_date else None,
    }


def _evidence_row(ev: RequestEvidence) -> dict[str, Any]:
    return {
        "id": str(ev.id),
        "kind": ev.kind,
        "name": ev.name,
        "description": ev.description,
        "content_type": ev.content_type,
        "size": ev.size,
        "url": ev.url or None,
        "added_by": _name(ev.added_by),
        "created_at": ev.created_at.isoformat(),
    }


def detail(*, actor: User, request_id: UUID) -> dict[str, Any]:
    req = _request(actor, request_id)
    tasks = [
        link.task
        for link in RequestTask.objects.filter(request=req)
        .select_related("task", "task__assignee")
        .order_by("task__number")
    ]
    total = sum((t.estimated_hours or Decimal("0") for t in tasks), Decimal("0"))
    evidence = RequestEvidence.objects.filter(request=req).select_related("added_by").order_by("-created_at")
    history = RequestStatusChange.objects.filter(request=req).select_related("actor").order_by("-created_at")
    linked = RequestTask.objects.values_list("task_id", flat=True)
    linkable = (
        Task.objects.filter(project=req.project)
        .exclude(id__in=linked)
        .exclude(status=Task.Status.DONE)
        .order_by("-number")[:200]
    )
    members = delivery.project_members(req.project)
    grants = policy.active_grants(actor.id)
    owners = [
        u for u in User.objects.filter(status=User.Status.ACTIVE) if _can(policy.active_grants(u.id), req.project)
    ]
    return {
        **_row(req, len(tasks), total, evidence.count()),
        "description": req.description,
        "estimated_at": req.estimated_at.isoformat() if req.estimated_at else None,
        "created_by": _name(req.created_by),
        "created_at": req.created_at.isoformat(),
        "project_status": req.project.status,
        "tasks": [_task_row(t) for t in tasks],
        "estimate": {
            "hours": _hours(total),
            "unestimated": sum(1 for t in tasks if t.estimated_hours is None),
            "done": sum(1 for t in tasks if t.status == Task.Status.DONE),
            "by_kind": {
                kind: _hours(sum((t.estimated_hours or Decimal("0") for t in tasks if t.kind == kind), Decimal("0")))
                for kind in Task.Kind.values
            },
        },
        "evidence": [_evidence_row(e) for e in evidence],
        "history": [
            {
                "id": str(h.id),
                "from_status": h.from_status,
                "to_status": h.to_status,
                "actor": _name(h.actor),
                "note": h.note,
                "created_at": h.created_at.isoformat(),
            }
            for h in history
        ],
        "transitions": available_transitions(req),
        "can_edit": req.status not in CLOSED,
        "can_edit_tasks": req.status in TASKS_EDITABLE and req.project.status != Project.Status.CLOSED,
        "linkable_tasks": [{"id": str(t.id), "number": t.number, "title": t.title} for t in linkable],
        "members": [{"id": str(u.id), "name": _name(u)} for u in members],
        "owners": [{"id": str(u.id), "name": _name(u)} for u in owners],
        "can_create_tasks": policy.authorize(grants, Perm.FEATURE_WORK, delivery.project_resource(req.project)),
    }


# --- Comandos ---------------------------------------------------------------------------------------


def _record_status(req: ClientRequest, actor: User, from_status: str, note: str = "") -> None:
    RequestStatusChange.objects.create(
        request=req, from_status=from_status, to_status=req.status, actor=actor, note=note.strip()
    )


def create_request(*, actor: User, project_id: UUID, data: dict[str, Any], ip: str | None = None) -> ClientRequest:
    grants = policy.active_grants(actor.id)
    with transaction.atomic():
        project = Project.objects.select_for_update().select_related("client").filter(id=project_id).first()
        if project is None or not _can(grants, project):
            raise NotFound()
        if project.status == Project.Status.CLOSED:
            raise IntakeRuleViolation("El proyecto está cerrado.")
        number = (ClientRequest.objects.filter(project=project).aggregate(m=Max("number"))["m"] or 0) + 1
        req = ClientRequest.objects.create(
            company_id=project.company_id,
            project=project,
            number=number,
            title=data["title"].strip(),
            description=data.get("description", "").strip(),
            source_channel=data["source_channel"],
            requested_by=data.get("requested_by", "").strip(),
            requested_at=data.get("requested_at") or timezone.localdate(),
            priority=data.get("priority") or Feature.Priority.MEDIUM,
            due_date=data.get("due_date"),
            owner=_owner(project, data.get("owner_id")) if data.get("owner_id") else actor,
            created_by=actor,
        )
        _record_status(req, actor, "")
        audit.record(
            "intake.request.created",
            actor_id=actor.id,
            entity_type="client_request",
            entity_id=req.id,
            company_id=project.company_id,
            changes={"project_id": str(project.id), "number": number, "title": req.title},
            ip=ip,
        )
        events.publish("intake.request_created", "client_request", req.id, {"project_id": str(project.id)})
    return req


def update_request(
    *, actor: User, request_id: UUID, expected_version: int, data: dict[str, Any], ip: str | None = None
) -> ClientRequest:
    with transaction.atomic():
        req = _request(actor, request_id, lock=True)
        check_version(req.version, expected_version)
        if req.status in CLOSED:
            raise IntakeRuleViolation("La petición está cerrada.")
        changed: dict[str, Any] = {}
        for field in FIELDS:
            if field not in data:
                continue
            value = data[field].strip() if isinstance(data[field], str) else data[field]
            if field == "requested_at" and value is None:
                continue
            if getattr(req, field) != value:
                changed[field] = str(value) if value is not None else None
                setattr(req, field, value)
        if "owner_id" in data:
            owner = _owner(req.project, data["owner_id"])
            if owner != req.owner:
                changed["owner"] = _name(owner)
                req.owner = owner
        req.version += 1
        req.save()
        audit.record(
            "intake.request.updated",
            actor_id=actor.id,
            entity_type="client_request",
            entity_id=req.id,
            company_id=req.company_id,
            changes={"fields": sorted(changed)},
            ip=ip,
        )
    return req


def _linked_tasks(req: ClientRequest) -> list[Task]:
    return [link.task for link in RequestTask.objects.filter(request=req).select_related("task")]


def _require_approval_evidence(req: ClientRequest, actor: User) -> None:
    """Registrar la aceptación del cliente exige evidencia y, si quien aprueba también estimó, PRICE_APPROVE."""
    if not RequestEvidence.objects.filter(request=req).exists():
        raise IntakeRuleViolation("Para registrar la aprobación del cliente adjunta la evidencia de su aceptación.")
    estimator_id = (
        RequestStatusChange.objects.filter(request=req, to_status=S.ESTIMATED)
        .order_by("-created_at")
        .values_list("actor_id", flat=True)
        .first()
    )
    can_approve = policy.authorize(
        policy.active_grants(actor.id), Perm.PRICE_APPROVE, delivery.project_resource(req.project)
    )
    if estimator_id == actor.id and not can_approve:
        raise IntakeRuleViolation("La aprobación del cliente la registra otra persona distinta de quien estimó.")


def frozen_estimate_reason(task: Task) -> str | None:
    """Guarda de delivery: con la estimación presentada o aprobada no cambian tipo ni horas de sus tareas."""
    frozen = RequestTask.objects.filter(task=task, request__status__in=[S.ESTIMATED, S.APPROVED]).exists()
    return (
        "La tarea pertenece a una petición con estimación presentada o aprobada: no se cambian tipo ni horas."
        if frozen
        else None
    )


def transition(
    *, actor: User, request_id: UUID, expected_version: int, to: str, note: str = "", ip: str | None = None
) -> ClientRequest:
    with transaction.atomic():
        req = _request(actor, request_id, lock=True)
        check_version(req.version, expected_version)
        rule = next((t for t in TRANSITIONS[req.status] if t.to == to), None)
        if rule is None:
            raise IntakeRuleViolation(f"No se puede pasar de «{S(req.status).label}» a «{S(to).label}».")
        if rule.note_required and len(note.strip()) < 3:
            raise IntakeRuleViolation("Este cambio de estado necesita una nota (el motivo).")
        tasks = _linked_tasks(req)
        if to == S.APPROVED:
            _require_approval_evidence(req, actor)
        if to == S.ESTIMATED:
            if not tasks:
                raise IntakeRuleViolation("Para cerrar la estimación agrega al menos una tarea.")
            if any(t.estimated_hours is None for t in tasks):
                raise IntakeRuleViolation("Todas las tareas deben tener horas estimadas.")
            req.estimated_hours = sum((t.estimated_hours or Decimal("0") for t in tasks), Decimal("0"))
            req.estimated_at = timezone.now()
        if to == S.IN_PROGRESS and not tasks:
            raise IntakeRuleViolation("Para iniciar la ejecución la petición debe tener tareas.")
        if to == S.DELIVERED and (not tasks or any(t.status != Task.Status.DONE for t in tasks)):
            raise IntakeRuleViolation("Para entregarla, todas sus tareas deben estar en «Hecho».")
        previous = req.status
        req.status = to
        req.version += 1
        req.save()
        _record_status(req, actor, previous, note)
        audit.record(
            "intake.request.transitioned",
            actor_id=actor.id,
            entity_type="client_request",
            entity_id=req.id,
            company_id=req.company_id,
            changes={"from": previous, "to": to, "note": note.strip()[:300]},
            ip=ip,
        )
        events.publish("intake.request_transitioned", "client_request", req.id, {"from": previous, "to": to})
    return req


# --- Evidencia --------------------------------------------------------------------------------------


def _open_for_evidence(req: ClientRequest) -> None:
    if req.status in CLOSED:
        raise IntakeRuleViolation("La petición está cerrada: ya no se cambia su evidencia.")
    if RequestEvidence.objects.filter(request=req).count() >= MAX_EVIDENCE:
        raise IntakeRuleViolation(f"La petición alcanzó el máximo de {MAX_EVIDENCE} evidencias.")


def add_file_evidence(
    *, actor: User, request_id: UUID, upload: UploadedFile, description: str = "", ip: str | None = None
) -> RequestEvidence:
    stored: files.StoredEvidence | None = None
    try:
        with transaction.atomic():
            req = _request(actor, request_id, lock=True)
            _open_for_evidence(req)
            try:
                stored = files.save(upload, req.id, prefix="requests", max_bytes=EVIDENCE_MAX_BYTES)
            except files.InvalidEvidence as exc:
                raise IntakeRuleViolation(str(exc)) from exc
            ev = RequestEvidence.objects.create(
                request=req,
                kind=RequestEvidence.Kind.FILE,
                name=stored.name,
                description=description.strip()[:300],
                file_key=stored.key,
                content_type=stored.content_type,
                size=stored.size,
                sha256=stored.sha256,
                added_by=actor,
            )
            audit.record(
                "intake.evidence.added",
                actor_id=actor.id,
                entity_type="client_request",
                entity_id=req.id,
                company_id=req.company_id,
                changes={"kind": "FILE", "name": stored.name, "sha256": stored.sha256},
                ip=ip,
            )
    except Exception:
        if stored is not None:
            files.delete(stored.key)  # Sin transacción confirmada no debe quedar un archivo huérfano.
        raise
    return ev


# Id de archivo de Google (letras, números, guion y guion bajo) y enlaces de Docs/Drive de los que se extrae.
_GOOGLE_ID = re.compile(r"^[A-Za-z0-9_-]{10,200}$")
_GOOGLE_URL = re.compile(
    r"^https://(?:docs|drive)\.google\.com/(?:(document|spreadsheets|presentation|forms|file)/d/|open\?id=)"
    r"([A-Za-z0-9_-]{10,200})"
)
_MIME_PATH = {
    "application/vnd.google-apps.document": "document",
    "application/vnd.google-apps.spreadsheet": "spreadsheets",
    "application/vnd.google-apps.presentation": "presentation",
    "application/vnd.google-apps.form": "forms",
}


def google_link(*, file_id: str = "", url: str = "", mime_type: str = "") -> tuple[str, str]:
    """(id, enlace) de un archivo de Google a partir del id elegido en el selector o de un enlace pegado.
    El enlace siempre lo arma el api: nunca se guarda una URL arbitraria."""
    kind = _MIME_PATH.get(mime_type, "")
    if url:
        match = _GOOGLE_URL.match(url.strip())
        if match is None:
            raise IntakeRuleViolation("Pega un enlace de Google Docs, Sheets, Slides o Drive.")
        kind = kind or (match.group(1) if match.group(1) and match.group(1) != "file" else "")
        file_id = match.group(2)
    if not _GOOGLE_ID.match(file_id):
        raise IntakeRuleViolation("Archivo de Google inválido.")
    if kind:
        return file_id, f"https://docs.google.com/{kind}/d/{file_id}/edit"
    return file_id, f"https://drive.google.com/file/d/{file_id}/view"


def add_google_evidence(
    *,
    actor: User,
    request_id: UUID,
    name: str,
    file_id: str = "",
    url: str = "",
    mime_type: str = "",
    description: str = "",
    ip: str | None = None,
) -> RequestEvidence:
    google_id, link = google_link(file_id=file_id, url=url, mime_type=mime_type)
    clean_name = " ".join(name.split())[:200] or "Archivo de Google"
    with transaction.atomic():
        req = _request(actor, request_id, lock=True)
        _open_for_evidence(req)
        if RequestEvidence.objects.filter(request=req, google_file_id=google_id).exists():
            raise ConflictError("Ese archivo de Google ya está vinculado a la petición.")
        ev = RequestEvidence.objects.create(
            request=req,
            kind=RequestEvidence.Kind.GOOGLE,
            name=clean_name,
            description=description.strip()[:300],
            google_file_id=google_id,
            url=link,
            content_type=mime_type[:100],
            added_by=actor,
        )
        audit.record(
            "intake.evidence.added",
            actor_id=actor.id,
            entity_type="client_request",
            entity_id=req.id,
            company_id=req.company_id,
            changes={"kind": "GOOGLE", "name": clean_name, "google_file_id": google_id},
            ip=ip,
        )
    return ev


def _evidence(actor: User, evidence_id: UUID) -> RequestEvidence:
    ev = RequestEvidence.objects.select_related("request", "request__project").filter(id=evidence_id).first()
    if ev is None or not _can(policy.active_grants(actor.id), ev.request.project):
        raise NotFound()
    return ev


def evidence_file(*, actor: User, evidence_id: UUID) -> RequestEvidence:
    ev = _evidence(actor, evidence_id)
    if ev.kind != RequestEvidence.Kind.FILE:
        raise NotFound()
    return ev


def remove_evidence(*, actor: User, evidence_id: UUID, ip: str | None = None) -> None:
    key = ""
    with transaction.atomic():
        ev = _evidence(actor, evidence_id)
        if ev.request.status in CLOSED:
            raise IntakeRuleViolation("La petición está cerrada: ya no se cambia su evidencia.")
        key = ev.file_key
        audit.record(
            "intake.evidence.removed",
            actor_id=actor.id,
            entity_type="client_request",
            entity_id=ev.request_id,
            company_id=ev.request.company_id,
            changes={"kind": ev.kind, "name": ev.name},
            ip=ip,
        )
        ev.delete()
    if key:
        files.delete(key)


# --- Tareas -----------------------------------------------------------------------------------------


def _tasks_editable(req: ClientRequest) -> None:
    if req.status not in TASKS_EDITABLE:
        raise IntakeRuleViolation(
            "Con la estimación presentada o aprobada las tareas no cambian: vuelve a «En estimación» primero."
            if req.status in {S.ESTIMATED, S.APPROVED}
            else "La petición está cerrada."
        )


def _room_for_task(req: ClientRequest) -> None:
    if RequestTask.objects.filter(request=req).count() >= MAX_TASKS:
        raise IntakeRuleViolation(f"La petición alcanzó el máximo de {MAX_TASKS} tareas.")


def _link(req: ClientRequest, task: Task, actor: User, ip: str | None, created: bool) -> None:
    RequestTask.objects.create(request=req, task=task, added_by=actor)
    req.version += 1
    req.save(update_fields=["version", "updated_at"])
    audit.record(
        "intake.task.linked",
        actor_id=actor.id,
        entity_type="client_request",
        entity_id=req.id,
        company_id=req.company_id,
        changes={"task_id": str(task.id), "number": task.number, "created": created},
        ip=ip,
    )


def create_task(*, actor: User, request_id: UUID, data: dict[str, Any], ip: str | None = None) -> Task:
    """Crea la tarea en el tablero del proyecto (columna «Por hacer») y la asocia a la petición."""
    with transaction.atomic():
        req = _request(actor, request_id, lock=True)
        _tasks_editable(req)
        _room_for_task(req)
        task = delivery.create_task(
            actor=actor,
            project_id=req.project_id,
            title=data["title"],
            description=data.get("description", ""),
            priority=data.get("priority") or req.priority,
            due_date=data.get("due_date"),
            assignee_id=data.get("assignee_id"),
            kind=data.get("kind") or Task.Kind.FEATURE,
            estimated_hours=data.get("estimated_hours"),
            ip=ip,
        )
        _link(req, task, actor, ip, created=True)
    return task


def link_task(*, actor: User, request_id: UUID, task_id: UUID, ip: str | None = None) -> None:
    with transaction.atomic():
        req = _request(actor, request_id, lock=True)
        _tasks_editable(req)
        _room_for_task(req)
        task = Task.objects.select_for_update().filter(id=task_id, project_id=req.project_id).first()
        if task is None:
            raise IntakeRuleViolation("La tarea no existe en el tablero de este proyecto.")
        if RequestTask.objects.filter(task=task).exists():
            raise ConflictError("Esa tarea ya está asociada a una petición.")
        _link(req, task, actor, ip, created=False)


def unlink_task(*, actor: User, request_id: UUID, task_id: UUID, ip: str | None = None) -> None:
    """Quita la asociación; la tarea sigue en el tablero."""
    with transaction.atomic():
        req = _request(actor, request_id, lock=True)
        _tasks_editable(req)
        link = RequestTask.objects.filter(request=req, task_id=task_id).select_related("task").first()
        if link is None:
            raise NotFound()
        audit.record(
            "intake.task.unlinked",
            actor_id=actor.id,
            entity_type="client_request",
            entity_id=req.id,
            company_id=req.company_id,
            changes={"task_id": str(task_id), "number": link.task.number},
            ip=ip,
        )
        link.delete()
        req.version += 1
        req.save(update_fields=["version", "updated_at"])

"""Documentación de proyectos: páginas tipo Notion, historial de versiones y Google Drive.

Reglas:
- Lee y edita quien ve el proyecto (`project.view`: equipo asignado y Dirección). A quien no lo ve se le
  responde 404. Con el proyecto cerrado, todo queda de solo lectura.
- El contenido es el JSON del editor (bloques). Se valida en el servidor contra una lista blanca de bloques,
  marcas y atributos (los enlaces solo http, https o mailto), así nadie guarda HTML ni scripts.
- Historial: cada guardado actualiza la última versión si es de la misma persona y tiene menos de 10 minutos;
  si no, crea una versión nueva. Restaurar crea una versión nueva (nunca se borra historia).
- Google Drive: cada persona conecta su propia cuenta (dominio de la empresa y el mismo correo de AUXO), con
  `drive.file`. Las llamadas a Google se hacen fuera de transacciones con bloqueo.
"""

from __future__ import annotations

import hashlib
import json
import secrets
from datetime import timedelta
from typing import Any
from uuid import UUID

from django.db import transaction
from django.db.models import Count, Max
from django.utils import timezone
from rest_framework import status

from auxo.access import policy
from auxo.access.roles import Perm
from auxo.audit import services as audit
from auxo.core import crypto
from auxo.core.concurrency import check_version
from auxo.core.errors import NotFound, ProblemError
from auxo.delivery.models import Project
from auxo.delivery.services import project_members, project_resource, visible_projects
from auxo.docs import google
from auxo.docs.models import DocPage, DocPageVersion, DriveAuthAttempt, DriveLink, GoogleDriveConnection
from auxo.identity.models import User

VERSION_WINDOW = timedelta(minutes=10)
MAX_CONTENT_BYTES = 1_000_000
MAX_NODES = 50_000
MAX_DEPTH = 6  # Niveles de páginas anidadas.
MAX_PUBLISH_BYTES = 2_000_000
VERSIONS_LIMIT = 100
RECENT_LIMIT = 15

NODES = {
    "doc",
    "paragraph",
    "text",
    "heading",
    "bulletList",
    "orderedList",
    "listItem",
    "taskList",
    "taskItem",
    "blockquote",
    "codeBlock",
    "horizontalRule",
    "hardBreak",
}
MARKS = {"bold", "italic", "strike", "code", "underline", "link"}
LINK_SCHEMES = ("http://", "https://", "mailto:")


class DocsRuleViolation(ProblemError):
    def __init__(self, detail: str) -> None:
        super().__init__(
            "docs-rule-violation", "Regla de documentación incumplida", status.HTTP_422_UNPROCESSABLE_ENTITY, detail
        )


class DriveNotConnected(ProblemError):
    def __init__(self) -> None:
        super().__init__(
            "google-drive-not-connected",
            "Google Drive no está conectado",
            status.HTTP_409_CONFLICT,
            "Conecta tu cuenta de Google para usar Drive desde AUXO.",
        )


def _sha256(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def _name(user: User | None) -> str:
    return "" if user is None else user.display_name


# --- Acceso --------------------------------------------------------------------------------------


def _project(actor: User, project_id: UUID, *, write: bool = False) -> Project:
    project = Project.objects.filter(id=project_id).first()
    grants = policy.active_grants(actor.id)
    if project is None or not policy.authorize(grants, Perm.PROJECT_VIEW, project_resource(project)):
        raise NotFound()
    if write and project.status == Project.Status.CLOSED:
        raise DocsRuleViolation("El proyecto está cerrado: su documentación es de solo lectura.")
    return project


def _page(actor: User, page_id: UUID, *, write: bool = False, lock: bool = False) -> DocPage:
    project_id = DocPage.objects.filter(id=page_id).values_list("project_id", flat=True).first()
    if project_id is None:
        raise NotFound()
    _project(actor, project_id, write=write)
    qs = DocPage.objects.select_related("created_by", "updated_by")
    page = (qs.select_for_update(of=("self",)) if lock else qs).get(id=page_id)
    if write and page.archived_at is not None:
        raise DocsRuleViolation("La página está archivada.")
    return page


def _link(actor: User, link_id: UUID, *, write: bool = False) -> DriveLink:
    link = DriveLink.objects.select_related("linked_by").filter(id=link_id).first()
    if link is None:
        raise NotFound()
    _project(actor, link.project_id, write=write)
    return link


# --- Contenido -----------------------------------------------------------------------------------


def _clean_attrs(kind: str, attrs: Any) -> dict[str, Any] | None:
    a = attrs if isinstance(attrs, dict) else {}
    if kind == "heading":
        level = a.get("level")
        return {"level": level if isinstance(level, int) and 1 <= level <= 3 else 2}
    if kind == "orderedList":
        start = a.get("start")
        return {"start": start if isinstance(start, int) and 0 <= start <= 100_000 else 1}
    if kind == "taskItem":
        return {"checked": a.get("checked") is True}
    if kind == "codeBlock":
        language = a.get("language")
        ok = isinstance(language, str) and len(language) <= 30 and language.replace("-", "").isalnum()
        return {"language": language if ok else None}
    return None


def _clean_marks(marks: Any) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for mark in marks if isinstance(marks, list) else []:
        if not isinstance(mark, dict) or mark.get("type") not in MARKS:
            continue
        if mark["type"] == "link":
            attrs = mark.get("attrs")
            href = str(attrs.get("href") or "").strip() if isinstance(attrs, dict) else ""
            if not href.lower().startswith(LINK_SCHEMES) or len(href) > 2000:
                continue  # Enlace no permitido (p. ej. javascript:): se quita la marca y queda el texto.
            out.append({"type": "link", "attrs": {"href": href}})
        else:
            out.append({"type": mark["type"]})
    return out


def clean_content(content: Any) -> dict[str, Any]:
    """Valida y normaliza el documento del editor. Lo que no está en la lista blanca se descarta."""
    if content in (None, {}):
        return {"type": "doc", "content": [{"type": "paragraph"}]}
    if not isinstance(content, dict) or content.get("type") != "doc":
        raise DocsRuleViolation("content: formato de documento inválido.")
    if len(json.dumps(content)) > MAX_CONTENT_BYTES:
        raise DocsRuleViolation("content: la página es demasiado grande (máximo 1 MB de texto).")
    count = 0

    def walk(node: Any, depth: int) -> dict[str, Any] | None:
        nonlocal count
        count += 1
        if count > MAX_NODES or depth > 40:
            raise DocsRuleViolation("content: la página tiene demasiados bloques.")
        if not isinstance(node, dict) or node.get("type") not in NODES:
            return None
        kind = node["type"]
        out: dict[str, Any] = {"type": kind}
        if kind == "text":
            text = node.get("text")
            if not isinstance(text, str) or not text:
                return None
            out["text"] = text
            marks = _clean_marks(node.get("marks"))
            if marks:
                out["marks"] = marks
            return out
        attrs = _clean_attrs(kind, node.get("attrs"))
        if attrs is not None:
            out["attrs"] = attrs
        children = node.get("content")
        if isinstance(children, list):
            cleaned = [c for c in (walk(child, depth + 1) for child in children) if c is not None]
            if cleaned:
                out["content"] = cleaned
        return out

    cleaned = walk(content, 0)
    if cleaned is None or not cleaned.get("content"):
        return {"type": "doc", "content": [{"type": "paragraph"}]}
    return cleaned


def _clean_title(title: str) -> str:
    value = " ".join(title.split())[:200]
    if not value:
        raise DocsRuleViolation("title: la página necesita un título.")
    return value


# --- Lecturas ------------------------------------------------------------------------------------


def _page_row(page: DocPage) -> dict[str, Any]:
    return {
        "id": str(page.id),
        "parent_id": str(page.parent_id) if page.parent_id else None,
        "title": page.title,
        "icon": page.icon,
        "kind": page.kind,
        "position": page.position,
        "updated_at": page.updated_at.isoformat(),
        "updated_by": {"id": str(page.updated_by_id), "name": _name(page.updated_by)},
        "drive_url": page.drive_url or None,
    }


def _link_row(link: DriveLink) -> dict[str, Any]:
    return {
        "id": str(link.id),
        "file_id": link.file_id,
        "name": link.name,
        "mime_type": link.mime_type,
        "is_google_doc": link.mime_type == google.GOOGLE_DOC,
        "web_view_link": link.web_view_link,
        "icon_link": link.icon_link or None,
        "linked_by": {"id": str(link.linked_by_id), "name": _name(link.linked_by)},
        "linked_at": link.created_at.isoformat(),
    }


def drive_status(*, actor: User) -> dict[str, Any]:
    conn = GoogleDriveConnection.objects.filter(user=actor).first()
    return {
        "configured": google.is_configured(),
        "picker": google.picker_configured(),
        "connected": conn is not None,
        "email": conn.google_email if conn else None,
    }


def project_docs(*, actor: User, project_id: UUID) -> dict[str, Any]:
    project = _project(actor, project_id)
    pages = (
        DocPage.objects.filter(project=project, archived_at__isnull=True)
        .select_related("updated_by")
        .order_by("position", "created_at")
    )
    links = DriveLink.objects.filter(project=project).select_related("linked_by").order_by("-created_at")
    return {
        "project": {"id": str(project.id), "code": project.code, "name": project.name},
        "can_edit": project.status != Project.Status.CLOSED,
        "pages": [_page_row(p) for p in pages],
        "links": [_link_row(link) for link in links],
        "drive": drive_status(actor=actor),
    }


def overview(*, actor: User) -> dict[str, Any]:
    """Documentación de todos los proyectos que la persona ve: conteos por proyecto y lo editado hace poco."""
    projects = list(visible_projects(policy.active_grants(actor.id)).order_by("code"))
    ids = [p.id for p in projects]
    live = DocPage.objects.filter(project_id__in=ids, archived_at__isnull=True)
    stats = {
        row["project_id"]: row for row in live.values("project_id").annotate(pages=Count("id"), last=Max("updated_at"))
    }
    links = dict(
        DriveLink.objects.filter(project_id__in=ids)
        .values("project_id")
        .annotate(n=Count("id"))
        .values_list("project_id", "n")
    )
    recent = live.select_related("updated_by").order_by("-updated_at")[:RECENT_LIMIT]
    by_id = {p.id: p for p in projects}
    return {
        "projects": [
            {
                "id": str(p.id),
                "code": p.code,
                "name": p.name,
                "status": p.status,
                "pages": stats.get(p.id, {}).get("pages", 0),
                "links": links.get(p.id, 0),
                "last_updated_at": stats[p.id]["last"].isoformat() if p.id in stats else None,
            }
            for p in projects
        ],
        "recent": [
            {
                **_page_row(page),
                "project": {"id": str(page.project_id), "code": by_id[page.project_id].code},
            }
            for page in recent
        ],
        "drive": drive_status(actor=actor),
    }


def _breadcrumb(page: DocPage) -> list[dict[str, str]]:
    trail: list[dict[str, str]] = []
    parent_id = page.parent_id
    seen: set[UUID] = set()
    while parent_id is not None and parent_id not in seen and len(trail) < MAX_DEPTH + 1:
        seen.add(parent_id)
        parent = DocPage.objects.filter(id=parent_id).only("id", "title", "icon", "parent_id").first()
        if parent is None:
            break
        trail.append({"id": str(parent.id), "title": parent.title, "icon": parent.icon})
        parent_id = parent.parent_id
    return list(reversed(trail))


def page_detail(*, actor: User, page_id: UUID) -> dict[str, Any]:
    page = _page(actor, page_id)
    project = Project.objects.get(id=page.project_id)
    children = DocPage.objects.filter(parent=page, archived_at__isnull=True).select_related("updated_by")
    return {
        **_page_row(page),
        "project": {"id": str(project.id), "code": project.code, "name": project.name},
        "content": page.content,
        "version": page.version,
        "archived": page.archived_at is not None,
        "can_edit": project.status != Project.Status.CLOSED and page.archived_at is None,
        "created_at": page.created_at.isoformat(),
        "created_by": {"id": str(page.created_by_id), "name": _name(page.created_by)},
        "drive_published_at": page.drive_published_at.isoformat() if page.drive_published_at else None,
        "breadcrumb": _breadcrumb(page),
        "children": [_page_row(c) for c in children.order_by("position", "created_at")],
    }


def page_versions(*, actor: User, page_id: UUID) -> list[dict[str, Any]]:
    page = _page(actor, page_id)
    rows = page.versions.select_related("author").order_by("-number")[:VERSIONS_LIMIT]
    return [
        {
            "id": str(v.id),
            "number": v.number,
            "title": v.title,
            "author": {"id": str(v.author_id), "name": _name(v.author)},
            "saved_at": v.updated_at.isoformat(),
        }
        for v in rows
    ]


def version_detail(*, actor: User, page_id: UUID, version_id: UUID) -> dict[str, Any]:
    page = _page(actor, page_id)
    version = page.versions.select_related("author").filter(id=version_id).first()
    if version is None:
        raise NotFound()
    return {
        "id": str(version.id),
        "number": version.number,
        "title": version.title,
        "content": version.content,
        "author": {"id": str(version.author_id), "name": _name(version.author)},
        "saved_at": version.updated_at.isoformat(),
    }


# --- Escrituras ----------------------------------------------------------------------------------


def _snapshot(page: DocPage, actor: User, *, force_new: bool = False) -> None:
    last = page.versions.order_by("-number").first()
    now = timezone.now()
    if not force_new and last is not None and last.author_id == actor.id and now - last.created_at < VERSION_WINDOW:
        last.title = page.title
        last.content = page.content
        last.save(update_fields=["title", "content", "updated_at"])
        return
    DocPageVersion.objects.create(
        page=page, number=(last.number + 1) if last else 1, title=page.title, content=page.content, author=actor
    )


def _depth(parent: DocPage | None) -> int:
    depth = 0
    current = parent
    while current is not None and depth <= MAX_DEPTH:
        depth += 1
        current = DocPage.objects.filter(id=current.parent_id).first() if current.parent_id else None
    return depth


def _parent(project: Project, parent_id: UUID | None) -> DocPage | None:
    if parent_id is None:
        return None
    parent = DocPage.objects.filter(id=parent_id, project=project, archived_at__isnull=True).first()
    if parent is None:
        raise DocsRuleViolation("parent_id: la página superior no existe en este proyecto.")
    if _depth(parent) >= MAX_DEPTH:
        raise DocsRuleViolation(f"parent_id: máximo {MAX_DEPTH} niveles de páginas anidadas.")
    return parent


def _next_position(project: Project, parent: DocPage | None) -> int:
    top = DocPage.objects.filter(project=project, parent=parent).aggregate(m=Max("position"))["m"]
    return 0 if top is None else top + 1


def create_page(
    *,
    actor: User,
    project_id: UUID,
    title: str,
    kind: str = DocPage.Kind.GENERAL,
    icon: str = "",
    parent_id: UUID | None = None,
    content: Any = None,
    ip: str | None = None,
) -> DocPage:
    project = _project(actor, project_id, write=True)
    if kind not in DocPage.Kind.values:
        raise DocsRuleViolation("kind: tipo de página inválido.")
    cleaned = clean_content(content)
    with transaction.atomic():
        parent = _parent(project, parent_id)
        page = DocPage.objects.create(
            project=project,
            parent=parent,
            title=_clean_title(title),
            icon=icon.strip()[:16],
            kind=kind,
            content=cleaned,
            position=_next_position(project, parent),
            created_by=actor,
            updated_by=actor,
        )
        _snapshot(page, actor, force_new=True)
        audit.record(
            "docs.page.created",
            actor_id=actor.id,
            entity_type="doc_page",
            entity_id=page.id,
            company_id=project.company_id,
            changes={"project_id": str(project.id), "kind": kind, "parent_id": str(parent_id) if parent_id else None},
            ip=ip,
        )
    return page


_UNSET: Any = object()


def update_page(
    *,
    actor: User,
    page_id: UUID,
    expected_version: int,
    title: str | None = None,
    icon: str | None = None,
    kind: str | None = None,
    content: Any = _UNSET,
    parent_id: Any = _UNSET,
) -> DocPage:
    """Guardado del editor (también el automático). Sin auditoría por guardado: el historial lo cubre."""
    cleaned = clean_content(content) if content is not _UNSET else None
    with transaction.atomic():
        page = _page(actor, page_id, write=True, lock=True)
        check_version(page.version, expected_version)
        if title is not None:
            page.title = _clean_title(title)
        if icon is not None:
            page.icon = icon.strip()[:16]
        if kind is not None:
            if kind not in DocPage.Kind.values:
                raise DocsRuleViolation("kind: tipo de página inválido.")
            page.kind = kind
        if cleaned is not None:
            page.content = cleaned
        if parent_id is not _UNSET and parent_id != page.parent_id:
            project = Project.objects.get(id=page.project_id)
            parent = _parent(project, parent_id)
            ancestor = parent
            while ancestor is not None:  # No se puede mover una página dentro de sí misma o de una hija.
                if ancestor.id == page.id:
                    raise DocsRuleViolation("parent_id: no puedes mover una página dentro de sí misma.")
                ancestor = DocPage.objects.filter(id=ancestor.parent_id).first() if ancestor.parent_id else None
            page.parent = parent
            page.position = _next_position(project, parent)
        page.updated_by = actor
        page.version += 1
        page.save()
        _snapshot(page, actor)
    return page


def archive_page(*, actor: User, page_id: UUID, expected_version: int, ip: str | None = None) -> None:
    """Archiva la página y todas sus subpáginas (siguen en la base y en el historial)."""
    with transaction.atomic():
        page = _page(actor, page_id, write=True, lock=True)
        check_version(page.version, expected_version)
        ids = [page.id]
        frontier = [page.id]
        while frontier:
            frontier = list(
                DocPage.objects.filter(parent_id__in=frontier, archived_at__isnull=True).values_list("id", flat=True)
            )
            ids.extend(frontier)
        now = timezone.now()
        for item in DocPage.objects.select_for_update().filter(id__in=ids):
            item.archived_at = now
            item.version += 1
            item.updated_by = actor
            item.save(update_fields=["archived_at", "version", "updated_by", "updated_at"])
        project = Project.objects.get(id=page.project_id)
        audit.record(
            "docs.page.archived",
            actor_id=actor.id,
            entity_type="doc_page",
            entity_id=page.id,
            company_id=project.company_id,
            changes={"pages": len(ids)},
            ip=ip,
        )


def restore_version(
    *, actor: User, page_id: UUID, version_id: UUID, expected_version: int, ip: str | None = None
) -> DocPage:
    with transaction.atomic():
        page = _page(actor, page_id, write=True, lock=True)
        check_version(page.version, expected_version)
        version = page.versions.filter(id=version_id).first()
        if version is None:
            raise NotFound()
        page.title = version.title
        page.content = version.content
        page.updated_by = actor
        page.version += 1
        page.save()
        _snapshot(page, actor, force_new=True)
        project = Project.objects.get(id=page.project_id)
        audit.record(
            "docs.page.restored",
            actor_id=actor.id,
            entity_type="doc_page",
            entity_id=page.id,
            company_id=project.company_id,
            changes={"version": version.number},
            ip=ip,
        )
    return page


# --- Google Drive: conexión de la persona ----------------------------------------------------------


def _context(user_id: UUID, which: str) -> str:
    return f"drive:{user_id}:{which}"


def start_connect(*, actor: User, project_id: UUID | None = None, ip: str | None = None) -> str:
    conf = google.cfg()
    project = _project(actor, project_id) if project_id else None
    state = secrets.token_urlsafe(32)
    DriveAuthAttempt.objects.create(
        state_hash=_sha256(state), user=actor, project=project, expires_at=timezone.now() + conf["AUTH_ATTEMPT_TTL"]
    )
    audit.record("docs.drive.connect_started", actor_id=actor.id, entity_type="user", entity_id=actor.id, ip=ip)
    return google.authorization_url(state, login_hint=actor.email)


def complete_connect(*, actor: User, code: str, state: str, ip: str | None = None) -> UUID | None:
    """Callback de Google (reenviado por la web). Devuelve el proyecto desde el que se inició, si hubo uno."""
    conf = google.cfg()
    with transaction.atomic():
        attempt = DriveAuthAttempt.objects.select_for_update().filter(state_hash=_sha256(state)).first()
        if attempt is None or attempt.consumed_at is not None:
            raise DocsRuleViolation("La autorización no es válida o ya se usó; vuelve a conectar.")
        attempt.consumed_at = timezone.now()
        attempt.save(update_fields=["consumed_at", "updated_at"])
    if attempt.user_id != actor.id or attempt.expires_at <= attempt.consumed_at:
        raise DocsRuleViolation("La autorización venció o la inició otra persona; vuelve a conectar.")

    tokens = google.exchange_code(code)
    if google.DRIVE_FILE_SCOPE not in tokens.scopes.split():
        google.revoke(tokens.access_token)
        raise DocsRuleViolation("Debes permitir el acceso a Google Drive para conectarlo con AUXO.")
    if not tokens.refresh_token:
        raise DocsRuleViolation("Google no entregó un permiso duradero; vuelve a conectar.")
    info = google.userinfo(tokens.access_token)
    email = str(info.get("email") or "").lower()
    domain = email.rpartition("@")[2]
    if not info.get("email_verified") or domain not in [d.lower() for d in conf["ALLOWED_DOMAINS"]]:
        google.revoke(tokens.refresh_token)
        raise DocsRuleViolation("Conecta tu cuenta de Google de la empresa.")
    if email != actor.email.lower():
        google.revoke(tokens.refresh_token)
        raise DocsRuleViolation(f"Conecta la misma cuenta con la que entras a AUXO ({actor.email}).")

    now = timezone.now()
    key = conf["TOKEN_ENCRYPTION_KEY"]
    with transaction.atomic():
        conn = GoogleDriveConnection.objects.select_for_update().filter(user=actor).first()
        conn = conn or GoogleDriveConnection(user=actor)
        conn.google_email = email
        conn.access_token_enc = crypto.encrypt(key, tokens.access_token, _context(actor.id, "access"))
        conn.refresh_token_enc = crypto.encrypt(key, tokens.refresh_token, _context(actor.id, "refresh"))
        conn.access_expires_at = now + timedelta(seconds=max(tokens.expires_in - 120, 60))
        conn.scopes = tokens.scopes[:500]
        conn.save()
        audit.record("docs.drive.connected", actor_id=actor.id, entity_type="user", entity_id=actor.id, ip=ip)
    return attempt.project_id


def disconnect(*, actor: User, ip: str | None = None) -> None:
    with transaction.atomic():
        conn = GoogleDriveConnection.objects.select_for_update().filter(user=actor).first()
        if conn is None:
            raise NotFound()
        try:
            refresh_token = crypto.decrypt(
                google.cfg()["TOKEN_ENCRYPTION_KEY"], conn.refresh_token_enc, _context(actor.id, "refresh")
            )
        except (crypto.TokenCipherError, google.NotConfigured):
            refresh_token = ""
        conn.delete()
        audit.record("docs.drive.disconnected", actor_id=actor.id, entity_type="user", entity_id=actor.id, ip=ip)
    if refresh_token:
        google.revoke(refresh_token)


def _access_token(actor: User) -> str:
    """Access token vigente de la persona; lo renueva si vence. Si Google ya no lo acepta, se desconecta."""
    key = google.cfg()["TOKEN_ENCRYPTION_KEY"]
    with transaction.atomic():
        conn = GoogleDriveConnection.objects.select_for_update().filter(user=actor).first()
        if conn is None:
            raise DriveNotConnected()
        try:
            if conn.access_expires_at > timezone.now():
                return crypto.decrypt(key, conn.access_token_enc, _context(actor.id, "access"))
            refresh_token = crypto.decrypt(key, conn.refresh_token_enc, _context(actor.id, "refresh"))
        except crypto.TokenCipherError:
            conn.delete()
            raise DriveNotConnected() from None
        try:
            tokens = google.refresh(refresh_token)
        except google.GoogleError as exc:
            if exc.auth:
                conn.delete()  # Revocado o vencido en Google: hay que volver a conectar.
                raise DriveNotConnected() from exc
            raise
        conn.access_token_enc = crypto.encrypt(key, tokens.access_token, _context(actor.id, "access"))
        if tokens.refresh_token:
            conn.refresh_token_enc = crypto.encrypt(key, tokens.refresh_token, _context(actor.id, "refresh"))
        conn.access_expires_at = timezone.now() + timedelta(seconds=max(tokens.expires_in - 120, 60))
        conn.save(update_fields=["access_token_enc", "refresh_token_enc", "access_expires_at", "updated_at"])
    return tokens.access_token


def _drive(actor: User) -> google.Drive:
    return google.Drive(_access_token(actor))


def picker_config(*, actor: User) -> dict[str, Any]:
    """Lo que el selector de Google necesita en el navegador: llave de navegador (pública, restringida por
    referer), número de proyecto y un access token corto con `drive.file` de la propia persona."""
    conf = google.cfg()
    if not google.picker_configured():
        raise google.NotConfigured()
    return {
        "api_key": conf["PICKER_API_KEY"],
        "app_id": conf["APP_ID"],
        "client_id": conf["CLIENT_ID"],
        "access_token": _access_token(actor),
    }


# --- Google Drive: archivos del proyecto -----------------------------------------------------------


def _store_link(project: Project, actor: User, info: dict[str, Any]) -> DriveLink:
    file_id = str(info.get("id") or "")
    web_view = str(info.get("webViewLink") or "")
    if not file_id or not web_view.startswith("https://"):
        raise google.GoogleError("Google Drive devolvió un archivo inválido.")
    link, _ = DriveLink.objects.update_or_create(
        project=project,
        file_id=file_id,
        defaults={
            "name": str(info.get("name") or "Sin título")[:300],
            "mime_type": str(info.get("mimeType") or "")[:120],
            "web_view_link": web_view[:500],
            "icon_link": str(info.get("iconLink") or "")[:500]
            if str(info.get("iconLink", "")).startswith("https://")
            else "",
            "linked_by": actor,
        },
    )
    return link


def link_file(*, actor: User, project_id: UUID, file_id: str, ip: str | None = None) -> DriveLink:
    project = _project(actor, project_id, write=True)
    if not file_id or len(file_id) > 200 or not file_id.replace("-", "").replace("_", "").isalnum():
        raise DocsRuleViolation("file_id: identificador de Drive inválido.")
    info = _drive(actor).get_file(file_id)  # Comprueba que la persona tiene acceso real al archivo.
    if info.get("trashed"):
        raise DocsRuleViolation("El archivo está en la papelera de Drive.")
    with transaction.atomic():
        link = _store_link(project, actor, info)
        audit.record(
            "docs.drive.linked",
            actor_id=actor.id,
            entity_type="drive_link",
            entity_id=link.id,
            company_id=project.company_id,
            changes={"project_id": str(project.id), "mime_type": link.mime_type},
            ip=ip,
        )
    return link


def link_detail(*, actor: User, link_id: UUID) -> dict[str, Any]:
    link = _link(actor, link_id)
    project = Project.objects.get(id=link.project_id)
    return {
        **_link_row(link),
        "project": {"id": str(project.id), "code": project.code, "name": project.name},
        "can_edit": project.status != Project.Status.CLOSED,
    }


def unlink(*, actor: User, link_id: UUID, ip: str | None = None) -> None:
    """Quita el vínculo con el proyecto (el archivo sigue en Drive)."""
    link = _link(actor, link_id, write=True)
    project = Project.objects.get(id=link.project_id)
    with transaction.atomic():
        DocPage.objects.filter(project=project, drive_file_id=link.file_id).update(
            drive_file_id="", drive_url="", drive_published_at=None
        )
        link.delete()
        audit.record(
            "docs.drive.unlinked",
            actor_id=actor.id,
            entity_type="drive_link",
            entity_id=link_id,
            company_id=project.company_id,
            ip=ip,
        )


def export_link(*, actor: User, link_id: UUID) -> dict[str, Any]:
    """HTML del Google Doc vinculado, para importarlo a una página (la web lo convierte a bloques)."""
    link = _link(actor, link_id, write=True)
    if link.mime_type != google.GOOGLE_DOC:
        raise DocsRuleViolation("Solo se pueden importar documentos de Google Docs.")
    return {"name": link.name, "html": _drive(actor).export_html(link.file_id)}


def publish_page(*, actor: User, page_id: UUID, html: str, ip: str | None = None) -> DocPage:
    """Publica la página como Google Doc (o actualiza el ya publicado) y lo comparte con el equipo como editor.

    El HTML lo genera la web desde el contenido validado de la página; aquí solo se limita su tamaño.
    """
    page = _page(actor, page_id, write=True)
    project = Project.objects.get(id=page.project_id)
    if len(html.encode()) > MAX_PUBLISH_BYTES:
        raise DocsRuleViolation("La página es demasiado grande para publicarla.")
    drive = _drive(actor)
    name = f"{project.code} · {page.title}"[:300]
    document = f'<!DOCTYPE html><html><head><meta charset="utf-8"><title></title></head><body>{html}</body></html>'
    if page.drive_file_id:
        info = drive.update_doc(page.drive_file_id, name, document)
        created = False
    else:
        info = drive.create_doc(name, document)
        created = True
    file_id = str(info.get("id") or "")
    shared = 0
    if created and file_id:
        for member in project_members(project, Perm.PROJECT_VIEW):
            email = member.email.lower()
            if member.id == actor.id or email.rpartition("@")[2] not in google.cfg()["ALLOWED_DOMAINS"]:
                continue
            try:
                drive.share_with(file_id, email)
                shared += 1
            except google.GoogleError:
                continue  # Una persona sin cuenta de Google no frena la publicación.
    with transaction.atomic():
        link = _store_link(project, actor, info)
        # Sin subir la versión de la página: el editor abierto sigue guardando sin conflicto.
        DocPage.objects.filter(id=page.id).update(
            drive_file_id=link.file_id, drive_url=link.web_view_link, drive_published_at=timezone.now()
        )
        audit.record(
            "docs.page.published",
            actor_id=actor.id,
            entity_type="doc_page",
            entity_id=page.id,
            company_id=project.company_id,
            changes={"created": created, "shared_with": shared},
            ip=ip,
        )
    page.refresh_from_db()
    return page

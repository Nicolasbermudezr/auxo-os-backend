"""Chat de AUXO (estructura tipo Slack): canales, canal de cada proyecto y mensajes directos.

Quién lee qué (se decide en `_access`, en cada consulta):
- Canal público: todo el personal (`chat.use`). Para escribir hay que unirse.
- Canal privado y mensaje directo: solo sus miembros. Sin excepción para Dirección (DM privados de verdad).
- Canal de proyecto: quien ve el proyecto (equipo asignado y Dirección). Cerrado el proyecto, solo lectura.
A quien no puede leer se le responde 404: no se revela que la conversación existe.

En vivo sin exponer el api: la web abre un flujo de eventos (SSE) con el navegador y, por dentro, pide al api
`changes(after=seq, wait=N)`. Si no hay nada nuevo, el api espera hasta N segundos un aviso de PostgreSQL
(LISTEN/NOTIFY, emitido al confirmar cada cambio) y responde apenas llega. Sin Redis.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import timedelta
from typing import Any
from uuid import UUID

from django.core.files.uploadedfile import UploadedFile
from django.db import IntegrityError, connection, connections, transaction
from django.db.models import Count, F, Max, OuterRef, Q, QuerySet, Subquery, Value
from django.db.models.functions import Coalesce, Greatest
from django.utils import timezone
from rest_framework import status

from auxo.access import policy
from auxo.access.models import RoleAssignment
from auxo.access.roles import ROLE_PERMISSIONS, Perm, Role
from auxo.audit import services as audit
from auxo.chat.models import (
    MAX_DIRECT_MEMBERS,
    REACTIONS,
    SEQUENCE,
    ChatAttachment,
    ChatMention,
    ChatMessage,
    ChatReaction,
    Conversation,
    ConversationMember,
)
from auxo.core import private_files as files
from auxo.core.errors import ConflictError, Forbidden, NotFound, ProblemError
from auxo.delivery.models import Project, Task
from auxo.delivery.services import project_members, project_resource, visible_projects
from auxo.events import services as events
from auxo.identity.models import User

K = Conversation.Kind

EDIT_WINDOW = timedelta(minutes=15)
MAX_FILES = 3
PAGE_SIZE = 50
THREAD_LIMIT = 500
PINS_LIMIT = 50
SEARCH_LIMIT = 50
MAX_CHANGES = 200
MAX_WAIT_SECONDS = 25
NOTIFY_CHANNEL = "auxo_chat"
TASK_REF = re.compile(r"\bT-(\d{1,6})\b")
CHANNEL_NAME = re.compile(r"[a-z0-9ñáéíóúü][a-z0-9ñáéíóúü_-]{0,79}")
C_LEVEL = frozenset({Role.CEO, Role.CTO})


class ChatRuleViolation(ProblemError):
    def __init__(self, detail: str) -> None:
        super().__init__(
            "chat-rule-violation", "Regla del chat incumplida", status.HTTP_422_UNPROCESSABLE_ENTITY, detail
        )


# --- Acceso --------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Access:
    conversation: Conversation
    member: bool
    can_post: bool
    can_manage: bool
    why_not: str


def _is_c_level(grants: list[policy.Grant]) -> bool:
    return any(g.role in C_LEVEL for g in grants)


def _access(actor: User, conversation_id: UUID, grants: list[policy.Grant] | None = None) -> Access:
    conv = Conversation.objects.select_related("project").filter(id=conversation_id).first()
    if conv is None:
        raise NotFound()
    grants = policy.active_grants(actor.id) if grants is None else grants
    archived = conv.archived_at is not None
    if conv.kind == K.PROJECT:
        project = conv.project
        if project is None or not policy.authorize(grants, Perm.PROJECT_VIEW, project_resource(project)):
            raise NotFound()
        closed = project.status == Project.Status.CLOSED
        why = "El proyecto está cerrado: su chat es de solo lectura." if closed else ""
        return Access(conv, True, not (archived or closed), False, why or ("Archivado." if archived else ""))
    member = ConversationMember.objects.filter(conversation=conv, user=actor).exists()
    if (conv.kind == K.DIRECT or conv.is_private) and not member:
        raise NotFound()
    can_manage = conv.kind == K.CHANNEL and (conv.created_by_id == actor.id or _is_c_level(grants))
    if archived:
        why = "El canal está archivado: es de solo lectura."
    elif not member:
        why = "Únete al canal para escribir."
    else:
        why = ""
    return Access(conv, member, member and not archived, can_manage and not archived, why)


def _readable(actor: User, grants: list[policy.Grant], *, include_public: bool) -> QuerySet[Conversation]:
    """Conversaciones que la persona puede leer (los canales públicos sin unirse, solo si se piden)."""
    joined = ConversationMember.objects.filter(user=actor).exclude(conversation__kind=K.PROJECT)
    projects = Conversation.objects.filter(kind=K.PROJECT, project__in=visible_projects(grants))
    q = Q(id__in=joined.values("conversation_id")) | Q(id__in=projects.values("id"))
    if include_public:
        q |= Q(kind=K.CHANNEL, is_private=False)
    return Conversation.objects.filter(q)


def chat_users(ids: set[UUID] | None = None) -> QuerySet[User]:
    """Personas activas con acceso al chat (algún rol vigente que incluya `chat.use`)."""
    roles = [r.value for r, perms in ROLE_PERMISSIONS.items() if Perm.CHAT_USE in perms]
    now = timezone.now()
    grants = RoleAssignment.objects.filter(role__in=roles, revoked_at__isnull=True).filter(
        Q(valid_until__isnull=True) | Q(valid_until__gt=now)
    )
    qs = User.objects.filter(status=User.Status.ACTIVE, id__in=grants.values("user_id"))
    return qs.filter(id__in=ids) if ids is not None else qs


def _people(ids: set[UUID], field: str) -> list[User]:
    users = list(chat_users(ids))
    if len(users) != len(ids):
        raise ChatRuleViolation(f"{field}: alguna persona no existe, no está activa o no usa el chat.")
    return users


# --- Secuencia y avisos --------------------------------------------------------------------------


def _next_seq() -> int:
    with connection.cursor() as cursor:
        cursor.execute("SELECT nextval(%s)", [SEQUENCE])
        row = cursor.fetchone()
    if row is None:
        raise RuntimeError("La secuencia del chat no respondió.")
    return int(row[0])


def _current_seq() -> int:
    with connection.cursor() as cursor:
        # Nombre de secuencia constante del módulo (no viene del usuario).
        cursor.execute(f"SELECT CASE WHEN is_called THEN last_value ELSE 0 END FROM {SEQUENCE}")  # noqa: S608
        row = cursor.fetchone()
    return int(row[0]) if row else 0


def _notify() -> None:
    """Aviso a quienes esperan cambios. PostgreSQL lo entrega al confirmar la transacción."""
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_notify(%s, '')", [NOTIFY_CHANNEL])


def _name(user: User) -> str:
    return user.display_name


def _person(user: User) -> dict[str, str]:
    return {"id": str(user.id), "name": _name(user)}


# --- Presentación --------------------------------------------------------------------------------


def _with_relations(qs: QuerySet[ChatMessage]) -> QuerySet[ChatMessage]:
    return qs.select_related("author", "conversation", "pinned_by").prefetch_related(
        "mentions__user", "attachments", "reactions__user"
    )


def serialize(messages: list[ChatMessage]) -> list[dict[str, Any]]:
    # T-12 solo se resuelve en canales de proyecto (el número de tarea es por proyecto).
    wanted: dict[UUID, set[int]] = {}
    for m in messages:
        project_id = m.conversation.project_id
        if project_id and not m.deleted_at:
            wanted.setdefault(project_id, set()).update(int(n) for n in TASK_REF.findall(m.body))
    tasks: dict[tuple[UUID, int], Task] = {}
    if any(wanted.values()):
        q = Q()
        for project_id, numbers in wanted.items():
            q |= Q(project_id=project_id, number__in=numbers)
        for t in Task.objects.filter(q).only("id", "number", "title", "project_id"):
            tasks[(t.project_id, t.number)] = t

    out = []
    for m in messages:
        deleted = m.deleted_at is not None
        project_id = m.conversation.project_id
        refs = (
            sorted({int(n) for n in TASK_REF.findall(m.body)} & {n for (p, n) in tasks if p == project_id})
            if project_id and not deleted
            else []
        )
        reactions: dict[str, list[User]] = {}
        for r in m.reactions.all():
            reactions.setdefault(r.emoji, []).append(r.user)
        out.append(
            {
                "id": str(m.id),
                "seq": m.seq,
                "conversation_id": str(m.conversation_id),
                "parent_id": str(m.parent_id) if m.parent_id else None,
                "author": _person(m.author),
                "body": "" if deleted else m.body,
                "created_at": m.created_at.isoformat(),
                "edited_at": m.edited_at.isoformat() if m.edited_at else None,
                "deleted": deleted,
                "editable_until": (m.created_at + EDIT_WINDOW).isoformat(),
                "reply_count": m.reply_count,
                "last_reply_at": m.last_reply_at.isoformat() if m.last_reply_at else None,
                "pinned": m.pinned_at is not None,
                "pinned_by": _name(m.pinned_by) if m.pinned_by else None,
                "mentions": [] if deleted else [_person(x.user) for x in m.mentions.all()],
                "attachments": []
                if deleted
                else [
                    {"id": str(a.id), "name": a.name, "content_type": a.content_type, "size": a.size}
                    for a in m.attachments.all()
                ],
                "reactions": [
                    {
                        "emoji": e,
                        "user_ids": [str(u.id) for u in reactions[e]],
                        "names": [_name(u) for u in reactions[e]],
                    }
                    for e in REACTIONS
                    if e in reactions and not deleted
                ],
                "task_refs": [
                    {
                        "number": n,
                        "id": str(tasks[(project_id, n)].id),
                        "title": tasks[(project_id, n)].title,
                        "project_id": str(project_id),
                    }
                    for n in refs
                    if project_id
                ],
            }
        )
    return out


def message_out(message_id: UUID) -> dict[str, Any]:
    return serialize([_with_relations(ChatMessage.objects.filter(id=message_id)).get()])[0]


def _titles(convs: list[Conversation], actor: User) -> dict[UUID, str]:
    direct_ids = [c.id for c in convs if c.kind == K.DIRECT]
    others: dict[UUID, list[str]] = {}
    rows = (
        ConversationMember.objects.filter(conversation_id__in=direct_ids)
        .exclude(user=actor)
        .select_related("user")
        .order_by("user__full_name")
    )
    for m in rows:
        others.setdefault(m.conversation_id, []).append(_name(m.user))
    titles = {}
    for c in convs:
        if c.kind == K.CHANNEL:
            titles[c.id] = c.name
        elif c.kind == K.PROJECT and c.project is not None:
            titles[c.id] = f"{c.project.code} · {c.project.name}"
        else:
            titles[c.id] = ", ".join(others.get(c.id, [])) or f"{_name(actor)} (tú)"
    return titles


def _head(conv: Conversation, title: str) -> dict[str, Any]:
    return {
        "id": str(conv.id),
        "kind": conv.kind,
        "title": title,
        "name": conv.name,
        "topic": conv.topic,
        "is_private": conv.is_private or conv.kind != K.CHANNEL,
        "archived": conv.archived_at is not None,
        "project": {"id": str(conv.project.id), "code": conv.project.code, "name": conv.project.name}
        if conv.project
        else None,
        "last_message_at": conv.last_message_at.isoformat() if conv.last_message_at else None,
    }


def _participants(conv: Conversation) -> list[User]:
    if conv.kind == K.PROJECT and conv.project is not None:
        return list(project_members(conv.project, Perm.PROJECT_VIEW))
    return [m.user for m in conv.members.select_related("user").order_by("user__full_name")]


# --- Barra lateral, detalle y mensajes -----------------------------------------------------------


def _ensure_project_conversations(projects: QuerySet[Project]) -> None:
    taken = Conversation.objects.filter(kind=K.PROJECT, project__isnull=False).values("project_id")
    missing = projects.exclude(id__in=taken).only("id")
    Conversation.objects.bulk_create([Conversation(kind=K.PROJECT, project=p) for p in missing], ignore_conflicts=True)


def _unread_count(actor: User) -> Coalesce:
    """Mensajes de primer nivel de otras personas después de la última lectura (las respuestas en hilo no cuentan)."""
    pending = (
        ChatMessage.objects.filter(
            conversation_id=OuterRef("conversation_id"),
            parent__isnull=True,
            deleted_at__isnull=True,
            created_at__gt=OuterRef("last_read_at"),
        )
        .exclude(author_id=actor.id)
        .order_by()
        .values("conversation_id")
        .annotate(n=Count("id"))
        .values("n")[:1]
    )
    return Coalesce(Subquery(pending), Value(0))


def _member_rows(actor: User, grants: list[policy.Grant]) -> QuerySet[ConversationMember]:
    readable = _readable(actor, grants, include_public=False)
    return ConversationMember.objects.filter(
        user=actor, conversation__in=readable, conversation__archived_at__isnull=True
    ).annotate(unread=_unread_count(actor))


def sidebar(*, actor: User) -> dict[str, Any]:
    """Canales a los que pertenece, canales de sus proyectos activos y mensajes directos, con lo no leído."""
    cursor = _current_seq()
    grants = policy.active_grants(actor.id)
    projects = visible_projects(grants).exclude(status=Project.Status.CLOSED)
    _ensure_project_conversations(projects)
    project_convs = list(Conversation.objects.filter(kind=K.PROJECT, project__in=projects).values_list("id", flat=True))
    now = timezone.now()
    ConversationMember.objects.bulk_create(
        [ConversationMember(conversation_id=c, user=actor, last_read_at=now) for c in project_convs],
        ignore_conflicts=True,  # Primera vez: se empieza «al día», no con todo el historial sin leer.
    )
    rows = list(
        _member_rows(actor, grants)
        .filter(Q(conversation__kind__in=[K.CHANNEL, K.DIRECT]) | Q(conversation_id__in=project_convs))
        .select_related("conversation", "conversation__project")
    )
    pending_mentions = (
        ChatMention.objects.filter(
            user=actor, read_at__isnull=True, conversation_id__in=[r.conversation_id for r in rows]
        )
        .values("conversation_id")
        .annotate(n=Count("id"))
    )
    mentions: dict[UUID, int] = {r["conversation_id"]: r["n"] for r in pending_mentions}
    convs = [r.conversation for r in rows]
    titles = _titles(convs, actor)
    direct_people: dict[UUID, list[dict[str, str]]] = {}
    for m in (
        ConversationMember.objects.filter(conversation_id__in=[c.id for c in convs if c.kind == K.DIRECT])
        .exclude(user=actor)
        .select_related("user")
    ):
        direct_people.setdefault(m.conversation_id, []).append(_person(m.user))

    def item(r: ConversationMember) -> dict[str, Any]:
        c = r.conversation
        return {
            **_head(c, titles[c.id]),
            "unread": int(getattr(r, "unread", 0)),  # Anotado en _member_rows.
            "mentions": mentions.get(c.id, 0),
            "people": direct_people.get(c.id, []),
        }

    channels = sorted((item(r) for r in rows if r.conversation.kind == K.CHANNEL), key=lambda x: x["title"])
    project_items = sorted((item(r) for r in rows if r.conversation.kind == K.PROJECT), key=lambda x: x["title"])
    directs = sorted(
        (item(r) for r in rows if r.conversation.kind == K.DIRECT),
        key=lambda x: x["last_message_at"] or "",
        reverse=True,
    )
    return {"channels": channels, "projects": project_items, "directs": directs, "cursor": cursor}


def summary(*, actor: User) -> dict[str, int]:
    """Para el menú: menciones sin leer y mensajes directos sin leer."""
    grants = policy.active_grants(actor.id)
    rows = _member_rows(actor, grants).filter(conversation__kind=K.DIRECT)
    readable = _readable(actor, grants, include_public=True).values("id")
    mentions = ChatMention.objects.filter(user=actor, read_at__isnull=True, conversation_id__in=readable).count()
    directs = sum(int(getattr(r, "unread", 0)) for r in rows)  # Anotado en _member_rows.
    return {"mentions": mentions, "direct_unread": directs, "total": mentions + directs}


def conversation_detail(*, actor: User, conversation_id: UUID) -> dict[str, Any]:
    acc = _access(actor, conversation_id)
    conv = acc.conversation
    archived = conv.archived_at is not None
    return {
        **_head(conv, _titles([conv], actor)[conv.id]),
        "is_member": acc.member,
        "can_post": acc.can_post,
        "why_not": acc.why_not,
        "can_join": conv.kind == K.CHANNEL and not conv.is_private and not acc.member and not archived,
        "can_leave": conv.kind == K.CHANNEL and acc.member,
        "can_manage": acc.can_manage,
        "can_invite": conv.kind == K.CHANNEL and acc.member and not archived,
        "participants": [_person(u) for u in _participants(conv)],
        "pinned_count": ChatMessage.objects.filter(conversation=conv, pinned_at__isnull=False).count(),
    }


def conversation_messages(*, actor: User, conversation_id: UUID, before: UUID | None = None) -> dict[str, Any]:
    """Últimos mensajes de primer nivel (o los anteriores a `before`), en orden cronológico."""
    cursor = _current_seq()  # Antes de consultar: lo que llegue después lo trae el flujo en vivo.
    conv = _access(actor, conversation_id).conversation
    qs = ChatMessage.objects.filter(conversation=conv, parent__isnull=True)
    if before is not None:
        qs = qs.filter(id__lt=before)  # ids UUIDv7: ordenados por tiempo.
    page = list(_with_relations(qs).order_by("-id")[: PAGE_SIZE + 1])
    has_more = len(page) > PAGE_SIZE
    return {"messages": serialize(page[:PAGE_SIZE][::-1]), "has_more": has_more, "cursor": cursor}


def thread(*, actor: User, message_id: UUID) -> dict[str, Any]:
    message = ChatMessage.objects.filter(id=message_id).first()
    if message is None:
        raise NotFound()
    root = message.parent if message.parent_id else message
    if root is None:
        raise NotFound()
    acc = _access(actor, root.conversation_id)
    replies = list(_with_relations(ChatMessage.objects.filter(parent=root)).order_by("id")[:THREAD_LIMIT])
    return {
        "root": message_out(root.id),
        "replies": serialize(replies),
        "can_post": acc.can_post and root.deleted_at is None,
    }


def pinned(*, actor: User, conversation_id: UUID) -> list[dict[str, Any]]:
    conv = _access(actor, conversation_id).conversation
    qs = ChatMessage.objects.filter(conversation=conv, pinned_at__isnull=False, deleted_at__isnull=True)
    return serialize(list(_with_relations(qs).order_by("-pinned_at")[:PINS_LIMIT]))


def project_conversation(*, actor: User, project_id: UUID) -> Conversation:
    project = Project.objects.filter(id=project_id).first()
    if project is None or not policy.authorize(
        policy.active_grants(actor.id), Perm.PROJECT_VIEW, project_resource(project)
    ):
        raise NotFound()
    _ensure_project_conversations(Project.objects.filter(id=project.id))
    return Conversation.objects.get(kind=K.PROJECT, project=project)


def search(*, actor: User, query: str) -> dict[str, Any]:
    text = query.strip()
    if len(text) < 2:
        raise ChatRuleViolation("q: escribe al menos 2 caracteres.")
    grants = policy.active_grants(actor.id)
    readable = _readable(actor, grants, include_public=True).values("id")
    qs = ChatMessage.objects.filter(conversation_id__in=readable, deleted_at__isnull=True, body__icontains=text[:100])
    rows = list(_with_relations(qs).order_by("-id")[:SEARCH_LIMIT])
    convs = list({m.conversation_id: m.conversation for m in rows}.values())
    for c in convs:  # `project` para el título de los canales de proyecto.
        if c.project_id:
            c.project = Project.objects.only("id", "code", "name").get(id=c.project_id)
    titles = _titles(convs, actor)
    return {
        "results": serialize(rows),
        "conversations": {str(c.id): {"title": titles[c.id], "kind": c.kind} for c in convs},
    }


def attachment(*, actor: User, attachment_id: UUID) -> ChatAttachment:
    item = ChatAttachment.objects.select_related("message").filter(id=attachment_id).first()
    if item is None or item.message.deleted_at is not None:
        raise NotFound()
    _access(actor, item.message.conversation_id)
    return item


def mark_read(*, actor: User, conversation_id: UUID) -> None:
    acc = _access(actor, conversation_id)
    now = timezone.now()
    if acc.conversation.kind == K.PROJECT:
        ConversationMember.objects.update_or_create(
            conversation=acc.conversation, user=actor, defaults={"last_read_at": now}
        )
    elif acc.member:
        ConversationMember.objects.filter(conversation=acc.conversation, user=actor).update(last_read_at=now)
    ChatMention.objects.filter(user=actor, conversation=acc.conversation, read_at__isnull=True).update(read_at=now)


# --- En vivo -------------------------------------------------------------------------------------


def _collect(actor: User, grants: list[policy.Grant], after: int) -> dict[str, Any] | None:
    readable = _readable(actor, grants, include_public=True)
    rows = list(
        _with_relations(ChatMessage.objects.filter(conversation_id__in=readable.values("id"), seq__gt=after)).order_by(
            "seq"
        )[:MAX_CHANGES]
    )
    member_seq = ConversationMember.objects.filter(user=actor, seq__gt=after).aggregate(m=Max("seq"))["m"]
    conv_seq = readable.filter(seq__gt=after).aggregate(m=Max("seq"))["m"]
    if not rows and not member_seq and not conv_seq:
        return None
    if len(rows) == MAX_CHANGES:
        cursor = rows[-1].seq
    else:
        cursor = max(after, rows[-1].seq if rows else 0, member_seq or 0, conv_seq or 0)
    return {"messages": serialize(rows), "cursor": cursor, "refresh": bool(member_seq or conv_seq)}


def _wait_for_notify(seconds: int, ready: Any) -> None:
    """Espera (máx. `seconds`) un aviso del chat en una conexión propia. Escucha ANTES de volver a consultar para
    no perder un aviso que llegue entre la consulta y la espera."""
    wrapper = connections.create_connection("default")
    try:
        wrapper.ensure_connection()
        raw = wrapper.connection
        raw.execute(f'LISTEN "{NOTIFY_CHANNEL}"')  # Nombre constante: sin inyección.
        if ready():
            return
        for _ in raw.notifies(timeout=seconds, stop_after=1):
            break
    finally:
        wrapper.close()


def changes(*, actor: User, after: int, wait: int = 0) -> dict[str, Any]:
    """Todo lo que cambió después de `after` en las conversaciones que la persona lee. Con `wait`, espera.
    `refresh` indica que cambió la barra lateral (la sumaron a un canal, se archivó uno, etc.)."""
    grants = policy.active_grants(actor.id)
    data = _collect(actor, grants, after)
    if data is None and wait > 0:
        _wait_for_notify(min(wait, MAX_WAIT_SECONDS), lambda: _collect(actor, grants, after) is not None)
        data = _collect(actor, grants, after)
    return data or {"messages": [], "cursor": after, "refresh": False}


# --- Mensajes ------------------------------------------------------------------------------------


def _mentions(conv: Conversation, actor: User, mention_ids: list[UUID]) -> list[User]:
    if not mention_ids:
        return []
    members = {u.id: u for u in _participants(conv)}
    chosen = []
    for user_id in dict.fromkeys(mention_ids):
        if user_id not in members:
            raise ChatRuleViolation("mention_ids: solo se menciona a quienes participan en la conversación.")
        if user_id != actor.id:
            chosen.append(members[user_id])
    return chosen


def _company_id(conv: Conversation) -> UUID | None:
    return conv.project.company_id if conv.project is not None else None


def post_message(
    *,
    actor: User,
    conversation_id: UUID,
    body: str,
    mention_ids: list[UUID] | None = None,
    uploads: list[UploadedFile] | None = None,
    parent_id: UUID | None = None,
    ip: str | None = None,
) -> ChatMessage:
    acc = _access(actor, conversation_id)
    if not acc.can_post:
        raise ChatRuleViolation(acc.why_not or "No puedes escribir en esta conversación.")
    conv = acc.conversation
    parent = None
    if parent_id is not None:
        parent = ChatMessage.objects.filter(id=parent_id, conversation=conv).first()
        if parent is None:
            raise NotFound()
        if parent.parent_id is not None:  # Responder a una respuesta = responder en el mismo hilo.
            parent = ChatMessage.objects.get(id=parent.parent_id)
        if parent.deleted_at is not None:
            raise ChatRuleViolation("El mensaje fue eliminado: ya no admite respuestas.")
    body = body.strip()
    uploads = uploads or []
    if not body and not uploads:
        raise ChatRuleViolation("body: escribe un mensaje o adjunta un archivo.")
    if len(uploads) > MAX_FILES:
        raise ChatRuleViolation(f"files: máximo {MAX_FILES} archivos por mensaje.")
    mentioned = _mentions(conv, actor, mention_ids or [])

    stored: list[files.StoredEvidence] = []
    try:
        for upload in uploads:
            try:
                stored.append(files.save(upload, actor.id, prefix="chat"))
            except files.InvalidEvidence as exc:
                raise ChatRuleViolation(f"files: {exc}") from exc
        with transaction.atomic():
            message = ChatMessage.objects.create(
                conversation=conv, author=actor, parent=parent, body=body, seq=_next_seq()
            )
            ChatMention.objects.bulk_create(
                [ChatMention(message=message, user=u, conversation=conv) for u in mentioned]
            )
            ChatAttachment.objects.bulk_create(
                [
                    ChatAttachment(
                        message=message,
                        key=s.key,
                        name=s.name,
                        content_type=s.content_type,
                        size=s.size,
                        sha256=s.sha256,
                    )
                    for s in stored
                ]
            )
            if parent is not None:
                ChatMessage.objects.filter(id=parent.id).update(
                    reply_count=F("reply_count") + 1, last_reply_at=message.created_at, seq=_next_seq()
                )
            else:
                Conversation.objects.filter(id=conv.id).update(last_message_at=message.created_at)
            ConversationMember.objects.filter(conversation=conv, user=actor).update(last_read_at=message.created_at)
            _notify()
            events.publish(
                "chat.message_posted",
                "chat_conversation",
                conv.id,
                {"message_id": str(message.id), "kind": conv.kind, "mentions": [str(u.id) for u in mentioned]},
            )
    except Exception:
        for s in stored:
            files.delete(s.key)  # Sin mensaje confirmado no quedan archivos huérfanos.
        raise
    return message


def _own_editable(actor: User, message_id: UUID) -> tuple[ChatMessage, Access]:
    message = ChatMessage.objects.select_for_update().filter(id=message_id).first()
    if message is None:
        raise NotFound()
    acc = _access(actor, message.conversation_id)
    if message.author_id != actor.id:
        raise Forbidden("Solo quien escribió el mensaje puede editarlo o borrarlo.")
    if message.deleted_at is not None:
        raise ChatRuleViolation("El mensaje ya fue eliminado.")
    if acc.conversation.archived_at is not None:
        raise ChatRuleViolation("La conversación está archivada: es de solo lectura.")
    if timezone.now() > message.created_at + EDIT_WINDOW:
        raise ChatRuleViolation("Solo se edita o borra un mensaje durante los primeros 15 minutos.")
    return message, acc


def _audit_message(
    action: str, actor: User, message: ChatMessage, conv: Conversation, ip: str | None, **extra: Any
) -> None:
    """Auditoría sin contenido: quién, cuándo y en qué conversación (los directos son privados)."""
    audit.record(
        action,
        actor_id=actor.id,
        entity_type="chat_message",
        entity_id=message.id,
        company_id=_company_id(conv),
        changes={"conversation_id": str(conv.id), "kind": conv.kind, **extra},
        ip=ip,
    )


def edit_message(
    *, actor: User, message_id: UUID, body: str, mention_ids: list[UUID] | None = None, ip: str | None = None
) -> ChatMessage:
    body = body.strip()
    with transaction.atomic():
        message, acc = _own_editable(actor, message_id)
        conv = acc.conversation
        if not body and not message.attachments.exists():
            raise ChatRuleViolation("body: el mensaje no puede quedar vacío; si quieres, bórralo.")
        mentioned = {u.id: u for u in _mentions(conv, actor, mention_ids or [])}
        message.mentions.exclude(user_id__in=mentioned).delete()
        existing = set(message.mentions.values_list("user_id", flat=True))
        ChatMention.objects.bulk_create(
            [
                ChatMention(message=message, user=u, conversation=conv)
                for uid, u in mentioned.items()
                if uid not in existing
            ]
        )
        message.body = body
        message.edited_at = timezone.now()
        message.seq = _next_seq()
        message.save(update_fields=["body", "edited_at", "seq", "updated_at"])
        _audit_message("chat.message.edited", actor, message, conv, ip)
        _notify()
    return message


def delete_message(*, actor: User, message_id: UUID, ip: str | None = None) -> None:
    with transaction.atomic():
        message, acc = _own_editable(actor, message_id)
        keys = list(message.attachments.values_list("key", flat=True))
        message.attachments.all().delete()
        message.mentions.all().delete()
        message.reactions.all().delete()
        message.body = ""
        message.deleted_at = timezone.now()
        message.pinned_at = None
        message.pinned_by = None
        message.seq = _next_seq()
        message.save(update_fields=["body", "deleted_at", "pinned_at", "pinned_by", "seq", "updated_at"])
        if message.parent_id:
            ChatMessage.objects.filter(id=message.parent_id).update(
                reply_count=Greatest(F("reply_count") - 1, 0), seq=_next_seq()
            )
        _audit_message("chat.message.deleted", actor, message, acc.conversation, ip, attachments=len(keys))
        _notify()
        transaction.on_commit(lambda: _delete_files(keys))


def _delete_files(keys: list[str]) -> None:
    for key in keys:
        files.delete(key)


def _writable_message(actor: User, message_id: UUID) -> ChatMessage:
    message = ChatMessage.objects.select_for_update().filter(id=message_id).first()
    if message is None:
        raise NotFound()
    acc = _access(actor, message.conversation_id)
    if not acc.can_post:
        raise ChatRuleViolation(acc.why_not or "No puedes participar en esta conversación.")
    if message.deleted_at is not None:
        raise ChatRuleViolation("El mensaje fue eliminado.")
    return message


def set_pinned(*, actor: User, message_id: UUID, pinned: bool) -> ChatMessage:
    """Fijar o desfijar: cualquier participante (como en Slack)."""
    with transaction.atomic():
        message = _writable_message(actor, message_id)
        message.pinned_at = timezone.now() if pinned else None
        message.pinned_by = actor if pinned else None
        message.seq = _next_seq()
        message.save(update_fields=["pinned_at", "pinned_by", "seq", "updated_at"])
        _notify()
    return message


def toggle_reaction(*, actor: User, message_id: UUID, emoji: str) -> ChatMessage:
    if emoji not in REACTIONS:
        raise ChatRuleViolation("emoji: reacción no disponible.")
    with transaction.atomic():
        message = _writable_message(actor, message_id)
        removed, _ = ChatReaction.objects.filter(message=message, user=actor, emoji=emoji).delete()
        if not removed:
            ChatReaction.objects.create(message=message, user=actor, emoji=emoji)
        message.seq = _next_seq()
        message.save(update_fields=["seq", "updated_at"])
        _notify()
    return message


# --- Canales y directos --------------------------------------------------------------------------


def _channel_name(raw: str) -> str:
    name = re.sub(r"\s+", "-", raw.strip().lstrip("#").lower())
    if not CHANNEL_NAME.fullmatch(name):
        raise ChatRuleViolation(
            "name: usa minúsculas, números, guiones o guion bajo (sin espacios), máximo 80 caracteres."
        )
    return name


def _audit_conversation(action: str, actor: User, conv: Conversation, ip: str | None, **changes: Any) -> None:
    audit.record(
        action,
        actor_id=actor.id,
        entity_type="chat_conversation",
        entity_id=conv.id,
        company_id=_company_id(conv),
        changes={"kind": conv.kind, **changes},
        ip=ip,
    )


def _add_members(conv: Conversation, users: list[User], seq: int, read_at: Any) -> list[User]:
    existing = set(ConversationMember.objects.filter(conversation=conv).values_list("user_id", flat=True))
    new = [u for u in users if u.id not in existing]
    ConversationMember.objects.bulk_create(
        [ConversationMember(conversation=conv, user=u, last_read_at=read_at, seq=seq) for u in new],
        ignore_conflicts=True,
    )
    return new


def create_channel(
    *,
    actor: User,
    name: str,
    topic: str = "",
    is_private: bool = False,
    member_ids: list[UUID] | None = None,
    ip: str | None = None,
) -> Conversation:
    clean = _channel_name(name)
    users = _people({actor.id, *(member_ids or [])}, "member_ids")
    with transaction.atomic():
        if Conversation.objects.filter(kind=K.CHANNEL, name__iexact=clean).exists():
            raise ConflictError(f"Ya existe un canal #{clean}.")
        try:
            with transaction.atomic():
                conv = Conversation.objects.create(
                    kind=K.CHANNEL,
                    name=clean,
                    topic=topic.strip(),
                    is_private=is_private,
                    created_by=actor,
                    seq=_next_seq(),
                )
        except IntegrityError as exc:
            raise ConflictError(f"Ya existe un canal #{clean}.") from exc
        _add_members(conv, users, _next_seq(), timezone.now())
        _audit_conversation(
            "chat.channel.created", actor, conv, ip, name=clean, is_private=is_private, members=len(users)
        )
        _notify()
    return conv


def update_channel(
    *, actor: User, conversation_id: UUID, name: str | None = None, topic: str | None = None, ip: str | None = None
) -> Conversation:
    with transaction.atomic():
        acc = _access(actor, conversation_id)
        conv = acc.conversation
        if conv.kind != K.CHANNEL:
            raise ChatRuleViolation("Solo los canales tienen nombre y tema editables.")
        if conv.archived_at is not None:
            raise ChatRuleViolation("El canal está archivado.")
        changes: dict[str, Any] = {}
        if name is not None:
            if not acc.can_manage:
                raise Forbidden("Solo quien creó el canal o Dirección lo renombra.")
            clean = _channel_name(name)
            if Conversation.objects.filter(kind=K.CHANNEL, name__iexact=clean).exclude(id=conv.id).exists():
                raise ConflictError(f"Ya existe un canal #{clean}.")
            changes["name"] = {"from": conv.name, "to": clean}
            conv.name = clean
        if topic is not None:
            if not acc.member:
                raise Forbidden("Únete al canal para cambiar su tema.")
            conv.topic = topic.strip()
            changes["topic"] = True
        conv.seq = _next_seq()
        conv.save(update_fields=["name", "topic", "seq", "updated_at"])
        _audit_conversation("chat.channel.updated", actor, conv, ip, **changes)
        _notify()
    return conv


def archive_channel(*, actor: User, conversation_id: UUID, ip: str | None = None) -> None:
    with transaction.atomic():
        acc = _access(actor, conversation_id)
        if acc.conversation.kind != K.CHANNEL:
            raise ChatRuleViolation("Solo se archivan canales.")
        if not acc.can_manage:
            raise Forbidden("Solo quien creó el canal o Dirección lo archiva.")
        conv = acc.conversation
        conv.archived_at = timezone.now()
        conv.seq = _next_seq()
        conv.save(update_fields=["archived_at", "seq", "updated_at"])
        _audit_conversation("chat.channel.archived", actor, conv, ip, name=conv.name)
        _notify()


def join_channel(*, actor: User, conversation_id: UUID, ip: str | None = None) -> None:
    with transaction.atomic():
        acc = _access(actor, conversation_id)
        conv = acc.conversation
        if conv.kind != K.CHANNEL or conv.is_private or conv.archived_at is not None:
            raise ChatRuleViolation("Solo te unes por tu cuenta a canales públicos activos.")
        if acc.member:
            return
        _add_members(conv, [actor], _next_seq(), timezone.now())
        _notify()


def leave_channel(*, actor: User, conversation_id: UUID, ip: str | None = None) -> None:
    with transaction.atomic():
        acc = _access(actor, conversation_id)
        conv = acc.conversation
        if conv.kind != K.CHANNEL or not acc.member:
            raise ChatRuleViolation("Solo se sale de canales a los que perteneces.")
        ConversationMember.objects.filter(conversation=conv, user=actor).delete()
        if conv.is_private:
            _audit_conversation("chat.channel.member_left", actor, conv, ip)


def add_channel_members(
    *, actor: User, conversation_id: UUID, user_ids: list[UUID], ip: str | None = None
) -> list[User]:
    """Cualquier miembro suma personas (también en canales privados, como en Slack)."""
    if not user_ids:
        raise ChatRuleViolation("user_ids: elige al menos una persona.")
    users = _people(set(user_ids), "user_ids")
    with transaction.atomic():
        acc = _access(actor, conversation_id)
        conv = acc.conversation
        if conv.kind != K.CHANNEL or not acc.member or conv.archived_at is not None:
            raise ChatRuleViolation("Solo los miembros de un canal activo suman personas.")
        added = _add_members(conv, users, _next_seq(), timezone.now())
        if added:
            _audit_conversation("chat.channel.members_added", actor, conv, ip, user_ids=[str(u.id) for u in added])
            _notify()
    return added


def open_direct(*, actor: User, user_ids: list[UUID], ip: str | None = None) -> Conversation:
    """Abre (o retoma) el directo con esas personas: 1 a 1, grupo de hasta 8, o notas para uno mismo."""
    ids = {actor.id, *user_ids}
    if len(ids) > MAX_DIRECT_MEMBERS:
        raise ChatRuleViolation(f"user_ids: máximo {MAX_DIRECT_MEMBERS} personas en un mensaje directo.")
    users = _people(ids, "user_ids")
    key = ",".join(sorted(str(i) for i in ids))
    existing = Conversation.objects.filter(kind=K.DIRECT, direct_key=key).first()
    if existing is not None:
        return existing
    try:
        with transaction.atomic():
            conv = Conversation.objects.create(kind=K.DIRECT, direct_key=key, created_by=actor, is_private=True)
            _add_members(conv, users, _next_seq(), timezone.now())
            _audit_conversation("chat.direct.opened", actor, conv, ip, members=len(users))
            _notify()
    except IntegrityError:
        return Conversation.objects.get(kind=K.DIRECT, direct_key=key)  # Otra persona la abrió al mismo tiempo.
    return conv


def browse_channels(*, actor: User) -> list[dict[str, Any]]:
    """Canales públicos activos, con cuántos miembros tienen y si la persona ya está."""
    joined = set(ConversationMember.objects.filter(user=actor).values_list("conversation_id", flat=True))
    rows = (
        Conversation.objects.filter(kind=K.CHANNEL, is_private=False, archived_at__isnull=True)
        .annotate(n=Count("members"))
        .order_by("name")
    )
    return [{**_head(c, c.name), "members": c.n, "joined": c.id in joined} for c in rows]

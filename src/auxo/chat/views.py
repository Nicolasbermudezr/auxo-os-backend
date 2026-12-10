"""Chat (canales, proyectos y directos). Todas las vistas exigen `chat.use`; los servicios autorizan contra la
conversación concreta en cada consulta (404 si no la puede leer)."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from django.conf import settings
from django.http import FileResponse
from rest_framework import status
from rest_framework.exceptions import ValidationError
from rest_framework.parsers import JSONParser, MultiPartParser
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from auxo.access.permissions import require
from auxo.access.roles import Perm
from auxo.chat import services
from auxo.chat.serializers import (
    ChannelEditIn,
    ChannelIn,
    DirectIn,
    MessageEditIn,
    MessageIn,
    PeopleIn,
    ReactionIn,
)
from auxo.core import private_files as files
from auxo.core.http import client_ip
from auxo.core.throttling import ChatChangesThrottle, ChatSearchThrottle, UserThrottle, concurrency_slot
from auxo.identity.authentication import request_user

_CHAT = require(Perm.CHAT_USE, any_scope=True)


def _int_param(request: Request, name: str, default: int | None = None) -> int | None:
    raw = request.query_params.get(name)
    if raw is None or raw == "":
        return default
    try:
        value = int(raw)
    except ValueError as exc:
        raise ValidationError({name: "Número inválido."}) from exc
    if value < 0:
        raise ValidationError({name: "Número inválido."})
    return value


def _uuid_param(request: Request, name: str) -> UUID | None:
    raw = request.query_params.get(name)
    if not raw:
        return None
    try:
        return UUID(raw)
    except ValueError as exc:
        raise ValidationError({name: "Identificador inválido."}) from exc


def _valid(serializer_class: Any, data: Any) -> dict[str, Any]:
    serializer = serializer_class(data=data)
    serializer.is_valid(raise_exception=True)
    return dict(serializer.validated_data)


def _conversation(request: Request, conversation_id: UUID, code: int = status.HTTP_200_OK) -> Response:
    detail = services.conversation_detail(actor=request_user(request), conversation_id=conversation_id)
    return Response(detail, status=code)


class SidebarView(APIView):
    permission_classes = [_CHAT]

    def get(self, request: Request) -> Response:
        return Response(services.sidebar(actor=request_user(request)))


class SummaryView(APIView):
    permission_classes = [_CHAT]

    def get(self, request: Request) -> Response:
        return Response(services.summary(actor=request_user(request)))


class PeopleView(APIView):
    """Directorio para iniciar directos o sumar personas a un canal (solo nombres)."""

    permission_classes = [_CHAT]

    def get(self, request: Request) -> Response:
        people = services.chat_users().order_by("full_name", "email")
        return Response([{"id": str(u.id), "name": u.display_name} for u in people])


class ChangesView(APIView):
    """Cambios después de `after`, esperando hasta `wait` segundos si no hay nada (flujo en vivo de la web)."""

    permission_classes = [_CHAT]
    throttle_classes = [UserThrottle, ChatChangesThrottle]

    def get(self, request: Request) -> Response:
        actor = request_user(request)
        after = _int_param(request, "after", 0) or 0
        wait = min(_int_param(request, "wait", 0) or 0, services.MAX_WAIT_SECONDS)
        # Cada espera ocupa una conexión PostgreSQL: con demasiadas simultáneas se responde ya, sin esperar
        # (el cliente simplemente vuelve a consultar).
        with concurrency_slot(
            "chat_changes",
            str(actor.id),
            limit=settings.AUXO_CHAT_MAX_CONCURRENT_POLLS,
            ttl=services.MAX_WAIT_SECONDS + 10,
        ) as has_slot:
            return Response(services.changes(actor=actor, after=after, wait=wait if has_slot else 0))


class SearchView(APIView):
    permission_classes = [_CHAT]
    throttle_classes = [UserThrottle, ChatSearchThrottle]

    def get(self, request: Request) -> Response:
        return Response(services.search(actor=request_user(request), query=request.query_params.get("q", "")))


class ChannelsView(APIView):
    permission_classes = [_CHAT]

    def get(self, request: Request) -> Response:
        return Response(services.browse_channels(actor=request_user(request)))

    def post(self, request: Request) -> Response:
        data = _valid(ChannelIn, request.data)
        conv = services.create_channel(actor=request_user(request), **data, ip=client_ip(request))
        return _conversation(request, conv.id, status.HTTP_201_CREATED)


class DirectsView(APIView):
    permission_classes = [_CHAT]

    def post(self, request: Request) -> Response:
        data = _valid(DirectIn, request.data)
        conv = services.open_direct(actor=request_user(request), user_ids=data["user_ids"], ip=client_ip(request))
        return _conversation(request, conv.id)


class ProjectConversationView(APIView):
    permission_classes = [_CHAT]

    def get(self, request: Request, project_id: UUID) -> Response:
        conv = services.project_conversation(actor=request_user(request), project_id=project_id)
        return _conversation(request, conv.id)


class ConversationView(APIView):
    permission_classes = [_CHAT]

    def get(self, request: Request, conversation_id: UUID) -> Response:
        return _conversation(request, conversation_id)

    def patch(self, request: Request, conversation_id: UUID) -> Response:
        data = _valid(ChannelEditIn, request.data)
        services.update_channel(
            actor=request_user(request), conversation_id=conversation_id, **data, ip=client_ip(request)
        )
        return _conversation(request, conversation_id)


class ConversationActionView(APIView):
    """POST …/join, …/leave, …/archive, …/read y …/members."""

    permission_classes = [_CHAT]
    action = ""

    def post(self, request: Request, conversation_id: UUID) -> Response:
        actor = request_user(request)
        ip = client_ip(request)
        if self.action == "join":
            services.join_channel(actor=actor, conversation_id=conversation_id, ip=ip)
        elif self.action == "leave":
            services.leave_channel(actor=actor, conversation_id=conversation_id, ip=ip)
            return Response(status=status.HTTP_204_NO_CONTENT)
        elif self.action == "archive":
            services.archive_channel(actor=actor, conversation_id=conversation_id, ip=ip)
        elif self.action == "read":
            services.mark_read(actor=actor, conversation_id=conversation_id)
            return Response(status=status.HTTP_204_NO_CONTENT)
        elif self.action == "members":
            data = _valid(PeopleIn, request.data)
            services.add_channel_members(actor=actor, conversation_id=conversation_id, user_ids=data["user_ids"], ip=ip)
        return _conversation(request, conversation_id)


class MessagesView(APIView):
    """GET: últimos mensajes de primer nivel (o anteriores a `before`). POST: enviar (o responder en hilo)."""

    permission_classes = [_CHAT]
    parser_classes = [JSONParser, MultiPartParser]

    def get(self, request: Request, conversation_id: UUID) -> Response:
        return Response(
            services.conversation_messages(
                actor=request_user(request), conversation_id=conversation_id, before=_uuid_param(request, "before")
            )
        )

    def post(self, request: Request, conversation_id: UUID) -> Response:
        payload = {
            "body": request.data.get("body", ""),
            "mention_ids": request.data.getlist("mention_ids")
            if hasattr(request.data, "getlist")
            else request.data.get("mention_ids", []),
            "files": request.FILES.getlist("files") if request.FILES else [],
            "parent_id": request.data.get("parent_id") or None,
        }
        data = _valid(MessageIn, payload)
        message = services.post_message(
            actor=request_user(request),
            conversation_id=conversation_id,
            body=data["body"],
            mention_ids=data["mention_ids"],
            uploads=data["files"],
            parent_id=data["parent_id"],
            ip=client_ip(request),
        )
        return Response(services.message_out(message.id), status=status.HTTP_201_CREATED)


class PinsView(APIView):
    permission_classes = [_CHAT]

    def get(self, request: Request, conversation_id: UUID) -> Response:
        return Response(services.pinned(actor=request_user(request), conversation_id=conversation_id))


class MessageDetailView(APIView):
    permission_classes = [_CHAT]

    def patch(self, request: Request, message_id: UUID) -> Response:
        data = _valid(MessageEditIn, request.data)
        message = services.edit_message(
            actor=request_user(request), message_id=message_id, **data, ip=client_ip(request)
        )
        return Response(services.message_out(message.id))

    def delete(self, request: Request, message_id: UUID) -> Response:
        services.delete_message(actor=request_user(request), message_id=message_id, ip=client_ip(request))
        return Response(status=status.HTTP_204_NO_CONTENT)


class ThreadView(APIView):
    permission_classes = [_CHAT]

    def get(self, request: Request, message_id: UUID) -> Response:
        return Response(services.thread(actor=request_user(request), message_id=message_id))


class PinView(APIView):
    permission_classes = [_CHAT]

    def post(self, request: Request, message_id: UUID) -> Response:
        message = services.set_pinned(actor=request_user(request), message_id=message_id, pinned=True)
        return Response(services.message_out(message.id))

    def delete(self, request: Request, message_id: UUID) -> Response:
        message = services.set_pinned(actor=request_user(request), message_id=message_id, pinned=False)
        return Response(services.message_out(message.id))


class ReactionView(APIView):
    permission_classes = [_CHAT]

    def post(self, request: Request, message_id: UUID) -> Response:
        data = _valid(ReactionIn, request.data)
        message = services.toggle_reaction(actor=request_user(request), message_id=message_id, emoji=data["emoji"])
        return Response(services.message_out(message.id))


class AttachmentView(APIView):
    permission_classes = [_CHAT]

    def get(self, request: Request, attachment_id: UUID) -> FileResponse:
        item = services.attachment(actor=request_user(request), attachment_id=attachment_id)
        return files.download(item.key, name=item.name, content_type=item.content_type)

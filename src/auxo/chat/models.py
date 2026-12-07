"""Chat de AUXO (estructura tipo Slack): canales, canal de cada proyecto y mensajes directos.

- **Canal** (`CHANNEL`): público (cualquiera lo ve y se une) o privado (solo sus miembros). Cualquier persona crea
  canales; quien lo creó o Dirección lo renombra o archiva.
- **Proyecto** (`PROJECT`): uno por proyecto, se crea solo. Participan quienes ven el proyecto (equipo asignado y
  Dirección); se autoriza en cada consulta, así que quien sale del proyecto deja de verlo de inmediato. La fila de
  miembro solo guarda hasta dónde leyó la persona.
- **Directo** (`DIRECT`): 1 a 1 o grupo de hasta 8. Privados de verdad: solo sus participantes los leen; nadie más,
  tampoco Dirección (decisión de Dirección, 2026-12-05). La auditoría registra actividad, nunca el contenido.

`seq` es un contador global que avanza con cada cambio (mensaje nuevo, editado, borrado, reacción, fijado, respuesta
en hilo, cambio de canal o de membresía). La web pide «lo que cambió después de seq N» y así recibe todo en vivo y
retoma sin perder nada al reconectar.
"""

from __future__ import annotations

from django.conf import settings
from django.db import models
from django.db.models.functions import Lower

from auxo.core.models import TimestampedModel
from auxo.delivery.models import Project

SEQUENCE = "chat_message_seq"
MAX_DIRECT_MEMBERS = 8

REACTIONS = ("👍", "❤️", "😂", "🎉", "👀", "✅", "🙏", "🔥", "😮", "😢")


class Conversation(TimestampedModel):
    class Kind(models.TextChoices):
        CHANNEL = "CHANNEL", "Canal"
        PROJECT = "PROJECT", "Proyecto"
        DIRECT = "DIRECT", "Mensaje directo"

    kind = models.CharField(max_length=10, choices=Kind.choices)
    name = models.CharField(max_length=80, blank=True, default="")
    topic = models.CharField(max_length=250, blank=True, default="")
    is_private = models.BooleanField(default=False)
    project = models.OneToOneField(Project, null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    # Directos: ids de los participantes, ordenados. Evita dos conversaciones con las mismas personas.
    direct_key = models.CharField(max_length=400, null=True, blank=True, unique=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    archived_at = models.DateTimeField(null=True, blank=True)
    last_message_at = models.DateTimeField(null=True, blank=True)
    seq = models.BigIntegerField(default=0, db_index=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(Lower("name"), condition=models.Q(kind="CHANNEL"), name="chat_channel_name_unique"),
            models.CheckConstraint(
                condition=(models.Q(kind="PROJECT") & models.Q(project__isnull=False))
                | (~models.Q(kind="PROJECT") & models.Q(project__isnull=True)),
                name="chat_project_conversation_has_project",
            ),
            models.CheckConstraint(
                condition=models.Q(kind="DIRECT", direct_key__isnull=False)
                | (~models.Q(kind="DIRECT") & models.Q(direct_key__isnull=True)),
                name="chat_direct_has_key",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.kind} {self.name or self.id}"


class ConversationMember(TimestampedModel):
    """Miembro de un canal o directo. En canales de proyecto solo guarda la lectura (el acceso lo da el proyecto)."""

    conversation = models.ForeignKey(Conversation, on_delete=models.CASCADE, related_name="members")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    last_read_at = models.DateTimeField(null=True, blank=True)
    seq = models.BigIntegerField(default=0, db_index=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["conversation", "user"], name="chat_member_once")]


class ChatMessage(TimestampedModel):
    conversation = models.ForeignKey(Conversation, on_delete=models.PROTECT, related_name="messages")
    author = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    # Respuesta en hilo: `parent` es el mensaje raíz (siempre de primer nivel y de la misma conversación).
    parent = models.ForeignKey("self", null=True, blank=True, on_delete=models.PROTECT, related_name="replies")
    body = models.TextField(max_length=4000, blank=True, default="")
    seq = models.BigIntegerField(unique=True)
    reply_count = models.PositiveIntegerField(default=0)
    last_reply_at = models.DateTimeField(null=True, blank=True)
    pinned_at = models.DateTimeField(null=True, blank=True)
    pinned_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    edited_at = models.DateTimeField(null=True, blank=True)
    deleted_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        indexes = [
            models.Index(fields=["conversation", "seq"], name="chat_message_conv_seq"),
            models.Index(fields=["conversation", "created_at"], name="chat_message_conv_created"),
            models.Index(fields=["parent", "created_at"], name="chat_message_thread"),
        ]

    def __str__(self) -> str:
        return f"Mensaje {self.seq}"


class ChatMention(TimestampedModel):
    """Persona mencionada con @ en un mensaje. `read_at` vacío = mención sin leer."""

    message = models.ForeignKey(ChatMessage, on_delete=models.CASCADE, related_name="mentions")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    conversation = models.ForeignKey(Conversation, on_delete=models.CASCADE, related_name="+")
    read_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [models.UniqueConstraint(fields=["message", "user"], name="chat_mention_once")]
        indexes = [models.Index(fields=["user", "read_at"], name="chat_mention_unread")]


class ChatReaction(TimestampedModel):
    message = models.ForeignKey(ChatMessage, on_delete=models.CASCADE, related_name="reactions")
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    emoji = models.CharField(max_length=16, choices=[(e, e) for e in REACTIONS])

    class Meta:
        constraints = [models.UniqueConstraint(fields=["message", "user", "emoji"], name="chat_reaction_once")]


class ChatAttachment(TimestampedModel):
    """Archivo adjunto (PDF, PNG o JPG, máx. 5 MB) en almacenamiento privado; se descarga por el api."""

    message = models.ForeignKey(ChatMessage, on_delete=models.CASCADE, related_name="attachments")
    key = models.CharField(max_length=200)
    name = models.CharField(max_length=140)
    content_type = models.CharField(max_length=50)
    size = models.PositiveIntegerField()
    sha256 = models.CharField(max_length=64)

    def __str__(self) -> str:
        return self.name

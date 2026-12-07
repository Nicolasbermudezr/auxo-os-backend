# Chat tipo Slack: conversaciones (canal, proyecto, directo), miembros, hilos, reacciones y fijados.
# Los mensajes que ya existían pasan al canal de su proyecto.

import django.db.models.deletion
import django.db.models.functions.text
from django.conf import settings
from django.db import migrations, models

import auxo.core.ids


def to_conversations(apps, schema_editor):  # type: ignore[no-untyped-def]
    Conversation = apps.get_model("chat", "Conversation")
    ChatMessage = apps.get_model("chat", "ChatMessage")
    ChatMention = apps.get_model("chat", "ChatMention")
    for project_id in ChatMessage.objects.values_list("project_id", flat=True).distinct():
        last = ChatMessage.objects.filter(project_id=project_id).order_by("-created_at").first()
        conv = Conversation.objects.create(
            kind="PROJECT", project_id=project_id, last_message_at=last.created_at if last else None
        )
        ChatMessage.objects.filter(project_id=project_id).update(conversation=conv)
        ChatMention.objects.filter(project_id=project_id).update(conversation=conv)


class Migration(migrations.Migration):

    # PostgreSQL no permite ALTER TABLE con eventos de FK pendientes de la copia de datos en la misma transacción.
    atomic = False

    dependencies = [
        ("chat", "0001_chat"),
        ("delivery", "0004_task_kind_hours"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="Conversation",
            fields=[
                ("id", models.UUIDField(default=auxo.core.ids.uuid7, editable=False, primary_key=True, serialize=False)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("kind", models.CharField(choices=[("CHANNEL", "Canal"), ("PROJECT", "Proyecto"), ("DIRECT", "Mensaje directo")], max_length=10)),
                ("name", models.CharField(blank=True, default="", max_length=80)),
                ("topic", models.CharField(blank=True, default="", max_length=250)),
                ("is_private", models.BooleanField(default=False)),
                ("direct_key", models.CharField(blank=True, max_length=400, null=True, unique=True)),
                ("archived_at", models.DateTimeField(blank=True, null=True)),
                ("last_message_at", models.DateTimeField(blank=True, null=True)),
                ("seq", models.BigIntegerField(db_index=True, default=0)),
                ("created_by", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name="+", to=settings.AUTH_USER_MODEL)),
                ("project", models.OneToOneField(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name="+", to="delivery.project")),
            ],
            options={
                "constraints": [
                    models.UniqueConstraint(django.db.models.functions.text.Lower("name"), condition=models.Q(("kind", "CHANNEL")), name="chat_channel_name_unique"),
                    models.CheckConstraint(condition=models.Q(models.Q(("kind", "PROJECT"), ("project__isnull", False)), models.Q(models.Q(("kind", "PROJECT"), _negated=True), ("project__isnull", True)), _connector="OR"), name="chat_project_conversation_has_project"),
                    models.CheckConstraint(condition=models.Q(models.Q(("direct_key__isnull", False), ("kind", "DIRECT")), models.Q(models.Q(("kind", "DIRECT"), _negated=True), ("direct_key__isnull", True)), _connector="OR"), name="chat_direct_has_key"),
                ],
            },
        ),
        migrations.CreateModel(
            name="ConversationMember",
            fields=[
                ("id", models.UUIDField(default=auxo.core.ids.uuid7, editable=False, primary_key=True, serialize=False)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("last_read_at", models.DateTimeField(blank=True, null=True)),
                ("seq", models.BigIntegerField(db_index=True, default=0)),
                ("conversation", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="members", to="chat.conversation")),
                ("user", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="+", to=settings.AUTH_USER_MODEL)),
            ],
            options={
                "constraints": [models.UniqueConstraint(fields=("conversation", "user"), name="chat_member_once")],
            },
        ),
        migrations.AddField(
            model_name="chatmessage",
            name="conversation",
            field=models.ForeignKey(null=True, on_delete=django.db.models.deletion.PROTECT, related_name="messages", to="chat.conversation"),
        ),
        migrations.AddField(
            model_name="chatmessage",
            name="parent",
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name="replies", to="chat.chatmessage"),
        ),
        migrations.AddField(
            model_name="chatmessage",
            name="reply_count",
            field=models.PositiveIntegerField(default=0),
        ),
        migrations.AddField(
            model_name="chatmessage",
            name="last_reply_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="chatmessage",
            name="pinned_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="chatmessage",
            name="pinned_by",
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT, related_name="+", to=settings.AUTH_USER_MODEL),
        ),
        migrations.AddField(
            model_name="chatmention",
            name="conversation",
            field=models.ForeignKey(null=True, on_delete=django.db.models.deletion.CASCADE, related_name="+", to="chat.conversation"),
        ),
        migrations.RunPython(to_conversations, migrations.RunPython.noop, atomic=True),
        migrations.AlterField(
            model_name="chatmessage",
            name="conversation",
            field=models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="messages", to="chat.conversation"),
        ),
        migrations.AlterField(
            model_name="chatmention",
            name="conversation",
            field=models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="+", to="chat.conversation"),
        ),
        migrations.RemoveIndex(model_name="chatmessage", name="chat_message_project_seq"),
        migrations.RemoveField(model_name="chatmessage", name="project"),
        migrations.RemoveField(model_name="chatmention", name="project"),
        migrations.AddIndex(
            model_name="chatmessage",
            index=models.Index(fields=["conversation", "seq"], name="chat_message_conv_seq"),
        ),
        migrations.AddIndex(
            model_name="chatmessage",
            index=models.Index(fields=["conversation", "created_at"], name="chat_message_conv_created"),
        ),
        migrations.AddIndex(
            model_name="chatmessage",
            index=models.Index(fields=["parent", "created_at"], name="chat_message_thread"),
        ),
        migrations.CreateModel(
            name="ChatReaction",
            fields=[
                ("id", models.UUIDField(default=auxo.core.ids.uuid7, editable=False, primary_key=True, serialize=False)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("emoji", models.CharField(choices=[("👍", "👍"), ("❤️", "❤️"), ("😂", "😂"), ("🎉", "🎉"), ("👀", "👀"), ("✅", "✅"), ("🙏", "🙏"), ("🔥", "🔥"), ("😮", "😮"), ("😢", "😢")], max_length=16)),
                ("message", models.ForeignKey(on_delete=django.db.models.deletion.CASCADE, related_name="reactions", to="chat.chatmessage")),
                ("user", models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="+", to=settings.AUTH_USER_MODEL)),
            ],
            options={
                "constraints": [models.UniqueConstraint(fields=("message", "user", "emoji"), name="chat_reaction_once")],
            },
        ),
    ]

from __future__ import annotations

from decimal import Decimal
from typing import Any

from rest_framework import serializers

from auxo.delivery.models import Client, Feature, FeatureStatusChange, Project, Task, TaskTimeLog
from auxo.identity.serializers import StrictSerializer

CURRENCIES = ["USD", "COP"]


class ClientOut(serializers.ModelSerializer[Client]):
    class Meta:
        model = Client
        fields = ["id", "company", "name", "code", "tax_id", "status", "version", "created_at"]
        read_only_fields = fields


class ClientIn(StrictSerializer):
    company_id = serializers.UUIDField()
    name = serializers.CharField(max_length=200, min_length=2)
    tax_id = serializers.CharField(max_length=50, allow_blank=True, default="")


class ProjectOut(serializers.ModelSerializer[Project]):
    client_name = serializers.CharField(source="client.name", read_only=True)
    leader_name = serializers.CharField(source="leader.full_name", read_only=True, default=None)

    class Meta:
        model = Project
        fields = [
            "id",
            "company",
            "client",
            "client_name",
            "name",
            "code",
            "billing_model",
            "currency",
            "leader",
            "leader_name",
            "status",
            "start_date",
            "target_end_date",
            "version",
            "created_at",
        ]
        read_only_fields = fields


class ProjectIn(StrictSerializer):
    company_id = serializers.UUIDField()
    client_id = serializers.UUIDField()
    name = serializers.CharField(max_length=200, min_length=2)
    code = serializers.RegexField(r"^[A-Za-z][A-Za-z0-9-]{1,11}$", max_length=12)
    billing_model = serializers.ChoiceField(choices=Project.BillingModel.choices)
    currency = serializers.ChoiceField(choices=CURRENCIES)
    leader_id = serializers.UUIDField(required=False, allow_null=True, default=None)
    start_date = serializers.DateField(required=False, allow_null=True, default=None)
    target_end_date = serializers.DateField(required=False, allow_null=True, default=None)


class ProjectPatch(StrictSerializer):
    name = serializers.CharField(max_length=200, min_length=2, required=False)
    leader_id = serializers.UUIDField(required=False, allow_null=True)
    status = serializers.ChoiceField(choices=Project.Status.choices, required=False)
    billing_model = serializers.ChoiceField(choices=Project.BillingModel.choices, required=False)
    start_date = serializers.DateField(required=False, allow_null=True)
    target_end_date = serializers.DateField(required=False, allow_null=True)


class FeatureOut(serializers.ModelSerializer[Feature]):
    owner_name = serializers.CharField(source="owner.full_name", read_only=True, default=None)
    project_code = serializers.CharField(source="project.code", read_only=True)

    class Meta:
        model = Feature
        fields = [
            "id",
            "project",
            "project_code",
            "number",
            "title",
            "summary",
            "source_channel",
            "source_reference",
            "requested_at",
            "priority",
            "status",
            "due_date",
            "owner",
            "owner_name",
            "version",
            "created_at",
            "updated_at",
        ]
        read_only_fields = fields


class FeatureIn(StrictSerializer):
    title = serializers.CharField(max_length=200, min_length=3)
    summary = serializers.CharField(max_length=5000, allow_blank=True, default="")
    source_channel = serializers.ChoiceField(choices=Feature.SourceChannel.choices)
    source_reference = serializers.CharField(max_length=300, allow_blank=True, default="")
    requested_at = serializers.DateTimeField(required=False, allow_null=True, default=None)
    priority = serializers.ChoiceField(choices=Feature.Priority.choices, default=Feature.Priority.MEDIUM)
    due_date = serializers.DateField(required=False, allow_null=True, default=None)
    owner_id = serializers.UUIDField(required=False, allow_null=True, default=None)


class FeaturePatch(StrictSerializer):
    title = serializers.CharField(max_length=200, min_length=3, required=False)
    summary = serializers.CharField(max_length=5000, allow_blank=True, required=False)
    source_reference = serializers.CharField(max_length=300, allow_blank=True, required=False)
    priority = serializers.ChoiceField(choices=Feature.Priority.choices, required=False)
    due_date = serializers.DateField(required=False, allow_null=True)
    owner_id = serializers.UUIDField(required=False, allow_null=True)


class TransitionIn(StrictSerializer):
    to = serializers.ChoiceField(choices=Feature.Status.choices)
    note = serializers.CharField(max_length=1000, allow_blank=True, default="")


def _hours_field(**kwargs: Any) -> serializers.DecimalField:
    return serializers.DecimalField(
        max_digits=7, decimal_places=2, min_value=Decimal("0.25"), max_value=Decimal("9999"), **kwargs
    )


class TaskOut(serializers.ModelSerializer[Task]):
    assignee_name = serializers.SerializerMethodField()
    feature_number = serializers.IntegerField(source="feature.number", read_only=True, default=None)
    # Suma de horas reales registradas (la vista la pasa en el contexto `logged_hours` para no hacer N consultas).
    logged_hours = serializers.SerializerMethodField()

    class Meta:
        model = Task
        fields = [
            "id",
            "project",
            "number",
            "title",
            "description",
            "status",
            "position",
            "priority",
            "due_date",
            "assignee",
            "assignee_name",
            "feature",
            "feature_number",
            "kind",
            "estimated_hours",
            "logged_hours",
            "version",
            "created_at",
            "updated_at",
        ]
        read_only_fields = fields

    def get_assignee_name(self, task: Task) -> str | None:
        return task.assignee.display_name if task.assignee else None

    def get_logged_hours(self, task: Task) -> str:
        totals: dict[Any, Decimal] = self.context.get("logged_hours", {})
        return str(totals.get(task.id, Decimal("0.00")))


class TaskIn(StrictSerializer):
    title = serializers.CharField(max_length=200, min_length=2)
    description = serializers.CharField(max_length=5000, allow_blank=True, default="")
    priority = serializers.ChoiceField(choices=Feature.Priority.choices, default=Feature.Priority.MEDIUM)
    due_date = serializers.DateField(required=False, allow_null=True, default=None)
    assignee_id = serializers.UUIDField(required=False, allow_null=True, default=None)
    feature_id = serializers.UUIDField(required=False, allow_null=True, default=None)
    kind = serializers.ChoiceField(choices=Task.Kind.choices, default=Task.Kind.FEATURE)
    estimated_hours = _hours_field(required=False, allow_null=True, default=None)


class TaskPatch(StrictSerializer):
    title = serializers.CharField(max_length=200, min_length=2, required=False)
    description = serializers.CharField(max_length=5000, allow_blank=True, required=False)
    priority = serializers.ChoiceField(choices=Feature.Priority.choices, required=False)
    due_date = serializers.DateField(required=False, allow_null=True)
    assignee_id = serializers.UUIDField(required=False, allow_null=True)
    feature_id = serializers.UUIDField(required=False, allow_null=True)
    kind = serializers.ChoiceField(choices=Task.Kind.choices, required=False)
    estimated_hours = _hours_field(required=False, allow_null=True)


class TimeLogIn(StrictSerializer):
    work_date = serializers.DateField()
    hours = serializers.DecimalField(max_digits=5, decimal_places=2, min_value=Decimal("0.25"), max_value=Decimal("24"))
    note = serializers.CharField(max_length=300, allow_blank=True, default="")


class TimeLogOut(serializers.ModelSerializer[TaskTimeLog]):
    user_name = serializers.SerializerMethodField()

    class Meta:
        model = TaskTimeLog
        fields = ["id", "task", "user", "user_name", "work_date", "hours", "note", "created_at"]
        read_only_fields = fields

    def get_user_name(self, log: TaskTimeLog) -> str:
        return log.user.display_name


class TaskImportIn(StrictSerializer):
    text = serializers.CharField(max_length=200_000, trim_whitespace=False)
    commit = serializers.BooleanField(default=False)
    # Un responsable (o null) por fila de la hoja; si llega, reemplaza la columna «Responsable».
    assignees = serializers.ListField(
        child=serializers.UUIDField(allow_null=True), max_length=200, required=False, allow_null=True, default=None
    )


class TaskMoveIn(StrictSerializer):
    status = serializers.ChoiceField(choices=Task.Status.choices)
    position = serializers.IntegerField(min_value=0, max_value=100_000)


class MemberOut(serializers.Serializer[Any]):
    id = serializers.UUIDField()
    name = serializers.SerializerMethodField()

    def get_name(self, user: Any) -> str:
        return str(user.display_name)


class StatusChangeOut(serializers.ModelSerializer[FeatureStatusChange]):
    actor_name = serializers.CharField(source="actor.full_name", read_only=True)

    class Meta:
        model = FeatureStatusChange
        fields = ["id", "from_status", "to_status", "actor", "actor_name", "note", "created_at"]
        read_only_fields = fields

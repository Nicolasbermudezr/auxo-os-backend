from __future__ import annotations

from decimal import Decimal

from rest_framework import serializers

from auxo.delivery.models import Feature, Task
from auxo.identity.serializers import StrictSerializer
from auxo.intake.models import ClientRequest


class RequestIn(StrictSerializer):
    project_id = serializers.UUIDField()
    title = serializers.CharField(max_length=200, min_length=3)
    description = serializers.CharField(max_length=10000, allow_blank=True, default="")
    source_channel = serializers.ChoiceField(choices=Feature.SourceChannel.choices)
    requested_by = serializers.CharField(max_length=200, allow_blank=True, default="")
    requested_at = serializers.DateField(required=False, allow_null=True, default=None)
    priority = serializers.ChoiceField(choices=Feature.Priority.choices, default=Feature.Priority.MEDIUM)
    due_date = serializers.DateField(required=False, allow_null=True, default=None)
    owner_id = serializers.UUIDField(required=False, allow_null=True, default=None)


class RequestUpdateIn(StrictSerializer):
    title = serializers.CharField(max_length=200, min_length=3)
    description = serializers.CharField(max_length=10000, allow_blank=True)
    source_channel = serializers.ChoiceField(choices=Feature.SourceChannel.choices)
    requested_by = serializers.CharField(max_length=200, allow_blank=True)
    requested_at = serializers.DateField()
    priority = serializers.ChoiceField(choices=Feature.Priority.choices)
    due_date = serializers.DateField(allow_null=True)
    owner_id = serializers.UUIDField(allow_null=True)


class TransitionIn(StrictSerializer):
    to = serializers.ChoiceField(choices=ClientRequest.Status.choices)
    note = serializers.CharField(max_length=1000, allow_blank=True, default="")


class FileEvidenceIn(StrictSerializer):
    file = serializers.FileField(allow_empty_file=False)
    description = serializers.CharField(max_length=300, allow_blank=True, default="")


class GoogleEvidenceIn(StrictSerializer):
    name = serializers.CharField(max_length=200, allow_blank=True, default="")
    file_id = serializers.CharField(max_length=200, allow_blank=True, default="")
    url = serializers.CharField(max_length=500, allow_blank=True, default="")
    mime_type = serializers.CharField(max_length=100, allow_blank=True, default="")
    description = serializers.CharField(max_length=300, allow_blank=True, default="")

    def validate(self, attrs: dict[str, str]) -> dict[str, str]:
        if not attrs.get("file_id") and not attrs.get("url"):
            raise serializers.ValidationError({"url": "Elige un archivo de Drive o pega su enlace."})
        return attrs


class TaskIn(StrictSerializer):
    title = serializers.CharField(max_length=200, min_length=3)
    description = serializers.CharField(max_length=5000, allow_blank=True, default="")
    kind = serializers.ChoiceField(choices=Task.Kind.choices, default=Task.Kind.FEATURE)
    estimated_hours = serializers.DecimalField(
        max_digits=7, decimal_places=2, min_value=Decimal("0.25"), required=False, allow_null=True, default=None
    )
    assignee_id = serializers.UUIDField(required=False, allow_null=True, default=None)
    priority = serializers.ChoiceField(choices=Feature.Priority.choices, required=False, default="")
    due_date = serializers.DateField(required=False, allow_null=True, default=None)


class LinkTaskIn(StrictSerializer):
    task_id = serializers.UUIDField()

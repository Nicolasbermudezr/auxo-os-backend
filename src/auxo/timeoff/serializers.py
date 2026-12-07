from __future__ import annotations

from decimal import Decimal

from rest_framework import serializers

from auxo.identity.serializers import StrictSerializer
from auxo.timeoff.models import TimeOffEntry, TimeOffMakeup


def _hours() -> serializers.DecimalField:
    return serializers.DecimalField(max_digits=5, decimal_places=2, min_value=Decimal("0.25"), max_value=Decimal("24"))


class EntryIn(StrictSerializer):
    date = serializers.DateField()
    hours = _hours()
    category = serializers.ChoiceField(choices=TimeOffEntry.Category.choices)
    description = serializers.CharField(max_length=1000, allow_blank=True, default="")
    # Rango opcional: se registran `hours` en cada día entre `date` y `end_date` (incluidos).
    end_date = serializers.DateField(required=False, allow_null=True, default=None)
    skip_weekends = serializers.BooleanField(default=True)


class MakeupIn(StrictSerializer):
    date = serializers.DateField()
    hours = _hours()
    description = serializers.CharField(max_length=2000, allow_blank=True, default="")
    evidence = serializers.FileField(required=False, allow_null=True, default=None, allow_empty_file=False)
    confirmed = serializers.BooleanField()


class EntryOut(serializers.ModelSerializer[TimeOffEntry]):
    class Meta:
        model = TimeOffEntry
        fields = ["id", "date", "hours", "category", "description", "status", "version", "created_at"]
        read_only_fields = fields


class MakeupOut(serializers.ModelSerializer[TimeOffMakeup]):
    has_evidence = serializers.SerializerMethodField()

    class Meta:
        model = TimeOffMakeup
        fields = [
            "id",
            "date",
            "hours",
            "description",
            "has_evidence",
            "evidence_name",
            "evidence_size",
            "status",
            "confirmed_at",
            "version",
            "created_at",
        ]
        read_only_fields = fields

    def get_has_evidence(self, makeup: TimeOffMakeup) -> bool:
        return bool(makeup.evidence_key)

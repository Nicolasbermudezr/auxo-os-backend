from __future__ import annotations

from decimal import Decimal
from typing import Any

from rest_framework import serializers

from auxo.billing.models import Breakdown, BreakdownLine, ProjectRate
from auxo.delivery.models import Task
from auxo.identity.serializers import StrictSerializer

MONEY_MAX = Decimal("999999999")


class RateIn(StrictSerializer):
    hourly_rate = serializers.DecimalField(max_digits=12, decimal_places=2, min_value=Decimal("0.01"))
    valid_from = serializers.DateField()
    note = serializers.CharField(max_length=300, allow_blank=True, default="")


class RateOut(serializers.ModelSerializer[ProjectRate]):
    created_by_name = serializers.SerializerMethodField()

    class Meta:
        model = ProjectRate
        fields = ["id", "hourly_rate", "currency", "valid_from", "note", "created_by_name", "created_at"]
        read_only_fields = fields

    def get_created_by_name(self, rate: ProjectRate) -> str:
        return rate.created_by.display_name


class BreakdownIn(StrictSerializer):
    title = serializers.CharField(max_length=200, min_length=3)


class LinesIn(StrictSerializer):
    task_ids = serializers.ListField(child=serializers.UUIDField(), min_length=1, max_length=200)


class LineAdjustIn(StrictSerializer):
    amount = serializers.DecimalField(max_digits=14, decimal_places=2, min_value=Decimal("0"), max_value=MONEY_MAX)
    reason = serializers.CharField(max_length=300, allow_blank=True, default="")


class CancelIn(StrictSerializer):
    reason = serializers.CharField(max_length=500, min_length=3)


class LineOut(serializers.ModelSerializer[BreakdownLine]):
    computed_amount = serializers.SerializerMethodField()

    class Meta:
        model = BreakdownLine
        fields = [
            "id",
            "task",
            "task_number",
            "task_title",
            "kind",
            "hours",
            "hourly_rate",
            "amount",
            "computed_amount",
            "adjustment_reason",
        ]
        read_only_fields = fields

    def get_computed_amount(self, line: BreakdownLine) -> str:
        return f"{(line.hours * line.hourly_rate).quantize(Decimal('0.01')):.2f}"


class BreakdownOut(serializers.ModelSerializer[Breakdown]):
    total = serializers.SerializerMethodField()

    class Meta:
        model = Breakdown
        fields = [
            "id",
            "project",
            "number",
            "title",
            "currency",
            "status",
            "total",
            "qbo_invoice_id",
            "qbo_doc_number",
            "qbo_total",
            "qbo_balance",
            "payment_status",
            "invoiced_at",
            "synced_at",
            "version",
            "created_at",
        ]
        read_only_fields = fields

    def get_total(self, breakdown: Breakdown) -> str:
        totals: dict[Any, Decimal] = self.context.get("totals", {})
        return f"{totals.get(breakdown.id, Decimal('0')):.2f}"


class BillableTaskOut(serializers.ModelSerializer[Task]):
    class Meta:
        model = Task
        fields = ["id", "number", "title", "kind", "estimated_hours", "status"]
        read_only_fields = fields


class ConnectIn(StrictSerializer):
    company_id = serializers.UUIDField()


class CallbackIn(StrictSerializer):
    code = serializers.CharField(max_length=2000)
    state = serializers.CharField(max_length=200)
    realm_id = serializers.RegexField(r"^[0-9]{1,40}$")

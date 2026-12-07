from __future__ import annotations

from decimal import Decimal
from typing import Any

from rest_framework import serializers

from auxo.fees.models import FeeInvoice, FeeInvoiceLine
from auxo.identity.serializers import StrictSerializer


class InvoiceIn(StrictSerializer):
    period_start = serializers.DateField()
    period_end = serializers.DateField()
    currency = serializers.ChoiceField(choices=FeeInvoice.Currency.choices)
    amount_requested = serializers.DecimalField(max_digits=14, decimal_places=2, min_value=Decimal("0.01"))
    notes = serializers.CharField(max_length=1000, allow_blank=True, default="")
    document = serializers.FileField(allow_empty_file=False)


class InvoicePeriodIn(StrictSerializer):
    start = serializers.DateField()
    end = serializers.DateField()


class ReviewIn(StrictSerializer):
    decision = serializers.ChoiceField(choices=[("APPROVE", "Aprobar"), ("REJECT", "Rechazar")])
    approved_amount = serializers.DecimalField(
        max_digits=14, decimal_places=2, min_value=Decimal("0.01"), required=False, allow_null=True, default=None
    )
    note = serializers.CharField(max_length=1000, allow_blank=True, default="")


class PaymentIn(StrictSerializer):
    paid_on = serializers.DateField()
    fx_usd_cop = serializers.DecimalField(
        max_digits=10, decimal_places=2, min_value=Decimal("0.01"), required=False, allow_null=True, default=None
    )
    note = serializers.CharField(max_length=300, allow_blank=True, default="")


class LineOut(serializers.ModelSerializer[FeeInvoiceLine]):
    class Meta:
        model = FeeInvoiceLine
        fields = ["date", "scheduled_hours", "off_hours", "made_up_hours", "hours", "holiday"]
        read_only_fields = fields


class InvoiceOut(serializers.ModelSerializer[FeeInvoice]):
    user_name = serializers.SerializerMethodField()
    reviewed_by_name = serializers.SerializerMethodField()

    class Meta:
        model = FeeInvoice
        fields = [
            "id",
            "user",
            "user_name",
            "period_start",
            "period_end",
            "total_hours",
            "amount_requested",
            "currency",
            "notes",
            "document_name",
            "document_size",
            "timeoff_hours_off",
            "timeoff_hours_made_up",
            "timeoff_pending_total",
            "status",
            "reviewed_by_name",
            "reviewed_at",
            "approved_amount",
            "review_note",
            "paid_on",
            "version",
            "created_at",
        ]
        read_only_fields = fields

    def to_representation(self, instance: FeeInvoice) -> dict[str, Any]:
        data = dict(super().to_representation(instance))
        # Tasa de cierre y equivalente en dólares: dato interno de Dirección (no lo ve quien cobra).
        if self.context.get("finance"):
            data["payment_fx_usd_cop"] = str(instance.payment_fx_usd_cop) if instance.payment_fx_usd_cop else None
            data["paid_amount_usd"] = str(instance.paid_amount_usd) if instance.paid_amount_usd is not None else None
            data["payment_note"] = instance.payment_note
            payer = instance.paid_by if instance.paid_by_id else None
            data["paid_by_name"] = payer.display_name if payer else None
        return data

    def get_user_name(self, invoice: FeeInvoice) -> str:
        return invoice.user.display_name

    def get_reviewed_by_name(self, invoice: FeeInvoice) -> str | None:
        reviewer = invoice.reviewed_by
        return reviewer.display_name if reviewer else None

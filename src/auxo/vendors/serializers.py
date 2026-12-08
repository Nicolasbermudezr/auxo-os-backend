from __future__ import annotations

from rest_framework import serializers

from auxo.identity.serializers import StrictSerializer
from auxo.vendors.services import MAX_BODY


class VendorIn(StrictSerializer):
    is_project_cost = serializers.BooleanField()


class SyncIn(StrictSerializer):
    # Vacío: desde la última sincronización (o los últimos 90 días la primera vez).
    since = serializers.DateField(required=False, allow_null=True, default=None)


class WebhookIn(StrictSerializer):
    """Lo que la web reenvía tal cual llegó de Brex: los tres encabezados de la firma y el cuerpo crudo."""

    webhook_id = serializers.CharField(max_length=100, allow_blank=True)
    timestamp = serializers.CharField(max_length=20, allow_blank=True)
    signature = serializers.CharField(max_length=2000, allow_blank=True)
    body = serializers.CharField(max_length=MAX_BODY, allow_blank=True, trim_whitespace=False)

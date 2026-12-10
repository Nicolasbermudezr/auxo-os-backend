from __future__ import annotations

from typing import Any

from rest_framework import serializers

from auxo.identity.models import User


class StrictSerializer(serializers.Serializer[Any]):
    """Rechaza campos no declarados (evita asignación masiva inadvertida)."""

    def to_internal_value(self, data):  # type: ignore[no-untyped-def]
        if isinstance(data, dict):
            unknown = set(data) - set(self.fields)
            if unknown:
                raise serializers.ValidationError({field: "Campo no permitido." for field in sorted(unknown)})
        return super().to_internal_value(data)


class OidcCallbackIn(StrictSerializer):
    code = serializers.CharField(max_length=2048)
    state = serializers.CharField(max_length=256)
    binding = serializers.CharField(max_length=128)


class OidcStartIn(StrictSerializer):
    reauth = serializers.BooleanField(required=False, default=False)


class RefreshIn(StrictSerializer):
    refresh = serializers.CharField(max_length=4096, trim_whitespace=False)


class PasswordLoginIn(StrictSerializer):
    """TEMPORAL (solo local, ADR-014)."""

    email = serializers.EmailField(max_length=254)
    password = serializers.CharField(max_length=256, trim_whitespace=False)


class UserOut(serializers.ModelSerializer[User]):
    class Meta:
        model = User
        fields = ["id", "email", "full_name", "status", "created_at"]
        read_only_fields = fields


class UserInviteIn(StrictSerializer):
    email = serializers.EmailField(max_length=254)
    full_name = serializers.CharField(max_length=200, allow_blank=True, default="")


class UserStatusIn(StrictSerializer):
    status = serializers.ChoiceField(choices=[User.Status.ACTIVE, User.Status.SUSPENDED, User.Status.DEACTIVATED])
    reason = serializers.CharField(max_length=500, min_length=3)

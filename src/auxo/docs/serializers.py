from __future__ import annotations

from rest_framework import serializers

from auxo.docs.models import DocPage
from auxo.identity.serializers import StrictSerializer


class PageIn(StrictSerializer):
    title = serializers.CharField(max_length=200)
    kind = serializers.ChoiceField(choices=DocPage.Kind.choices, default=DocPage.Kind.GENERAL)
    icon = serializers.CharField(max_length=16, allow_blank=True, default="")
    parent_id = serializers.UUIDField(required=False, allow_null=True, default=None)
    content = serializers.JSONField(required=False, allow_null=True, default=None)


class PageEditIn(StrictSerializer):
    """Solo se cambian los campos enviados (el editor manda el contenido; el menú, título, ícono o ubicación)."""

    title = serializers.CharField(max_length=200, required=False)
    kind = serializers.ChoiceField(choices=DocPage.Kind.choices, required=False)
    icon = serializers.CharField(max_length=16, allow_blank=True, required=False)
    parent_id = serializers.UUIDField(required=False, allow_null=True)
    content = serializers.JSONField(required=False)


class RestoreIn(StrictSerializer):
    version_id = serializers.UUIDField()


class PublishIn(StrictSerializer):
    html = serializers.CharField(max_length=2_000_000, allow_blank=True, trim_whitespace=False)


class LinkIn(StrictSerializer):
    file_id = serializers.CharField(max_length=200)


class ConnectIn(StrictSerializer):
    project_id = serializers.UUIDField(required=False, allow_null=True, default=None)


class CallbackIn(StrictSerializer):
    code = serializers.CharField(max_length=2000)
    state = serializers.CharField(max_length=200)

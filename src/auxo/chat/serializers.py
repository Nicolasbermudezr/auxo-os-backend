from __future__ import annotations

from rest_framework import serializers

from auxo.chat.models import MAX_DIRECT_MEMBERS, REACTIONS
from auxo.identity.serializers import StrictSerializer


class MessageIn(StrictSerializer):
    body = serializers.CharField(max_length=4000, allow_blank=True, default="", trim_whitespace=False)
    mention_ids = serializers.ListField(child=serializers.UUIDField(), max_length=50, default=list)
    files = serializers.ListField(child=serializers.FileField(), max_length=3, default=list)
    parent_id = serializers.UUIDField(required=False, allow_null=True, default=None)


class MessageEditIn(StrictSerializer):
    body = serializers.CharField(max_length=4000, allow_blank=True, trim_whitespace=False)
    mention_ids = serializers.ListField(child=serializers.UUIDField(), max_length=50, default=list)


class ReactionIn(StrictSerializer):
    emoji = serializers.ChoiceField(choices=list(REACTIONS))


class ChannelIn(StrictSerializer):
    name = serializers.CharField(max_length=80)
    topic = serializers.CharField(max_length=250, allow_blank=True, default="")
    is_private = serializers.BooleanField(default=False)
    member_ids = serializers.ListField(child=serializers.UUIDField(), max_length=200, default=list)


class ChannelEditIn(StrictSerializer):
    name = serializers.CharField(max_length=80, required=False)
    topic = serializers.CharField(max_length=250, allow_blank=True, required=False)


class PeopleIn(StrictSerializer):
    user_ids = serializers.ListField(child=serializers.UUIDField(), max_length=200)


class DirectIn(StrictSerializer):
    # Las otras personas (quien abre el directo cuenta aparte): máximo 8 en total.
    user_ids = serializers.ListField(child=serializers.UUIDField(), max_length=MAX_DIRECT_MEMBERS - 1)

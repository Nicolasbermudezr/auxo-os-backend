from __future__ import annotations

from uuid import UUID

from rest_framework import serializers, status
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from auxo.access import services
from auxo.access.models import RoleAssignment
from auxo.access.permissions import require
from auxo.access.roles import Perm, Role, ScopeType
from auxo.core.errors import ReauthenticationRequired
from auxo.core.http import client_ip
from auxo.identity.authentication import request_token, request_user
from auxo.identity.serializers import StrictSerializer
from auxo.identity.tokens import is_recent_auth


class RoleAssignmentOut(serializers.ModelSerializer[RoleAssignment]):
    class Meta:
        model = RoleAssignment
        fields = ["id", "user", "role", "scope_type", "scope_id", "granted_by", "valid_until", "created_at"]
        read_only_fields = fields


class RoleGrantIn(StrictSerializer):
    role = serializers.ChoiceField(choices=[r.value for r in Role])
    scope_type = serializers.ChoiceField(choices=[s.value for s in ScopeType])
    scope_id = serializers.UUIDField(required=False, allow_null=True, default=None)
    valid_until = serializers.DateTimeField(required=False, allow_null=True, default=None)


def _require_recent_auth(request: Request) -> None:
    if not is_recent_auth(request_token(request).payload):
        raise ReauthenticationRequired()


class UserRoleAssignmentsView(APIView):
    def get_permissions(self):  # type: ignore[no-untyped-def]
        return [require(Perm.ROLE_ASSIGN if self.request.method == "POST" else Perm.USER_VIEW)()]

    def get(self, request: Request, user_id: UUID) -> Response:
        rows = RoleAssignment.objects.filter(user_id=user_id, revoked_at__isnull=True).order_by("created_at")
        return Response(RoleAssignmentOut(rows, many=True).data)

    def post(self, request: Request, user_id: UUID) -> Response:
        _require_recent_auth(request)
        data = RoleGrantIn(data=request.data)
        data.is_valid(raise_exception=True)
        assignment = services.grant_role(
            actor=request_user(request),
            target_user_id=user_id,
            role=Role(data.validated_data["role"]),
            scope_type=ScopeType(data.validated_data["scope_type"]),
            scope_id=data.validated_data["scope_id"],
            valid_until=data.validated_data["valid_until"],
            ip=client_ip(request),
        )
        return Response(RoleAssignmentOut(assignment).data, status=status.HTTP_201_CREATED)


class RoleAssignmentDetailView(APIView):
    permission_classes = [require(Perm.ROLE_ASSIGN)]

    def delete(self, request: Request, assignment_id: UUID) -> Response:
        _require_recent_auth(request)
        services.revoke_role(actor=request_user(request), assignment_id=assignment_id, ip=client_ip(request))
        return Response(status=status.HTTP_204_NO_CONTENT)

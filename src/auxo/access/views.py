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
from auxo.core.http import client_ip
from auxo.identity.authentication import request_user
from auxo.identity.serializers import StrictSerializer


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


class UserRoleAssignmentsView(APIView):
    def get_permissions(self):  # type: ignore[no-untyped-def]
        if self.request.method == "POST":
            return [require(Perm.ROLE_ASSIGN, recent_auth=True)()]
        return [require(Perm.USER_VIEW)()]

    def get(self, request: Request, user_id: UUID) -> Response:
        rows = RoleAssignment.objects.filter(user_id=user_id, revoked_at__isnull=True).order_by("created_at")
        return Response(RoleAssignmentOut(rows, many=True).data)

    def post(self, request: Request, user_id: UUID) -> Response:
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
    permission_classes = [require(Perm.ROLE_ASSIGN, recent_auth=True)]

    def delete(self, request: Request, assignment_id: UUID) -> Response:
        services.revoke_role(actor=request_user(request), assignment_id=assignment_id, ip=client_ip(request))
        return Response(status=status.HTTP_204_NO_CONTENT)

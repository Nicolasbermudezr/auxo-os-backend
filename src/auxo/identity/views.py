from __future__ import annotations

from uuid import UUID

from rest_framework import exceptions, status
from rest_framework.generics import ListAPIView, RetrieveAPIView
from rest_framework.permissions import AllowAny
from rest_framework.request import Request
from rest_framework.response import Response
from rest_framework.views import APIView

from auxo.access import policy
from auxo.access.permissions import IsAuthenticatedActive, grants_for, require
from auxo.access.roles import Perm
from auxo.audit import services as audit
from auxo.core.http import client_ip, user_agent
from auxo.core.throttling import OidcStartThrottle
from auxo.identity import oidc, password_login, services, tokens
from auxo.identity.authentication import request_token, request_user
from auxo.identity.models import User
from auxo.identity.serializers import (
    OidcCallbackIn,
    OidcStartIn,
    PasswordLoginIn,
    RefreshIn,
    UserInviteIn,
    UserOut,
    UserStatusIn,
)


def token_pair_out(pair: tokens.TokenPair) -> dict[str, str]:
    """Respuesta de login y refresh. Solo la recibe el BFF, que la guarda en cookies HttpOnly."""
    return {
        "access": pair.access,
        "refresh": pair.refresh,
        "access_expires_at": pair.access_expires_at.isoformat(),
        "refresh_expires_at": pair.refresh_expires_at.isoformat(),
        "expires_at": pair.session_expires_at.isoformat(),
    }


class OidcStartView(APIView):
    # Sin sesión de usuario, pero la autenticación de servicio (solo `web`) sigue siendo obligatoria.
    permission_classes = [AllowAny]
    throttle_classes = [OidcStartThrottle]  # Cada llamada inserta un LoginAttempt: se limita por IP.

    def post(self, request: Request) -> Response:
        data = OidcStartIn(data=request.data)
        data.is_valid(raise_exception=True)
        started = oidc.start_login(reauth=data.validated_data["reauth"])
        return Response({"authorization_url": started.authorization_url, "binding": started.binding})


class OidcCallbackView(APIView):
    permission_classes = [AllowAny]

    def post(self, request: Request) -> Response:
        data = OidcCallbackIn(data=request.data)
        data.is_valid(raise_exception=True)
        result = oidc.complete_login(
            code=data.validated_data["code"],
            state=data.validated_data["state"],
            binding=data.validated_data["binding"],
            user_agent=user_agent(request),
            ip=client_ip(request),
        )
        return Response(token_pair_out(result.pair), status=status.HTTP_201_CREATED)


class PasswordLoginView(APIView):
    """TEMPORAL (solo local, ADR-014). Responde 404 si AUXO_PASSWORD_LOGIN está apagado."""

    permission_classes = [AllowAny]

    def post(self, request: Request) -> Response:
        password_login.require_enabled()
        data = PasswordLoginIn(data=request.data)
        data.is_valid(raise_exception=True)
        result = password_login.login_app(
            email=data.validated_data["email"],
            password=data.validated_data["password"],
            user_agent=user_agent(request),
            ip=client_ip(request),
        )
        return Response(token_pair_out(result.pair), status=status.HTTP_201_CREATED)


class TokenRefreshView(APIView):
    """Canjea el refresh (de un solo uso) por un par nuevo. El BFF lo llama sin access."""

    permission_classes = [AllowAny]

    def post(self, request: Request) -> Response:
        data = RefreshIn(data=request.data)
        data.is_valid(raise_exception=True)
        try:
            pair = tokens.rotate(data.validated_data["refresh"], ip=client_ip(request))
        except tokens.RefreshRejected as rejected:
            raise exceptions.AuthenticationFailed() from rejected
        return Response(token_pair_out(pair))


class LogoutView(APIView):
    """Invalida el refresh de esta sesión. Funciona aunque el access ya haya caducado."""

    permission_classes = [AllowAny]

    def post(self, request: Request) -> Response:
        data = RefreshIn(data=request.data)
        data.is_valid(raise_exception=True)
        revoked = tokens.revoke_refresh(data.validated_data["refresh"])
        if revoked is not None:
            user_id, session_id = revoked
            audit.record(
                "identity.logout", actor_id=user_id, entity_type="session", entity_id=session_id, ip=client_ip(request)
            )
        return Response(status=status.HTTP_204_NO_CONTENT)


class MeView(APIView):
    permission_classes = [IsAuthenticatedActive]

    def get(self, request: Request) -> Response:
        grants = grants_for(request)
        token = request_token(request)
        return Response(
            {
                "user": UserOut(request_user(request)).data,
                "roles": [
                    {"role": g.role.value, "scope_type": g.scope_type.value, "scope_id": g.scope_id} for g in grants
                ],
                # Solo para construir la navegación; el servidor vuelve a autorizar cada acción.
                "capabilities": policy.permissions_summary(grants),
                "session": {
                    "expires_at": tokens.session_expires_at(token.payload),
                    "recent_auth": tokens.is_recent_auth(token.payload),
                },
            }
        )


class UserListCreateView(ListAPIView[User]):
    serializer_class = UserOut

    def get_permissions(self):  # type: ignore[no-untyped-def]
        perm = Perm.USER_MANAGE if self.request.method == "POST" else Perm.USER_VIEW
        return [require(perm)()]

    def get_queryset(self):  # type: ignore[no-untyped-def]
        return User.objects.all()

    def post(self, request: Request) -> Response:
        data = UserInviteIn(data=request.data)
        data.is_valid(raise_exception=True)
        user = services.invite_user(actor=request_user(request), ip=client_ip(request), **data.validated_data)
        return Response(UserOut(user).data, status=status.HTTP_201_CREATED)


class UserStatusView(APIView):
    # Suspender o desactivar cuentas es una acción sensible: exige inicio de sesión reciente.
    permission_classes = [require(Perm.USER_MANAGE, recent_auth=True)]

    def post(self, request: Request, user_id: UUID) -> Response:
        data = UserStatusIn(data=request.data)
        data.is_valid(raise_exception=True)
        user = services.change_status(
            actor=request_user(request),
            user_id=user_id,
            new_status=data.validated_data["status"],
            reason=data.validated_data["reason"],
            ip=client_ip(request),
        )
        return Response(UserOut(user).data)


class UserDetailView(RetrieveAPIView[User]):
    serializer_class = UserOut
    permission_classes = [require(Perm.USER_VIEW)]
    lookup_url_kwarg = "user_id"
    queryset = User.objects.all()

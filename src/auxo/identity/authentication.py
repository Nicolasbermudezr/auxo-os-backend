from __future__ import annotations

from django.conf import settings
from rest_framework import exceptions
from rest_framework.request import Request
from rest_framework_simplejwt.authentication import JWTAuthentication
from rest_framework_simplejwt.tokens import AccessToken

from auxo.identity import service_assertion
from auxo.identity.models import User


def request_user(request: Request) -> User:
    """Usuario autenticado de la petición (las vistas solo lo usan tras pasar un permiso)."""
    user = request.user
    if not isinstance(user, User):
        raise exceptions.NotAuthenticated()
    return user


def request_token(request: Request) -> AccessToken:
    """Access JWT ya validado de la petición (claims: sub, auth_time, sx, sid)."""
    token = request.auth
    if not isinstance(token, AccessToken):
        raise exceptions.NotAuthenticated()
    return token


class ServiceAssertionRequired(exceptions.AuthenticationFailed):
    default_detail = "Identidad de servicio inválida"


class BffJwtAuthentication(JWTAuthentication):
    """Autenticación de dos capas (ADR-003 y ADR-016).

    1. Identidad de servicio: la petición debe venir de `web` (aserción firmada). Siempre obligatoria.
    2. Identidad de usuario: access JWT ES256 reenviado por `web` desde su cookie HttpOnly como
       `Authorization: Bearer`. simplejwt valida firma, `exp`, `aud` e `iss`, y carga al usuario de la base
       de datos exigiendo que esté activo.
    """

    def authenticate(self, request: Request) -> tuple[User, AccessToken] | None:  # type: ignore[override]
        assertion = request.META.get(settings.AUXO_SERVICE_ASSERTION["HEADER"], "")
        if service_assertion.verify(assertion) is None:
            raise ServiceAssertionRequired()
        request._auxo_service_verified = True  # type: ignore[attr-defined]

        result = super().authenticate(request)
        if result is None:
            return None
        user, token = result
        if not isinstance(user, User) or not isinstance(token, AccessToken):
            raise exceptions.AuthenticationFailed()
        return user, token

    def authenticate_header(self, request: Request) -> str:
        return 'Bearer realm="auxo"'

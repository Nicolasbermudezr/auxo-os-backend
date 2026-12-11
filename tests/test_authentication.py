"""Autenticación de servicio (web → api) y tokens JWT de usuario (ADR-016)."""

from __future__ import annotations

import time
from datetime import timedelta
from typing import Any

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import ec
from django.utils import timezone
from rest_framework.test import APIClient
from rest_framework_simplejwt.token_blacklist.models import BlacklistedToken, OutstandingToken

from auxo.access.roles import Role
from auxo.audit.models import AuditEvent
from auxo.identity import tokens
from auxo.identity.models import User
from tests.conftest import service_assertion

pytestmark = pytest.mark.django_db


def _bearer_client(access: str, assertion: str | None = None) -> APIClient:
    client = APIClient()
    headers = {"HTTP_AUTHORIZATION": f"Bearer {access}"}
    if assertion is not None:
        headers["HTTP_X_AUXO_SERVICE_ASSERTION"] = assertion
    client.credentials(**headers)
    return client


def _me(access: str) -> int:
    return _bearer_client(access, service_assertion()).get("/api/v1/me").status_code


def _refresh(anon_client: APIClient, refresh: str) -> Any:
    return anon_client.post("/api/v1/auth/refresh", {"refresh": refresh}, format="json")


class TestServiceAssertion:
    def test_missing_assertion_is_rejected_even_with_valid_token(self, make_user) -> None:  # type: ignore[no-untyped-def]
        access = tokens.issue_for_login(make_user(Role.CEO)).access
        assert _bearer_client(access).get("/api/v1/me").status_code == 401

    @pytest.mark.parametrize(
        "claims",
        [
            {"aud": "other-api"},
            {"iss": "attacker"},
            {"exp": int(time.time()) - 120},
            {"exp": int(time.time()) + 3600},  # vida excesiva
            {"exp": int(time.time()) + 300},  # más de 120 s: el web las acuña de ≤60 s
        ],
    )
    def test_invalid_claims_rejected(self, make_user, claims) -> None:  # type: ignore[no-untyped-def]
        access = tokens.issue_for_login(make_user(Role.CEO)).access
        assert _bearer_client(access, service_assertion(**claims)).get("/api/v1/me").status_code == 401

    def test_assertion_signed_by_other_key_rejected(self, make_user) -> None:  # type: ignore[no-untyped-def]
        access = tokens.issue_for_login(make_user(Role.CEO)).access
        now = int(time.time())
        forged = jwt.encode(
            {"iss": "auxo-web", "aud": "auxo-api", "iat": now, "exp": now + 60},
            ec.generate_private_key(ec.SECP256R1()),
            algorithm="ES256",
        )
        assert _bearer_client(access, forged).get("/api/v1/me").status_code == 401

    def test_alg_none_rejected(self, make_user) -> None:  # type: ignore[no-untyped-def]
        access = tokens.issue_for_login(make_user(Role.CEO)).access
        now = int(time.time())
        unsigned = jwt.encode(
            {"iss": "auxo-web", "aud": "auxo-api", "iat": now, "exp": now + 60}, None, algorithm="none"
        )
        assert _bearer_client(access, unsigned).get("/api/v1/me").status_code == 401


class TestAccessToken:
    def test_valid_access_returns_me(self, make_user, client_for) -> None:  # type: ignore[no-untyped-def]
        user = make_user(Role.CTO)
        body = client_for(user).get("/api/v1/me").json()
        assert body["user"]["id"] == str(user.id)
        assert body["roles"] == [{"role": "CTO", "scope_type": "GLOBAL", "scope_id": None}]
        assert "pricing.cost.view" not in body["capabilities"]  # El CTO no ve costos
        assert body["session"]["recent_auth"] is True

    def test_access_carries_no_roles_and_is_short_lived(self, make_user) -> None:  # type: ignore[no-untyped-def]
        pair = tokens.issue_for_login(make_user(Role.CEO))
        claims = jwt.decode(pair.access, options={"verify_signature": False})
        assert claims["aud"] == "auxo-web"
        assert claims["iss"] == "auxo-api"
        assert not {"roles", "capabilities", "email"} & set(claims)
        assert claims["exp"] - claims["iat"] <= 5 * 60

    def test_garbage_token_rejected(self) -> None:
        assert _me("not-a-token") == 401

    def test_token_signed_by_other_key_rejected(self, make_user) -> None:  # type: ignore[no-untyped-def]
        user = make_user(Role.CEO)
        claims = jwt.decode(tokens.issue_for_login(user).access, options={"verify_signature": False})
        forged = jwt.encode(claims, ec.generate_private_key(ec.SECP256R1()), algorithm="ES256")
        assert _me(forged) == 401

    def test_alg_none_token_rejected(self, make_user) -> None:  # type: ignore[no-untyped-def]
        claims = jwt.decode(tokens.issue_for_login(make_user(Role.CEO)).access, options={"verify_signature": False})
        assert _me(jwt.encode(claims, None, algorithm="none")) == 401

    def test_refresh_cannot_be_used_as_access(self, make_user) -> None:  # type: ignore[no-untyped-def]
        assert _me(tokens.issue_for_login(make_user(Role.CEO)).refresh) == 401

    def test_expired_access_rejected(self, make_user, settings) -> None:  # type: ignore[no-untyped-def]
        settings.AUXO_AUTH = {**settings.AUXO_AUTH, "ACCESS_LIFETIME": timedelta(seconds=-60)}
        assert _me(tokens.issue_for_login(make_user(Role.CEO)).access) == 401

    @pytest.mark.parametrize("status", [User.Status.SUSPENDED, User.Status.DEACTIVATED])
    def test_inactive_user_access_rejected_immediately(self, make_user, status) -> None:  # type: ignore[no-untyped-def]
        user = make_user(Role.CEO)
        access = tokens.issue_for_login(user).access
        User.objects.filter(id=user.id).update(status=status)
        assert _me(access) == 401

    def test_privileged_roles_get_shorter_sessions(self, make_user) -> None:  # type: ignore[no-untyped-def]
        now = timezone.now()
        ceo = tokens.issue_for_login(make_user(Role.CEO))
        dev = tokens.issue_for_login(make_user(Role.DEVELOPER))
        assert ceo.session_expires_at - now <= timedelta(hours=24, minutes=1)
        assert dev.session_expires_at - now > timedelta(days=6)


class TestRefresh:
    def test_refresh_rotates_and_new_access_works(self, anon_client, make_user) -> None:  # type: ignore[no-untyped-def]
        pair = tokens.issue_for_login(make_user(Role.DEVELOPER))
        response = _refresh(anon_client, pair.refresh)
        assert response.status_code == 200
        body = response.json()
        assert body["refresh"] != pair.refresh
        assert _me(body["access"]) == 200
        assert body["expires_at"] == pair.session_expires_at.isoformat()  # La caducidad absoluta no se mueve.

    def test_only_jti_is_stored(self, make_user) -> None:  # type: ignore[no-untyped-def]
        user = make_user(Role.CEO)
        tokens.issue_for_login(user)
        assert list(OutstandingToken.objects.filter(user=user).values_list("token", flat=True)) == [""]

    def test_access_cannot_be_used_as_refresh(self, anon_client, make_user) -> None:  # type: ignore[no-untyped-def]
        assert _refresh(anon_client, tokens.issue_for_login(make_user(Role.CEO)).access).status_code == 401

    def test_concurrent_reuse_within_grace_is_tolerated(self, anon_client, make_user) -> None:  # type: ignore[no-untyped-def]
        pair = tokens.issue_for_login(make_user(Role.DEVELOPER))
        assert _refresh(anon_client, pair.refresh).status_code == 200
        assert _refresh(anon_client, pair.refresh).status_code == 200  # Otra pestaña, mismo instante.

    def test_only_one_reuse_within_grace_is_tolerated(self, anon_client, make_user) -> None:  # type: ignore[no-untyped-def]
        user = make_user(Role.DEVELOPER)
        pair = tokens.issue_for_login(user)
        assert _refresh(anon_client, pair.refresh).status_code == 200
        second = _refresh(anon_client, pair.refresh)  # Única reutilización tolerada.
        assert second.status_code == 200
        assert _refresh(anon_client, pair.refresh).status_code == 401  # La tercera ya no es una carrera.
        assert _refresh(anon_client, second.json()["refresh"]).status_code == 401  # Cae toda la familia.
        assert not OutstandingToken.objects.filter(user=user).exists()
        assert AuditEvent.objects.filter(action="identity.refresh_reuse_detected", entity_id=str(user.id)).exists()

    def test_reuse_after_grace_revokes_everything(self, anon_client, make_user) -> None:  # type: ignore[no-untyped-def]
        user = make_user(Role.DEVELOPER)
        stolen = tokens.issue_for_login(user)
        legit = _refresh(anon_client, stolen.refresh).json()
        BlacklistedToken.objects.update(blacklisted_at=timezone.now() - timedelta(minutes=5))

        assert _refresh(anon_client, stolen.refresh).status_code == 401
        assert _refresh(anon_client, legit["refresh"]).status_code == 401  # También cae la sesión legítima.
        assert not OutstandingToken.objects.filter(user=user).exists()
        assert AuditEvent.objects.filter(action="identity.refresh_reuse_detected", entity_id=str(user.id)).exists()

    def test_absolute_session_expiry_is_enforced(self, anon_client, make_user, settings) -> None:  # type: ignore[no-untyped-def]
        settings.AUXO_AUTH = {**settings.AUXO_AUTH, "ABSOLUTE_TIMEOUT": timedelta(seconds=-1)}
        pair = tokens.issue_for_login(make_user(Role.DEVELOPER))
        assert _refresh(anon_client, pair.refresh).status_code == 401

    @pytest.mark.parametrize("status", [User.Status.SUSPENDED, User.Status.DEACTIVATED])
    def test_inactive_user_cannot_refresh(self, anon_client, make_user, status) -> None:  # type: ignore[no-untyped-def]
        user = make_user(Role.CEO)
        pair = tokens.issue_for_login(user)
        User.objects.filter(id=user.id).update(status=status)
        assert _refresh(anon_client, pair.refresh).status_code == 401

    def test_auth_time_survives_rotation(self, anon_client, make_user) -> None:  # type: ignore[no-untyped-def]
        pair = tokens.issue_for_login(make_user(Role.CEO), auth_time=timezone.now() - timedelta(hours=1))
        body = _refresh(anon_client, pair.refresh).json()
        me = _bearer_client(body["access"], service_assertion()).get("/api/v1/me").json()
        assert me["session"]["recent_auth"] is False  # Renovar no cuenta como volver a autenticarse.


class TestLogoutAndRevocation:
    def test_logout_invalidates_refresh(self, anon_client, make_user) -> None:  # type: ignore[no-untyped-def]
        user = make_user(Role.DEVELOPER)
        pair = tokens.issue_for_login(user)
        assert anon_client.post("/api/v1/auth/logout", {"refresh": pair.refresh}, format="json").status_code == 204
        assert _refresh(anon_client, pair.refresh).status_code == 401
        assert AuditEvent.objects.filter(action="identity.logout", actor_id=user.id).exists()

    def test_logout_with_invalid_refresh_is_harmless(self, anon_client) -> None:  # type: ignore[no-untyped-def]
        assert anon_client.post("/api/v1/auth/logout", {"refresh": "x"}, format="json").status_code == 204

    def test_suspending_user_revokes_all_refresh_tokens(self, anon_client, make_user, client_for) -> None:  # type: ignore[no-untyped-def]
        ceo = make_user(Role.CEO)
        dev = make_user(Role.DEVELOPER)
        laptop, phone = tokens.issue_for_login(dev), tokens.issue_for_login(dev)
        response = client_for(ceo).post(
            f"/api/v1/users/{dev.id}/status", {"status": "SUSPENDED", "reason": "prueba"}, format="json"
        )
        assert response.status_code == 200
        assert _me(laptop.access) == 401
        assert _refresh(anon_client, laptop.refresh).status_code == 401
        assert _refresh(anon_client, phone.refresh).status_code == 401

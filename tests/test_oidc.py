"""Inicio de sesión con Google Workspace: validación estricta del ID token y del alta previa."""

from __future__ import annotations

import time
from typing import Any
from urllib.parse import parse_qs, urlparse

import jwt
import pytest
import responses
from cryptography.hazmat.primitives.asymmetric import rsa

from auxo.access.roles import Role
from auxo.audit.models import AuditEvent
from auxo.identity import oidc
from auxo.identity.models import ExternalIdentity, LoginAttempt, User

pytestmark = pytest.mark.django_db

_GOOGLE_KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
CLIENT_ID = "test-client.apps.googleusercontent.com"


@pytest.fixture(autouse=True)
def _google_jwks(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(oidc, "_signing_key", lambda cfg, token: _GOOGLE_KEY.public_key())


def _id_token(expected_nonce: str, **overrides: Any) -> str:
    now = int(time.time())
    claims = {
        "iss": "https://accounts.google.com",
        "aud": CLIENT_ID,
        "sub": "google-sub-123",
        "email": "ana@auxo.co",
        "email_verified": True,
        "hd": "auxo.co",
        "name": "Ana",
        "iat": now,
        "exp": now + 300,
        "nonce": expected_nonce,
        **overrides,
    }
    return jwt.encode(claims, _GOOGLE_KEY, algorithm="RS256")


def _start(anon_client) -> dict[str, str]:  # type: ignore[no-untyped-def]
    response = anon_client.post("/api/v1/auth/oidc/start")
    assert response.status_code == 200
    query = parse_qs(urlparse(response.json()["authorization_url"]).query)
    assert query["code_challenge_method"] == ["S256"]
    assert query["hd"] == ["auxo.co"]
    return {
        "state": query["state"][0],
        "nonce": query["nonce"][0],
        "binding": response.json()["binding"],
        "url": response.json()["authorization_url"],
    }


def _callback(anon_client, state: str, id_token: str, binding: str | None):  # type: ignore[no-untyped-def]
    payload: dict[str, str] = {"code": "auth-code", "state": state}
    if binding is not None:
        payload["binding"] = binding
    with responses.RequestsMock(assert_all_requests_are_fired=False) as mock:
        mock.post("https://oauth2.googleapis.com/token", json={"id_token": id_token, "access_token": "ignored"})
        return anon_client.post("/api/v1/auth/oidc/callback", payload, format="json")


def test_invited_user_logs_in_and_is_bound_by_sub(anon_client, make_user) -> None:  # type: ignore[no-untyped-def]
    make_user(Role.DEVELOPER, status=User.Status.INVITED, email="ana@auxo.co")
    params = _start(anon_client)
    response = _callback(anon_client, params["state"], _id_token(params["nonce"]), params["binding"])
    assert response.status_code == 201
    body = response.json()
    assert body["access"].count(".") == 2  # JWT
    assert body["refresh"].count(".") == 2
    assert "session_token" not in body
    user = User.objects.get(email="ana@auxo.co")
    assert user.status == User.Status.ACTIVE
    assert ExternalIdentity.objects.get(user=user).subject == "google-sub-123"
    assert AuditEvent.objects.filter(action="identity.login.succeeded", actor_id=user.id).exists()


def test_later_logins_use_sub_not_email(anon_client, make_user) -> None:  # type: ignore[no-untyped-def]
    make_user(Role.DEVELOPER, status=User.Status.INVITED, email="ana@auxo.co")
    p1 = _start(anon_client)
    assert _callback(anon_client, p1["state"], _id_token(p1["nonce"]), p1["binding"]).status_code == 201
    # Mismo sub con correo cambiado en Workspace: sigue siendo la misma persona.
    p2 = _start(anon_client)
    assert (
        _callback(
            anon_client, p2["state"], _id_token(p2["nonce"], email="ana.nueva@auxo.co"), p2["binding"]
        ).status_code
        == 201
    )
    # Otro sub con el correo original: no hereda la cuenta.
    p3 = _start(anon_client)
    assert _callback(anon_client, p3["state"], _id_token(p3["nonce"], sub="intruso"), p3["binding"]).status_code == 401


def test_corporate_email_without_registration_is_denied(anon_client) -> None:  # type: ignore[no-untyped-def]
    params = _start(anon_client)
    response = _callback(anon_client, params["state"], _id_token(params["nonce"]), params["binding"])
    assert response.status_code == 401
    assert response.json()["type"].endswith("/login-failed")
    failure = AuditEvent.objects.get(action="identity.login.failed")
    assert failure.changes == {"reason": "user_not_registered"}


@pytest.mark.parametrize(
    ("overrides", "reason"),
    [
        ({"hd": "gmail.com"}, "domain_not_allowed"),
        ({"hd": None}, "domain_not_allowed"),
        ({"email_verified": False}, "email_not_verified"),
        ({"aud": "otro-cliente"}, "id_token_invalid"),
        ({"iss": "https://evil.example"}, "id_token_invalid"),
        ({"exp": int(time.time()) - 600}, "id_token_invalid"),
        ({"nonce": "otro-nonce"}, "nonce_mismatch"),
    ],
)
def test_id_token_validation(anon_client, make_user, overrides, reason) -> None:  # type: ignore[no-untyped-def]
    make_user(Role.DEVELOPER, status=User.Status.INVITED, email="ana@auxo.co")
    params = _start(anon_client)
    response = _callback(anon_client, params["state"], _id_token(params["nonce"], **overrides), params["binding"])
    assert response.status_code == 401
    assert AuditEvent.objects.get(action="identity.login.failed").changes == {"reason": reason}
    assert User.objects.get(email="ana@auxo.co").status == User.Status.INVITED


def test_state_cannot_be_replayed(anon_client, make_user) -> None:  # type: ignore[no-untyped-def]
    make_user(Role.DEVELOPER, status=User.Status.INVITED, email="ana@auxo.co")
    params = _start(anon_client)
    token = _id_token(params["nonce"])
    assert _callback(anon_client, params["state"], token, params["binding"]).status_code == 201
    assert _callback(anon_client, params["state"], token, params["binding"]).status_code == 401


def test_unknown_state_rejected(anon_client) -> None:  # type: ignore[no-untyped-def]
    assert _callback(anon_client, "forged-state", _id_token("x"), "b").status_code == 401


@pytest.mark.parametrize("status", [User.Status.SUSPENDED, User.Status.DEACTIVATED])
def test_inactive_users_cannot_log_in(anon_client, make_user, status) -> None:  # type: ignore[no-untyped-def]
    user = make_user(Role.DEVELOPER, email="ana@auxo.co")
    ExternalIdentity.objects.create(user=user, provider="google", subject="google-sub-123", hosted_domain="auxo.co")
    User.objects.filter(id=user.id).update(status=status)
    params = _start(anon_client)
    assert _callback(anon_client, params["state"], _id_token(params["nonce"]), params["binding"]).status_code == 401


def test_callback_rejects_unknown_fields(anon_client) -> None:  # type: ignore[no-untyped-def]
    response = anon_client.post(
        "/api/v1/auth/oidc/callback", {"code": "c", "state": "s", "binding": "b", "is_admin": True}, format="json"
    )
    assert response.status_code == 400
    assert response.json()["errors"] == [{"field": "is_admin", "message": "Campo no permitido."}]


def test_start_returns_binding_and_stores_only_its_hash(anon_client) -> None:  # type: ignore[no-untyped-def]
    params = _start(anon_client)
    assert len(params["binding"]) >= 43
    attempt = LoginAttempt.objects.get()
    assert attempt.binding_hash == oidc._sha256(params["binding"])
    assert params["binding"] not in params["url"]


def test_binding_mismatch_is_rejected_and_state_is_burned(anon_client, make_user) -> None:  # type: ignore[no-untyped-def]
    make_user(Role.DEVELOPER, status=User.Status.INVITED, email="ana@auxo.co")
    params = _start(anon_client)
    token = _id_token(params["nonce"])
    assert _callback(anon_client, params["state"], token, "binding-de-otro-navegador").status_code == 401
    assert AuditEvent.objects.get(action="identity.login.failed").changes == {"reason": "binding_mismatch"}
    assert User.objects.get(email="ana@auxo.co").status == User.Status.INVITED
    # El state quedó consumido: ni siquiera el binding correcto lo revive.
    assert _callback(anon_client, params["state"], token, params["binding"]).status_code == 401


def test_missing_binding_is_rejected(anon_client) -> None:  # type: ignore[no-untyped-def]
    params = _start(anon_client)
    response = anon_client.post(
        "/api/v1/auth/oidc/callback", {"code": "auth-code", "state": params["state"]}, format="json"
    )
    assert response.status_code == 400  # El serializador exige el campo.
    for missing in (None, ""):  # Rechazo también en el servicio (otros llamadores, p. ej. el admin).
        attempt = _start(anon_client)
        with pytest.raises(oidc.LoginFailed) as failure:
            oidc.consume_attempt(attempt["state"], LoginAttempt.Purpose.APP, missing)
        assert failure.value.reason == "binding_missing"


def test_attempt_without_binding_hash_is_rejected(anon_client) -> None:  # type: ignore[no-untyped-def]
    """Un intento sin hash de vínculo (p. ej. anterior al despliegue) no se salta la comparación."""
    params = _start(anon_client)
    LoginAttempt.objects.update(binding_hash="")
    with pytest.raises(oidc.LoginFailed) as failure:
        oidc.consume_attempt(params["state"], LoginAttempt.Purpose.APP, params["binding"])
    assert failure.value.reason == "binding_mismatch"


def test_reauth_start_forces_login_prompt(anon_client) -> None:  # type: ignore[no-untyped-def]
    response = anon_client.post("/api/v1/auth/oidc/start", {"reauth": True}, format="json")
    query = parse_qs(urlparse(response.json()["authorization_url"]).query)
    assert query["prompt"] == ["login"]
    assert query["max_age"] == ["0"]
    assert LoginAttempt.objects.get().reauth is True


def test_normal_start_keeps_account_picker(anon_client) -> None:  # type: ignore[no-untyped-def]
    query = parse_qs(urlparse(_start(anon_client)["url"]).query)
    assert query["prompt"] == ["select_account"]
    assert "max_age" not in query


def _reauth_start(anon_client) -> dict[str, str]:  # type: ignore[no-untyped-def]
    response = anon_client.post("/api/v1/auth/oidc/start", {"reauth": True}, format="json")
    query = parse_qs(urlparse(response.json()["authorization_url"]).query)
    return {"state": query["state"][0], "nonce": query["nonce"][0], "binding": response.json()["binding"]}


def _reauth_login(anon_client, make_user, **overrides: Any):  # type: ignore[no-untyped-def]
    make_user(Role.DEVELOPER, status=User.Status.INVITED, email="ana@auxo.co")
    params = _reauth_start(anon_client)
    return _callback(anon_client, params["state"], _id_token(params["nonce"], **overrides), params["binding"])


def test_reauth_uses_auth_time_from_id_token(anon_client, make_user) -> None:  # type: ignore[no-untyped-def]
    auth_time = int(time.time()) + 5
    response = _reauth_login(anon_client, make_user, auth_time=auth_time)
    assert response.status_code == 201
    payload = jwt.decode(response.json()["access"], options={"verify_signature": False})
    assert payload["auth_time"] == auth_time


def test_reauth_rejects_missing_auth_time(anon_client, make_user) -> None:  # type: ignore[no-untyped-def]
    assert _reauth_login(anon_client, make_user).status_code == 401
    assert AuditEvent.objects.get(action="identity.login.failed").changes == {"reason": "id_token_invalid"}


def test_reauth_rejects_stale_auth_time(anon_client, make_user) -> None:  # type: ignore[no-untyped-def]
    assert _reauth_login(anon_client, make_user, auth_time=int(time.time()) - 3600).status_code == 401
    assert AuditEvent.objects.get(action="identity.login.failed").changes == {"reason": "auth_time_stale"}

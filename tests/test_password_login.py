"""TEMPORAL (ADR-014): login con contraseña solo en local, apagado por defecto."""

from __future__ import annotations

from typing import Any

import pytest
from django.core.cache import cache
from django.core.management import CommandError, call_command
from django.test import Client as HttpClient
from rest_framework_simplejwt.token_blacklist.models import OutstandingToken

from auxo.access.roles import Role
from auxo.audit.models import AuditEvent
from auxo.identity.models import User

pytestmark = pytest.mark.django_db

PASSWORD = "Clave-local-muy-larga-2026"  # Valor ficticio de pruebas.


@pytest.fixture(autouse=True)
def _clean_cache() -> None:
    cache.clear()


@pytest.fixture
def enabled(settings: Any) -> None:
    settings.AUXO_PASSWORD_LOGIN = True


def _with_password(user: User) -> User:
    user.set_password(PASSWORD)
    user.save()
    return user


def _login(anon_client: Any, email: str, password: str = PASSWORD) -> Any:
    return anon_client.post("/api/v1/auth/password/login", {"email": email, "password": password}, format="json")


# --- Plataforma -----------------------------------------------------------------------------------


def test_disabled_by_default_returns_404(anon_client, make_user) -> None:  # type: ignore[no-untyped-def]
    user = _with_password(make_user(Role.CEO))
    assert _login(anon_client, user.email).status_code == 404


def test_password_login_creates_platform_session(enabled, anon_client, make_user) -> None:  # type: ignore[no-untyped-def]
    user = _with_password(make_user(Role.DEVELOPER, email="dev@auxo.co"))
    response = _login(anon_client, "DEV@auxo.co")
    assert response.status_code == 201
    assert response.data["access"]
    assert response.data["refresh"]
    assert OutstandingToken.objects.filter(user=user).count() == 1
    assert AuditEvent.objects.filter(action="identity.login.succeeded", actor_id=user.id).exists()


def test_wrong_password_and_unknown_user_give_same_answer(enabled, anon_client, make_user) -> None:  # type: ignore[no-untyped-def]
    user = _with_password(make_user(Role.CEO))
    bad = _login(anon_client, user.email, "otra-clave-incorrecta")
    unknown = _login(anon_client, "nadie@auxo.co")
    assert bad.status_code == unknown.status_code == 401
    assert {**bad.data, "request_id": None} == {**unknown.data, "request_id": None}
    assert AuditEvent.objects.filter(action="identity.password_login.failed").count() == 2


def test_user_without_password_cannot_log_in(enabled, anon_client, make_user) -> None:  # type: ignore[no-untyped-def]
    user = make_user(Role.CEO)  # create_user deja la contraseña inutilizable
    assert _login(anon_client, user.email, "").status_code == 400
    assert _login(anon_client, user.email, "cualquier-cosa-larga").status_code == 401


@pytest.mark.parametrize("status", [User.Status.SUSPENDED, User.Status.DEACTIVATED, User.Status.INVITED])
def test_inactive_user_rejected(enabled, anon_client, make_user, status) -> None:  # type: ignore[no-untyped-def]
    user = _with_password(make_user(Role.CEO, status=status))
    assert _login(anon_client, user.email).status_code == 401


def test_lockout_after_repeated_failures(enabled, anon_client, make_user) -> None:  # type: ignore[no-untyped-def]
    user = _with_password(make_user(Role.CEO))
    for _ in range(5):
        assert _login(anon_client, user.email, "clave-equivocada-123").status_code == 401
    # Bloqueado incluso con la contraseña correcta.
    assert _login(anon_client, user.email).status_code == 429


def test_refuses_to_start_outside_local(monkeypatch) -> None:  # type: ignore[no-untyped-def]
    import importlib

    from django.core.exceptions import ImproperlyConfigured

    from auxo.config import settings as config_settings

    monkeypatch.setenv("AUXO_ENV", "production")
    monkeypatch.setenv("AUXO_PASSWORD_LOGIN", "true")
    monkeypatch.setenv("DJANGO_DEBUG", "false")
    monkeypatch.setenv("DB_SSLMODE", "verify-full")
    with pytest.raises(ImproperlyConfigured, match="AUXO_PASSWORD_LOGIN"):
        importlib.reload(config_settings)
    monkeypatch.undo()
    importlib.reload(config_settings)


# --- Admin ----------------------------------------------------------------------------------------


def _admin_login(email: str, password: str = PASSWORD) -> tuple[HttpClient, Any]:
    client = HttpClient(enforce_csrf_checks=False)
    return client, client.post("/admin/password-login", {"email": email, "password": password})


def test_admin_password_login_disabled_by_default(make_user) -> None:  # type: ignore[no-untyped-def]
    user = _with_password(make_user(Role.CEO))
    _, response = _admin_login(user.email)
    assert response.status_code == 404


def test_admin_login_page_shows_form_only_when_enabled(settings) -> None:  # type: ignore[no-untyped-def]
    assert b"Entrar con contrase" not in HttpClient().get("/admin/login/").content
    settings.AUXO_PASSWORD_LOGIN = True
    assert b"Entrar con contrase" in HttpClient().get("/admin/login/").content


def test_admin_password_login_ceo(enabled, make_user) -> None:  # type: ignore[no-untyped-def]
    user = _with_password(make_user(Role.CEO))
    client, response = _admin_login(user.email)
    assert response.status_code == 302
    assert response["Location"] == "/admin/"
    assert client.get("/admin/").status_code == 200
    assert AuditEvent.objects.filter(action="identity.admin_login.succeeded", actor_id=user.id).exists()


def test_admin_password_login_denies_other_roles(enabled, make_user) -> None:  # type: ignore[no-untyped-def]
    user = _with_password(make_user(Role.DEVELOPER))
    client, response = _admin_login(user.email)
    assert "error=denied" in response["Location"]
    assert client.get("/admin/").status_code == 302


def test_admin_password_login_requires_csrf(enabled, make_user) -> None:  # type: ignore[no-untyped-def]
    user = _with_password(make_user(Role.CEO))
    response = HttpClient(enforce_csrf_checks=True).post(
        "/admin/password-login", {"email": user.email, "password": PASSWORD}
    )
    assert response.status_code == 403


# --- Comando ----------------------------------------------------------------------------------------


def test_set_password_command_refuses_when_disabled(make_user) -> None:  # type: ignore[no-untyped-def]
    user = make_user(Role.CEO)
    with pytest.raises(CommandError):
        call_command("set_local_password", "--email", user.email)


def test_set_password_command(enabled, make_user, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    user = make_user(Role.CEO)
    monkeypatch.setattr("auxo.identity.management.commands.set_local_password.getpass", lambda _: PASSWORD)
    call_command("set_local_password", "--email", user.email)
    user.refresh_from_db()
    assert user.check_password(PASSWORD)
    assert "Clave" not in user.password  # solo el hash
    call_command("set_local_password", "--email", user.email, "--clear")
    user.refresh_from_db()
    assert not user.has_usable_password()


def test_set_password_command_rejects_weak_password(enabled, make_user, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    user = make_user(Role.CEO)
    monkeypatch.setattr("auxo.identity.management.commands.set_local_password.getpass", lambda _: "corta")
    with pytest.raises(CommandError):
        call_command("set_local_password", "--email", user.email)

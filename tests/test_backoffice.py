"""Admin de Django: solo CEO/CTO, mismas reglas que la plataforma, sin borrados y con auditoría."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest
from django.core.management import CommandError, call_command
from django.test import Client as HttpClient
from django.utils import timezone

from auxo.access.models import RoleAssignment
from auxo.access.roles import Role, ScopeType
from auxo.audit.models import AuditEvent
from auxo.backoffice.auth import AUTH_TIME_KEY
from auxo.delivery.models import Client, Feature, FeatureStatusChange, Project
from auxo.identity.models import LoginAttempt, User

pytestmark = pytest.mark.django_db

BACKEND = "auxo.backoffice.auth.AuxoAdminBackend"


@pytest.fixture
def admin_client():  # type: ignore[no-untyped-def]
    def _login(user: User, *, auth_age: timedelta = timedelta(0)) -> HttpClient:
        client = HttpClient()
        client.force_login(user, backend=BACKEND)
        session = client.session
        session[AUTH_TIME_KEY] = (timezone.now() - auth_age).isoformat()
        session.save()
        return client

    return _login


@pytest.fixture
def ceo(make_user):  # type: ignore[no-untyped-def]
    return make_user(Role.CEO)


@pytest.fixture
def data(ceo, companies) -> dict[str, Any]:  # type: ignore[no-untyped-def]
    client = Client.objects.create(company=companies["llc"], name="ACME", created_by=ceo)
    project = Project.objects.create(
        company=companies["llc"],
        client=client,
        name="App ACME",
        code="ACME",
        billing_model="FIXED_PRICE",
        currency="USD",
        created_by=ceo,
        next_feature_number=2,
    )
    feature = Feature.objects.create(
        company=companies["llc"],
        project=project,
        number=1,
        title="Exportar reporte",
        source_channel="EMAIL",
        requested_at=timezone.now(),
        created_by=ceo,
    )
    return {"client": client, "project": project, "feature": feature}


def _form(obj: Any, **values: Any) -> dict[str, Any]:
    """Cuerpo de POST mínimo para un change form con inlines vacíos."""
    return {"expected_version": getattr(obj, "version", ""), **values}


INLINE_MGMT = {
    "status_changes-TOTAL_FORMS": "0",
    "status_changes-INITIAL_FORMS": "0",
}


# --- Acceso -------------------------------------------------------------------------------------


def test_anonymous_redirected_to_login() -> None:
    response = HttpClient().get("/admin/")
    assert response.status_code == 302
    assert response["Location"].startswith("/admin/login/")


def test_login_page_has_no_password_form() -> None:
    body = HttpClient().get("/admin/login/").content.decode()
    assert "Entrar con Google" in body
    assert 'type="password"' not in body


@pytest.mark.parametrize("role", [r for r in Role if r not in {Role.CEO, Role.CTO}])
def test_other_roles_cannot_enter(role, make_user, admin_client) -> None:  # type: ignore[no-untyped-def]
    client = admin_client(make_user(role))
    response = client.get("/admin/")
    assert response.status_code == 302
    assert "/admin/login/" in response["Location"]


def test_cto_with_company_scope_cannot_enter(make_user, admin_client, companies) -> None:  # type: ignore[no-untyped-def]
    user = make_user((Role.CTO, ScopeType.COMPANY, companies["llc"].id))
    assert admin_client(user).get("/admin/").status_code == 302


def test_suspended_user_loses_admin_immediately(ceo, make_user, admin_client) -> None:  # type: ignore[no-untyped-def]
    other_ceo = make_user(Role.CEO)
    client = admin_client(other_ceo)
    assert client.get("/admin/").status_code == 200
    User.objects.filter(id=other_ceo.id).update(status=User.Status.SUSPENDED)
    assert client.get("/admin/").status_code == 302


@pytest.mark.parametrize(
    "path",
    [
        "/admin/",
        "/admin/organization/company/",
        "/admin/identity/user/",
        "/admin/delivery/client/",
        "/admin/delivery/project/",
        "/admin/delivery/feature/",
        "/admin/audit/auditevent/",
        "/admin/events/outboxevent/",
        "/admin/delivery/client/add/",
        "/admin/delivery/feature/add/",
    ],
)
def test_ceo_sees_all_panels(path, ceo, admin_client, data) -> None:  # type: ignore[no-untyped-def]
    assert admin_client(ceo).get(path).status_code == 200


def test_change_pages_render_with_inlines(ceo, admin_client, data, companies) -> None:  # type: ignore[no-untyped-def]
    client = admin_client(ceo)
    for path in [
        f"/admin/organization/company/{companies['llc'].id}/change/",
        f"/admin/identity/user/{ceo.id}/change/",
        f"/admin/delivery/client/{data['client'].id}/change/",
        f"/admin/delivery/project/{data['project'].id}/change/",
        f"/admin/delivery/feature/{data['feature'].id}/change/",
    ]:
        assert client.get(path).status_code == 200, path
    body = client.get(f"/admin/delivery/client/{data['client'].id}/change/").content.decode()
    assert "App ACME" in body  # Inline de proyectos del cliente


def test_cto_has_no_audit_and_cannot_manage_clients(make_user, admin_client, data) -> None:  # type: ignore[no-untyped-def]
    client = admin_client(make_user(Role.CTO))
    assert client.get("/admin/delivery/project/").status_code == 200
    assert client.get("/admin/audit/auditevent/").status_code == 403
    assert client.get("/admin/events/outboxevent/").status_code == 403
    assert client.get("/admin/delivery/client/add/").status_code == 403
    # Decisión 2026-12-05: el CTO invita personas (`access.user.manage`), también desde el admin.
    assert client.get("/admin/identity/user/add/").status_code == 200


def test_nothing_can_be_deleted(ceo, admin_client, data) -> None:  # type: ignore[no-untyped-def]
    client = admin_client(ceo)
    assert client.get(f"/admin/delivery/client/{data['client'].id}/delete/").status_code == 403
    assert client.get(f"/admin/delivery/feature/{data['feature'].id}/delete/").status_code == 403


def test_dev_login_route_absent_outside_local(ceo) -> None:  # type: ignore[no-untyped-def]
    token = "token-de-prueba"
    from auxo.identity import oidc

    LoginAttempt.objects.create(
        purpose=LoginAttempt.Purpose.ADMIN_DEV,
        state_hash=oidc._sha256(token),
        nonce="-",
        code_verifier=str(ceo.id),
        expires_at=timezone.now() + timedelta(minutes=5),
    )
    client = HttpClient()
    client.get(f"/admin/dev-login?token={token}")
    assert client.get("/admin/").status_code == 302  # No quedó autenticado


def test_dev_link_command_refuses_outside_local(ceo) -> None:  # type: ignore[no-untyped-def]
    with pytest.raises(CommandError):
        call_command("admin_dev_link", "--email", ceo.email)


def test_app_login_state_cannot_be_used_for_admin(ceo) -> None:  # type: ignore[no-untyped-def]
    from auxo.identity import oidc

    state = "estado-de-la-plataforma"
    LoginAttempt.objects.create(
        purpose=LoginAttempt.Purpose.APP,
        state_hash=oidc._sha256(state),
        nonce="n",
        code_verifier="v",
        expires_at=timezone.now() + timedelta(minutes=5),
    )
    response = HttpClient().get(f"/admin/oidc/callback?code=abc&state={state}")
    assert response.status_code == 302
    assert "error=failed" in response["Location"]
    assert AuditEvent.objects.filter(action="identity.admin_login.failed").exists()


def _google_admin_login(
    monkeypatch: pytest.MonkeyPatch, user: User, *, drop_binding: bool = False, binding: str | None = None
) -> tuple[HttpClient, Any]:
    import time
    from urllib.parse import parse_qs, urlparse

    import jwt
    import responses
    from cryptography.hazmat.primitives.asymmetric import rsa

    from auxo.identity import oidc
    from auxo.identity.models import ExternalIdentity

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    monkeypatch.setattr(oidc, "_signing_key", lambda cfg, token: key.public_key())
    ExternalIdentity.objects.create(user=user, provider="google", subject="sub-admin", hosted_domain="auxo.co")

    client = HttpClient()
    start = client.post("/admin/oidc/start")
    query = parse_qs(urlparse(start["Location"]).query)
    assert query["redirect_uri"] == ["http://localhost:8000/admin/oidc/callback"]
    cookie = start.cookies["auxo_admin_oidc_binding"]
    assert cookie["httponly"]
    assert cookie["samesite"] == "Lax"
    assert cookie["path"] == "/admin/"
    if drop_binding:
        del client.cookies["auxo_admin_oidc_binding"]
    elif binding is not None:
        client.cookies["auxo_admin_oidc_binding"] = binding
    now = int(time.time())
    id_token = jwt.encode(
        {
            "iss": "https://accounts.google.com",
            "aud": "test-client.apps.googleusercontent.com",
            "sub": "sub-admin",
            "email": user.email,
            "email_verified": True,
            "hd": "auxo.co",
            "iat": now,
            "exp": now + 300,
            "nonce": query["nonce"][0],
        },
        key,
        algorithm="RS256",
    )
    with responses.RequestsMock(assert_all_requests_are_fired=False) as mock:
        mock.post("https://oauth2.googleapis.com/token", json={"id_token": id_token})
        callback = client.get(f"/admin/oidc/callback?code=abc&state={query['state'][0]}")
    return client, callback


def test_google_login_ceo_enters_admin(monkeypatch, ceo) -> None:  # type: ignore[no-untyped-def]
    client, callback = _google_admin_login(monkeypatch, ceo)
    assert callback["Location"] == "/admin/"
    assert client.get("/admin/").status_code == 200
    assert AuditEvent.objects.filter(action="identity.admin_login.succeeded", actor_id=ceo.id).exists()


def test_admin_login_callback_without_binding_cookie_fails(monkeypatch, ceo) -> None:  # type: ignore[no-untyped-def]
    client, callback = _google_admin_login(monkeypatch, ceo, drop_binding=True)
    assert "error=failed" in callback["Location"]
    assert client.get("/admin/").status_code == 302
    assert AuditEvent.objects.filter(
        action="identity.admin_login.failed", changes={"reason": "binding_missing"}
    ).exists()


def test_admin_login_callback_with_foreign_binding_fails(monkeypatch, ceo) -> None:  # type: ignore[no-untyped-def]
    client, callback = _google_admin_login(monkeypatch, ceo, binding="cookie-de-otro-navegador")
    assert "error=failed" in callback["Location"]
    assert client.get("/admin/").status_code == 302
    assert AuditEvent.objects.filter(
        action="identity.admin_login.failed", changes={"reason": "binding_mismatch"}
    ).exists()


def test_admin_login_success_clears_binding_cookie(monkeypatch, ceo) -> None:  # type: ignore[no-untyped-def]
    _, callback = _google_admin_login(monkeypatch, ceo)
    assert callback.cookies["auxo_admin_oidc_binding"].value == ""


def test_google_login_developer_is_denied(monkeypatch, make_user) -> None:  # type: ignore[no-untyped-def]
    dev = make_user(Role.DEVELOPER)
    client, callback = _google_admin_login(monkeypatch, dev)
    assert "error=denied" in callback["Location"]
    assert client.get("/admin/").status_code == 302
    assert AuditEvent.objects.filter(action="identity.admin_login.denied", actor_id=dev.id).exists()


def test_oidc_start_requires_csrf() -> None:
    client = HttpClient(enforce_csrf_checks=True)
    assert client.post("/admin/oidc/start").status_code == 403


# --- Escrituras a través de los servicios -------------------------------------------------------


def test_client_edit_goes_through_service(ceo, admin_client, data) -> None:  # type: ignore[no-untyped-def]
    c = data["client"]
    body = {
        **_form(c, name="ACME Corp", tax_id="900-1", status="ACTIVE"),
        "projects-TOTAL_FORMS": "0",
        "projects-INITIAL_FORMS": "0",
    }
    response = admin_client(ceo).post(f"/admin/delivery/client/{c.id}/change/", body)
    assert response.status_code == 302, response.content.decode()[:2000]
    c.refresh_from_db()
    assert c.name == "ACME Corp"
    assert c.version == 2
    assert AuditEvent.objects.filter(action="delivery.client.updated", entity_id=str(c.id)).exists()


def test_stale_version_is_rejected(ceo, admin_client, data) -> None:  # type: ignore[no-untyped-def]
    c = data["client"]
    Client.objects.filter(id=c.id).update(version=5)  # Otro lo modificó mientras tanto
    body = {
        **_form(c, name="Pisado", tax_id="", status="ACTIVE"),
        "projects-TOTAL_FORMS": "0",
        "projects-INITIAL_FORMS": "0",
    }
    admin_client(ceo).post(f"/admin/delivery/client/{c.id}/change/", body)
    c.refresh_from_db()
    assert c.name == "ACME"


def _feature_post(client: HttpClient, feature: Feature, **values: Any) -> Any:
    body = {
        "expected_version": feature.version,
        "title": feature.title,
        "summary": feature.summary,
        "source_reference": "",
        "priority": feature.priority,
        "due_date": "",
        "owner": "",
        "status": feature.status,
        "transition_note": "",
        **INLINE_MGMT,
        **values,
    }
    return client.post(f"/admin/delivery/feature/{feature.id}/change/", body)


def test_feature_status_follows_platform_rules(ceo, admin_client, data) -> None:  # type: ignore[no-untyped-def]
    client = admin_client(ceo)
    feature = data["feature"]
    # Salto no permitido (de Registrada a Entregada): no cambia nada
    _feature_post(client, feature, status="DELIVERED")
    feature.refresh_from_db()
    assert feature.status == "REGISTERED"
    # Cancelar exige nota
    _feature_post(client, feature, status="CANCELLED")
    feature.refresh_from_db()
    assert feature.status == "REGISTERED"
    # Transición válida + cambio de título en el mismo guardado
    response = _feature_post(client, feature, status="ESTIMATING", title="Exportar reporte PDF")
    assert response.status_code == 302
    feature.refresh_from_db()
    assert (feature.status, feature.title, feature.version) == ("ESTIMATING", "Exportar reporte PDF", 3)
    assert FeatureStatusChange.objects.filter(feature=feature, to_status="ESTIMATING").exists()


def _role_post(client: HttpClient, user: User, **row: Any) -> Any:
    body = {
        "full_name": user.full_name,
        "status": user.status,
        "status_reason": "",
        "role_assignments-TOTAL_FORMS": "1",
        "role_assignments-INITIAL_FORMS": "0",
        "role_assignments-0-role": row.get("role", "DEVELOPER"),
        "role_assignments-0-scope_type": row.get("scope_type", "GLOBAL"),
        "role_assignments-0-scope_id": row.get("scope_id", ""),
        "role_assignments-0-valid_until_0": "",
        "role_assignments-0-valid_until_1": "",
        "sessions-TOTAL_FORMS": "0",
        "sessions-INITIAL_FORMS": "0",
    }
    return client.post(f"/admin/identity/user/{user.id}/change/", body)


def test_role_grant_via_inline_uses_service(ceo, make_user, admin_client) -> None:  # type: ignore[no-untyped-def]
    target = make_user()
    client = admin_client(ceo)
    # Regla de la plataforma también en el admin: Desarrollador no admite alcance global.
    response = _role_post(client, target, role="DEVELOPER", scope_type="GLOBAL")
    shown = [str(m) for m in client.get(response["Location"]).context["messages"]]
    assert shown == ["No se guardó: El rol DEVELOPER no admite el alcance GLOBAL."]
    assert not RoleAssignment.objects.filter(user=target).exists()

    response = _role_post(client, target, role="PLATFORM_ADMIN", scope_type="GLOBAL")
    assert response.status_code == 302
    assignment = RoleAssignment.objects.get(user=target, role="PLATFORM_ADMIN")
    assert assignment.granted_by_id == ceo.id
    assert AuditEvent.objects.filter(action="access.role.granted", entity_id=str(target.id)).exists()


def test_role_grant_requires_recent_login(ceo, make_user, admin_client) -> None:  # type: ignore[no-untyped-def]
    target = make_user()
    _role_post(admin_client(ceo, auth_age=timedelta(minutes=30)), target)
    assert not RoleAssignment.objects.filter(user=target).exists()


def test_cannot_grant_roles_to_self_in_admin(ceo, admin_client) -> None:  # type: ignore[no-untyped-def]
    _role_post(admin_client(ceo), ceo, role="CTO")
    assert not RoleAssignment.objects.filter(user=ceo, role="CTO").exists()


def test_status_change_requires_reason(ceo, make_user, admin_client) -> None:  # type: ignore[no-untyped-def]
    target = make_user(Role.DEVELOPER)
    client = admin_client(ceo)
    base = {
        "full_name": target.full_name,
        "status": "SUSPENDED",
        "role_assignments-TOTAL_FORMS": "0",
        "role_assignments-INITIAL_FORMS": "0",
        "sessions-TOTAL_FORMS": "0",
        "sessions-INITIAL_FORMS": "0",
    }
    client.post(f"/admin/identity/user/{target.id}/change/", {**base, "status_reason": ""})
    target.refresh_from_db()
    assert target.status == "ACTIVE"
    client.post(f"/admin/identity/user/{target.id}/change/", {**base, "status_reason": "Fin de contrato"})
    target.refresh_from_db()
    assert target.status == "SUSPENDED"

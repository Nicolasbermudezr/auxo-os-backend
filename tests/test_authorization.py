"""Autorización: matriz de roles, reglas de asignación de roles y gestión de usuarios."""

from __future__ import annotations

from datetime import timedelta

import pytest
from django.utils import timezone
from rest_framework_simplejwt.token_blacklist.models import OutstandingToken

from auxo.access.models import RoleAssignment
from auxo.access.roles import Role, ScopeType
from auxo.audit.models import AuditEvent
from auxo.events.models import OutboxEvent
from auxo.identity.models import Session, User

pytestmark = pytest.mark.django_db

ALL_ROLES = list(Role)


# --- Matriz: quién puede ver la lista de usuarios y quién puede invitar
@pytest.mark.parametrize("role", ALL_ROLES)
def test_user_list_matrix(role, make_user, client_for) -> None:  # type: ignore[no-untyped-def]
    expected = 200 if role in {Role.CEO, Role.CTO, Role.PLATFORM_ADMIN} else 403
    assert client_for(make_user(role)).get("/api/v1/users").status_code == expected


@pytest.mark.parametrize("role", ALL_ROLES)
def test_invite_matrix(role, make_user, client_for) -> None:  # type: ignore[no-untyped-def]
    # Decisión 2026-12-05: el CTO también invita (Administración).
    expected = 201 if role in {Role.CEO, Role.CTO, Role.PLATFORM_ADMIN} else 403
    response = client_for(make_user(role)).post("/api/v1/users", {"email": "nuevo@auxo.co"}, format="json")
    assert response.status_code == expected


def test_user_without_roles_is_denied_everything(make_user, client_for, companies) -> None:  # type: ignore[no-untyped-def]
    client = client_for(make_user())
    assert client.get("/api/v1/me").status_code == 200  # Puede saber quién es
    for path in ["/api/v1/users", "/api/v1/companies"]:
        assert client.get(path).status_code == 403


def test_company_scope_limits_visibility(make_user, client_for, companies) -> None:  # type: ignore[no-untyped-def]
    cto_sas = make_user((Role.CTO, ScopeType.COMPANY, companies["sas"].id))
    names = [c["short_name"] for c in client_for(cto_sas).get("/api/v1/companies").json()]
    assert names == ["AUXO SAS"]
    names_ceo = [c["short_name"] for c in client_for(make_user(Role.CEO)).get("/api/v1/companies").json()]
    assert names_ceo == ["AUXO LLC", "AUXO SAS"]


def test_revoked_role_stops_working_immediately(make_user, client_for) -> None:  # type: ignore[no-untyped-def]
    user = make_user(Role.CTO)
    client = client_for(user)
    assert client.get("/api/v1/users").status_code == 200
    RoleAssignment.objects.filter(user=user).update(revoked_at=user.created_at)
    assert client.get("/api/v1/users").status_code == 403


def test_expired_role_is_ignored(make_user, client_for) -> None:  # type: ignore[no-untyped-def]
    user = make_user(Role.CTO)
    RoleAssignment.objects.filter(user=user).update(valid_until=user.created_at - timedelta(days=1))
    assert client_for(user).get("/api/v1/users").status_code == 403


@pytest.mark.parametrize("role", ALL_ROLES)
def test_user_detail_matrix(role, make_user, client_for) -> None:  # type: ignore[no-untyped-def]
    target = make_user()
    expected = 200 if role in {Role.CEO, Role.CTO, Role.PLATFORM_ADMIN} else 403
    assert client_for(make_user(role)).get(f"/api/v1/users/{target.id}").status_code == expected


# --- Asignación de roles
def _grant(client, user_id, role, scope_type="GLOBAL", scope_id=None):  # type: ignore[no-untyped-def]
    payload = {"role": role, "scope_type": scope_type, "scope_id": scope_id}
    return client.post(f"/api/v1/users/{user_id}/role-assignments", payload, format="json")


def test_ceo_grants_role_with_audit_and_event(make_user, client_for) -> None:  # type: ignore[no-untyped-def]
    ceo, target = make_user(Role.CEO), make_user()
    response = _grant(client_for(ceo), target.id, "CTO")
    assert response.status_code == 201
    assert AuditEvent.objects.filter(action="access.role.granted", actor_id=ceo.id, entity_id=str(target.id)).exists()
    assert OutboxEvent.objects.filter(event_type="access.role_granted", aggregate_id=str(target.id)).exists()


def test_role_change_requires_recent_authentication(make_user, client_for) -> None:  # type: ignore[no-untyped-def]
    ceo, target = make_user(Role.CEO), make_user()
    response = _grant(client_for(ceo, auth_age=timedelta(minutes=30)), target.id, "QA", "COMPANY", None)
    assert response.status_code == 401
    assert response.json()["type"].endswith("/reauthentication-required")


def test_nobody_grants_roles_to_themselves(make_user, client_for) -> None:  # type: ignore[no-untyped-def]
    ceo = make_user(Role.CEO)
    assert _grant(client_for(ceo), ceo.id, "CTO").status_code == 403


def test_platform_admin_cannot_grant_privileged_roles(make_user, client_for, companies) -> None:  # type: ignore[no-untyped-def]
    admin, target = make_user(Role.PLATFORM_ADMIN), make_user()
    client = client_for(admin)
    for role in ["CEO", "CTO", "PLATFORM_ADMIN"]:
        assert _grant(client, target.id, role).status_code == 403
    assert _grant(client, target.id, "DEVELOPER", "COMPANY", str(companies["llc"].id)).status_code == 201


def test_role_scope_rules(make_user, client_for, companies) -> None:  # type: ignore[no-untyped-def]
    ceo, target = make_user(Role.CEO), make_user()
    client = client_for(ceo)
    assert _grant(client, target.id, "PROJECT", "GLOBAL").status_code == 403  # Project solo por proyecto
    assert _grant(client, target.id, "QA", "COMPANY").status_code == 403  # Falta id
    assert _grant(client, target.id, "QA", "COMPANY", "00000000-0000-7000-8000-000000000000").status_code == 403


def test_duplicate_grant_is_conflict(make_user, client_for) -> None:  # type: ignore[no-untyped-def]
    ceo, target = make_user(Role.CEO), make_user()
    client = client_for(ceo)
    assert _grant(client, target.id, "CTO").status_code == 201
    assert _grant(client, target.id, "CTO").status_code == 409


def test_last_ceo_cannot_be_revoked(make_user, client_for) -> None:  # type: ignore[no-untyped-def]
    ceo_a, ceo_b = make_user(Role.CEO), make_user(Role.CEO)
    b_assignment = RoleAssignment.objects.get(user=ceo_b)
    assert client_for(ceo_a).delete(f"/api/v1/role-assignments/{b_assignment.id}").status_code == 204
    a_assignment = RoleAssignment.objects.get(user=ceo_a)
    other_admin = make_user(Role.CEO)
    RoleAssignment.objects.filter(user=other_admin).update(revoked_at=other_admin.created_at)
    # ceo_a es ahora el único CEO activo; ni siquiera otro usuario con permiso puede dejarlo en cero.
    admin = make_user(Role.PLATFORM_ADMIN)
    assert client_for(admin).delete(f"/api/v1/role-assignments/{a_assignment.id}").status_code == 403


# --- Gestión de usuarios
def test_invite_only_corporate_domain(make_user, client_for) -> None:  # type: ignore[no-untyped-def]
    client = client_for(make_user(Role.CEO))
    assert client.post("/api/v1/users", {"email": "alguien@gmail.com"}, format="json").status_code == 400
    assert client.post("/api/v1/users", {"email": "Nuevo@AUXO.co"}, format="json").status_code == 201
    assert client.post("/api/v1/users", {"email": "nuevo@auxo.co"}, format="json").status_code == 409


def test_suspending_user_revokes_sessions(make_user, client_for) -> None:  # type: ignore[no-untyped-def]
    ceo, dev = make_user(Role.CEO), make_user(Role.DEVELOPER)
    dev_client = client_for(dev)
    assert dev_client.get("/api/v1/me").status_code == 200
    response = client_for(ceo).post(
        f"/api/v1/users/{dev.id}/status", {"status": "SUSPENDED", "reason": "Fin de contrato"}, format="json"
    )
    assert response.status_code == 200
    assert dev_client.get("/api/v1/me").status_code == 401
    assert not Session.objects.filter(user=dev, revoked_at__isnull=True).exists()


def test_cannot_change_own_status(make_user, client_for) -> None:  # type: ignore[no-untyped-def]
    ceo = make_user(Role.CEO)
    response = client_for(ceo).post(
        f"/api/v1/users/{ceo.id}/status", {"status": "SUSPENDED", "reason": "prueba"}, format="json"
    )
    assert response.status_code == 403


def test_platform_admin_cannot_suspend_privileged_users(make_user, client_for) -> None:  # type: ignore[no-untyped-def]
    admin, cto = make_user(Role.PLATFORM_ADMIN), make_user(Role.CTO)
    response = client_for(admin).post(
        f"/api/v1/users/{cto.id}/status", {"status": "SUSPENDED", "reason": "prueba"}, format="json"
    )
    assert response.status_code == 403
    assert User.objects.get(id=cto.id).status == User.Status.ACTIVE


# --- Reautenticación, sesiones y regla del último CEO
def test_status_change_requires_recent_authentication(make_user, client_for) -> None:  # type: ignore[no-untyped-def]
    ceo, dev = make_user(Role.CEO), make_user(Role.DEVELOPER)
    body = {"status": "SUSPENDED", "reason": "Fin de contrato"}
    response = client_for(ceo, auth_age=timedelta(minutes=30)).post(
        f"/api/v1/users/{dev.id}/status", body, format="json"
    )
    assert response.status_code == 401
    assert response.json()["type"].endswith("/reauthentication-required")
    assert User.objects.get(id=dev.id).status == User.Status.ACTIVE
    # Sin permiso se responde 403, no se invita a reautenticarse.
    other = make_user(Role.DEVELOPER)
    stale = client_for(other, auth_age=timedelta(minutes=30))
    assert stale.post(f"/api/v1/users/{dev.id}/status", body, format="json").status_code == 403


def test_granting_privileged_role_revokes_target_sessions(make_user, client_for) -> None:  # type: ignore[no-untyped-def]
    ceo, target = make_user(Role.CEO), make_user(Role.DEVELOPER)
    client_for(target)
    assert OutstandingToken.objects.filter(user=target).exists()
    assert _grant(client_for(ceo), target.id, "CTO").status_code == 201
    assert not OutstandingToken.objects.filter(user=target).exists()
    event = AuditEvent.objects.get(action="access.role.granted", entity_id=str(target.id))
    assert event.changes["sessions_revoked"] == 1


def test_granting_regular_role_keeps_target_sessions(make_user, client_for, companies) -> None:  # type: ignore[no-untyped-def]
    ceo, target = make_user(Role.CEO), make_user(Role.DEVELOPER)
    client_for(target)
    assert _grant(client_for(ceo), target.id, "QA", "COMPANY", str(companies["llc"].id)).status_code == 201
    assert OutstandingToken.objects.filter(user=target).exists()


def test_ceo_role_cannot_have_expiry(make_user, client_for) -> None:  # type: ignore[no-untyped-def]
    ceo, target = make_user(Role.CEO), make_user()
    payload = {
        "role": "CEO",
        "scope_type": "GLOBAL",
        "scope_id": None,
        "valid_until": (timezone.now() + timedelta(days=30)).isoformat(),
    }
    response = client_for(ceo).post(f"/api/v1/users/{target.id}/role-assignments", payload, format="json")
    assert response.status_code == 403
    assert not RoleAssignment.objects.filter(user=target).exists()

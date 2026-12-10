"""Equipo: costo por hora, asignación a proyectos (horas al mes) y acceso que otorga. Solo CEO y CTO."""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal
from typing import Any

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.utils import timezone

from auxo.access.models import RoleAssignment
from auxo.access.roles import Role, ScopeType
from auxo.audit.models import AuditEvent
from auxo.team.models import Allocation, TeamRole
from auxo.timeoff.models import TimeOffEntry, TimeOffMakeup

pytestmark = pytest.mark.django_db


@pytest.fixture
def ceo(make_user):  # type: ignore[no-untyped-def]
    return make_user(Role.CEO)


@pytest.fixture
def api(ceo, client_for):  # type: ignore[no-untyped-def]
    return client_for(ceo)


@pytest.fixture
def project(api, companies) -> dict[str, Any]:  # type: ignore[no-untyped-def]
    company = companies["llc"]
    client = api.post("/api/v1/clients", {"company_id": str(company.id), "name": "ACME"}, format="json")
    assert client.status_code == 201, client.json()
    response = api.post(
        "/api/v1/projects",
        {
            "company_id": str(company.id),
            "client_id": client.json()["id"],
            "name": "Portal",
            "code": "ACME-01",
            "billing_model": "HOURLY",
            "currency": "USD",
        },
        format="json",
    )
    assert response.status_code == 201, response.json()
    return response.json()


def _allocate(api, user, project: dict[str, Any], **extra: Any):  # type: ignore[no-untyped-def]
    body = {
        "user_id": str(user.id),
        "project_id": project["id"],
        "team_role_id": str(TeamRole.objects.get(name="Dev Backend").id),
        "monthly_hours": "80",
        "start_date": timezone.localdate().isoformat(),
        **extra,
    }
    return api.post("/api/v1/team/allocations", body, format="json")


def _end(api, allocation: dict[str, Any]):  # type: ignore[no-untyped-def]
    path = f"/api/v1/team/allocations/{allocation['id']}/end"
    return api.post(path, {}, format="json", HTTP_IF_MATCH=f'"{allocation["version"]}"')


def _rate(api, user, cost: str = "25", currency: str = "USD", valid_from: str | None = None):  # type: ignore[no-untyped-def]
    body = {"hourly_cost": cost, "currency": currency, "valid_from": valid_from or timezone.localdate().isoformat()}
    return api.post(f"/api/v1/team/members/{user.id}/rates", body, format="json")


PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64


def _profile(api, user, version: int = 0, **extra: Any):  # type: ignore[no-untyped-def]
    body = {
        "position": "Desarrolladora senior",
        "area": "Ingeniería",
        "phone": "+57 300 123 4567",
        "city": "Bogotá",
        "start_date": "2025-02-01",
        "contract_type": "SERVICES",
        **extra,
    }
    return api.put(f"/api/v1/team/members/{user.id}/profile", body, format="json", HTTP_IF_MATCH=f'"{version}"')


def test_profile_create_update_and_concurrency(api, make_user) -> None:  # type: ignore[no-untyped-def]
    person = make_user()
    response = _profile(api, person)
    assert response.status_code == 200, response.json()
    assert response.json()["profile"]["position"] == "Desarrolladora senior"
    assert response.json()["profile"]["version"] == 1

    assert _profile(api, person, version=0, city="Medellín").status_code == 412  # Versión vieja.
    assert _profile(api, person, version=1, city="Medellín").json()["profile"]["city"] == "Medellín"
    # La auditoría guarda los campos cambiados, no los datos personales.
    event = AuditEvent.objects.filter(action="team.profile.updated").order_by("-occurred_at").first()
    assert event is not None
    assert event.changes == {"fields": ["city"]}


def test_profile_rejects_bad_phone_and_contract(api, make_user) -> None:  # type: ignore[no-untyped-def]
    person = make_user()
    assert _profile(api, person, phone="<script>").status_code == 400
    assert _profile(api, person, contract_type="FREELANCE").status_code == 400


def test_profile_is_c_level_only(make_user, client_for) -> None:  # type: ignore[no-untyped-def]
    person = make_user()
    for role in (Role.DEVELOPER, Role.PLATFORM_ADMIN):
        assert _profile(client_for(make_user(role)), person).status_code == 403


def test_photo_upload_visible_to_everyone_and_only_images(  # type: ignore[no-untyped-def]
    api, make_user, client_for, settings, tmp_path
) -> None:
    settings.AUXO_EVIDENCE_ROOT = str(tmp_path)
    person = make_user()
    path = f"/api/v1/team/members/{person.id}/photo"
    colleague = client_for(make_user(Role.DEVELOPER))
    assert colleague.get(path).status_code == 404  # Aún sin foto.

    pdf = SimpleUploadedFile("cv.pdf", b"%PDF-1.4 nada", content_type="image/png")
    assert api.post(path, {"photo": pdf}, format="multipart").status_code == 422  # Firma PDF: no es imagen.

    photo = SimpleUploadedFile("yo.png", PNG, content_type="image/png")
    response = api.post(path, {"photo": photo}, format="multipart")
    assert response.status_code == 201, response.json()
    assert response.json()["profile"]["has_photo"] is True

    seen = colleague.get(path)
    assert seen.status_code == 200
    assert seen["Content-Type"] == "image/png"
    assert b"".join(seen.streaming_content) == PNG

    # Subir o quitar la foto es solo de C-level.
    other = SimpleUploadedFile("x.png", PNG, content_type="image/png")
    assert colleague.post(path, {"photo": other}, format="multipart").status_code == 403
    assert colleague.delete(path).status_code == 403
    assert api.delete(path).status_code == 204
    assert colleague.get(path).status_code == 404


def test_overview_includes_time_off_totals(api, make_user) -> None:  # type: ignore[no-untyped-def]
    person = make_user()
    today = timezone.localdate()
    TimeOffEntry.objects.create(user=person, date=today, hours=Decimal("6"), category="PERSONAL")
    TimeOffMakeup.objects.create(
        user=person, date=today, hours=Decimal("2"), description="Sábado", confirmed_at=timezone.now()
    )
    members = {m["id"]: m for m in api.get("/api/v1/team/members").json()["members"]}
    row = members[str(person.id)]
    assert (row["hours_off"], row["hours_made_up"], row["pending_hours"]) == ("6.00", "2.00", "4.00")
    detail = api.get(f"/api/v1/team/members/{person.id}").json()
    assert detail["pending_hours"] == "4.00"


def test_cto_assigns_team_roles_and_invites_but_not_privileged(  # type: ignore[no-untyped-def]
    ceo, make_user, client_for, project
) -> None:
    """Decisión 2026-12-05: el CTO administra personas, pero CEO/CTO/Admin. plataforma siguen siendo del CEO."""
    cto = client_for(make_user(Role.CTO))
    person = make_user()
    grant = f"/api/v1/users/{person.id}/role-assignments"

    developer = {"role": "DEVELOPER", "scope_type": "PROJECT", "scope_id": project["id"]}
    response = cto.post(grant, developer, format="json")
    assert response.status_code == 201, response.json()
    privileged = cto.post(grant, {"role": "CEO", "scope_type": "GLOBAL", "scope_id": None}, format="json")
    assert privileged.status_code == 403
    assert "CEO" in privileged.json()["detail"]

    invited = cto.post("/api/v1/users", {"email": "nueva@auxo.co", "full_name": "Nueva"}, format="json")
    assert invited.status_code == 201, invited.json()

    suspend = {"status": "SUSPENDED", "reason": "Prueba"}
    assert cto.post(f"/api/v1/users/{ceo.id}/status", suspend, format="json").status_code == 403
    assert cto.post(f"/api/v1/users/{person.id}/status", suspend, format="json").status_code == 200


@pytest.mark.parametrize("role", list(Role))
def test_only_c_level_sees_team(role, make_user, client_for) -> None:  # type: ignore[no-untyped-def]
    expected = 200 if role in {Role.CEO, Role.CTO} else 403
    assert client_for(make_user(role)).get("/api/v1/team/members").status_code == expected


def test_team_routes_are_closed_to_project_managers(make_user, client_for, project) -> None:  # type: ignore[no-untyped-def]
    pm = client_for(make_user((Role.PROJECT, ScopeType.PROJECT, project["id"])))
    assert pm.get(f"/api/v1/team/allocations?project={project['id']}").status_code == 403
    assert pm.post("/api/v1/team/allocations", {}, format="json").status_code == 403


def test_rate_history_and_effective_rate(api, make_user) -> None:  # type: ignore[no-untyped-def]
    person = make_user()
    today = timezone.localdate()
    assert _rate(api, person, "20", valid_from=(today - timedelta(days=60)).isoformat()).status_code == 201
    assert _rate(api, person, "30", valid_from=(today + timedelta(days=30)).isoformat()).status_code == 201
    detail = api.get(f"/api/v1/team/members/{person.id}").json()
    assert detail["rate"]["hourly_cost"] == "20.00"  # La de dentro de 30 días aún no rige.
    assert [r["hourly_cost"] for r in detail["rates"]] == ["30.00", "20.00"]

    # Misma fecha: reemplaza y queda en auditoría.
    assert _rate(api, person, "22", valid_from=(today - timedelta(days=60)).isoformat()).status_code == 201
    detail = api.get(f"/api/v1/team/members/{person.id}").json()
    assert detail["rate"]["hourly_cost"] == "22.00"
    replaced = AuditEvent.objects.filter(action="team.rate.set").order_by("-occurred_at").first()
    assert replaced is not None
    assert replaced.changes["replaced"]["hourly_cost"] == "20.00"


def test_allocation_grants_access_and_ending_revokes_it(api, make_user, client_for, project) -> None:  # type: ignore[no-untyped-def]
    person = make_user()
    person_api = client_for(person)
    assert person_api.get(f"/api/v1/projects/{project['id']}").status_code in {403, 404}

    response = _allocate(api, person, project)
    assert response.status_code == 201, response.json()
    allocation = response.json()
    assert allocation["grants_access"] is True
    assert person_api.get(f"/api/v1/projects/{project['id']}").status_code == 200
    assert RoleAssignment.objects.filter(
        user=person, role=Role.DEVELOPER, scope_type=ScopeType.PROJECT, revoked_at__isnull=True
    ).exists()

    ended = _end(api, allocation)
    assert ended.status_code == 200, ended.json()
    assert ended.json()["status"] == "ENDED"
    assert person_api.get(f"/api/v1/projects/{project['id']}").status_code in {403, 404}
    assert AuditEvent.objects.filter(action="access.role.revoked", changes__via="team").count() == 1


def test_allocation_with_end_date_expires_the_role(api, make_user, project) -> None:  # type: ignore[no-untyped-def]
    person = make_user()
    end = timezone.localdate() + timedelta(days=10)
    assert _allocate(api, person, project, end_date=end.isoformat()).status_code == 201
    assignment = RoleAssignment.objects.get(user=person, revoked_at__isnull=True)
    assert assignment.valid_until is not None
    assert timezone.localtime(assignment.valid_until).date() == end + timedelta(days=1)


def test_existing_access_is_kept_and_not_revoked(api, make_user, project, companies) -> None:  # type: ignore[no-untyped-def]
    person = make_user((Role.DEVELOPER, ScopeType.COMPANY, companies["llc"].id))
    response = _allocate(api, person, project)
    assert response.status_code == 201
    allocation = response.json()
    assert allocation["grants_access"] is False
    assert _end(api, allocation).status_code == 200
    assert RoleAssignment.objects.filter(user=person, revoked_at__isnull=True).count() == 1


def test_monthly_cost_uses_override_or_person_rate(api, make_user, project) -> None:  # type: ignore[no-untyped-def]
    person = make_user()
    _rate(api, person, "25")
    allocation = _allocate(api, person, project, monthly_hours="80").json()
    assert (allocation["hourly_cost"], allocation["monthly_cost"], allocation["cost_source"]) == (
        "25.00",
        "2000.00",
        "person",
    )

    edited = api.patch(
        f"/api/v1/team/allocations/{allocation['id']}",
        {
            "monthly_hours": "40",
            "end_date": None,
            "hourly_cost_override": "100000",
            "override_currency": "COP",
            "notes": "",
        },
        format="json",
        HTTP_IF_MATCH=f'"{allocation["version"]}"',
    )
    assert edited.status_code == 200, edited.json()
    body = edited.json()
    assert (body["hourly_cost"], body["currency"], body["monthly_cost"]) == ("100000.00", "COP", "4000000.00")

    overview = api.get("/api/v1/team/members").json()
    row = next(m for m in overview["members"] if m["id"] == str(person.id))
    assert row["allocated_hours"] == "40.00"
    assert row["monthly_cost"] == [{"currency": "COP", "amount": "4000000.00"}]
    assert float(overview["month_capacity_hours"]) > 0


def test_override_needs_cost_and_currency(api, make_user, project) -> None:  # type: ignore[no-untyped-def]
    response = _allocate(api, make_user(), project, hourly_cost_override="30")
    assert response.status_code == 422


def test_one_active_allocation_per_project(api, make_user, project) -> None:  # type: ignore[no-untyped-def]
    person = make_user()
    assert _allocate(api, person, project).status_code == 201
    assert _allocate(api, person, project).status_code == 409
    assert Allocation.objects.filter(user=person).count() == 1


def test_team_needs_global_scope(make_user, client_for, project) -> None:  # type: ignore[no-untyped-def]
    cto = make_user((Role.CTO, ScopeType.COMPANY, project["company"]))
    assert _allocate(client_for(cto), make_user(), project).status_code == 403


def test_c_level_can_log_own_hours_without_new_role(api, ceo, project) -> None:  # type: ignore[no-untyped-def]
    response = _allocate(api, ceo, project, team_role_id=str(TeamRole.objects.get(name="CEO").id))
    assert response.status_code == 201
    assert response.json()["grants_access"] is False  # El CEO ya ve todo: no se crea un rol.


_PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64


def _photo_upload():  # type: ignore[no-untyped-def]
    return {"photo": SimpleUploadedFile("yo.png", _PNG, content_type="image/png")}


def test_anyone_changes_and_removes_own_photo(make_user, client_for) -> None:  # type: ignore[no-untyped-def]
    dev = make_user(Role.DEVELOPER)
    me = client_for(dev)
    assert me.get("/api/v1/team/me/photo").json() == {"has_photo": False, "photo_version": ""}
    response = me.post(f"/api/v1/team/members/{dev.id}/photo", _photo_upload(), format="multipart")
    assert response.status_code == 201, response.json()
    assert set(response.json()) == {"has_photo", "photo_version"}  # Sin costos ni carga de Administración
    assert me.get("/api/v1/team/me/photo").json()["has_photo"] is True
    assert AuditEvent.objects.filter(action="team.photo.set", actor_id=dev.id).exists()
    assert me.delete(f"/api/v1/team/members/{dev.id}/photo").status_code == 204
    assert me.get("/api/v1/team/me/photo").json()["has_photo"] is False


def test_nobody_changes_someone_elses_photo_except_c_level(make_user, client_for, api) -> None:  # type: ignore[no-untyped-def]
    dev, other = make_user(Role.DEVELOPER), make_user(Role.DEVELOPER)
    url = f"/api/v1/team/members/{other.id}/photo"
    assert client_for(dev).post(url, _photo_upload(), format="multipart").status_code == 403
    assert api.post(url, _photo_upload(), format="multipart").status_code == 201
    assert client_for(dev).delete(url).status_code == 403


def test_stale_version_is_rejected(api, make_user, project) -> None:  # type: ignore[no-untyped-def]
    allocation = _allocate(api, make_user(), project).json()
    response = api.post(f"/api/v1/team/allocations/{allocation['id']}/end", {}, format="json", HTTP_IF_MATCH='"99"')
    assert response.status_code == 412


def _patch_allocation(client, allocation: dict[str, Any], **extra: Any):  # type: ignore[no-untyped-def]
    body = {
        "monthly_hours": "80",
        "end_date": None,
        "hourly_cost_override": None,
        "override_currency": "",
        "notes": "",
        **extra,
    }
    return client.patch(
        f"/api/v1/team/allocations/{allocation['id']}",
        body,
        format="json",
        HTTP_IF_MATCH=f'"{allocation["version"]}"',
    )


def test_changing_allocation_validity_requires_recent_auth(api, ceo, make_user, client_for, project) -> None:  # type: ignore[no-untyped-def]
    person = make_user()
    allocation = _allocate(api, person, project).json()
    end = (timezone.localdate() + timedelta(days=30)).isoformat()
    stale = client_for(ceo, auth_age=timedelta(minutes=30))

    response = _patch_allocation(stale, allocation, end_date=end)
    assert response.status_code == 401
    assert response.json()["type"].endswith("/reauthentication-required")
    assert RoleAssignment.objects.get(user=person, revoked_at__isnull=True).valid_until is None

    # Editar solo horas o notas no toca la vigencia del rol: no exige sesión reciente.
    assert _patch_allocation(stale, allocation, notes="ajuste").status_code == 200

    fresh = _patch_allocation(api, allocation | {"version": allocation["version"] + 1}, end_date=end)
    assert fresh.status_code == 200, fresh.json()
    event = AuditEvent.objects.filter(action="team.allocation.updated").order_by("-occurred_at").first()
    assert event is not None
    assert event.changes["before"]["role_valid_until"] is None
    assert event.changes["after"]["role_valid_until"] is not None


def test_nobody_edits_their_own_allocation(api, ceo, client_for, project) -> None:  # type: ignore[no-untyped-def]
    allocation = _allocate(api, ceo, project).json()
    assert _patch_allocation(api, allocation, notes="mía").status_code == 403
    assert Allocation.objects.get(id=allocation["id"]).notes == ""

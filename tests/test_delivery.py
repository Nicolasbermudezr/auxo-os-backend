"""Clientes, proyectos y funcionalidades: autorización por alcance, numeración, concurrencia y transiciones."""

from __future__ import annotations

from typing import Any

import pytest

from auxo.access.roles import Role, ScopeType
from auxo.audit.models import AuditEvent
from auxo.delivery.models import Client, Feature, FeatureStatusChange, Project
from auxo.events.models import OutboxEvent

pytestmark = pytest.mark.django_db

ALL_ROLES = list(Role)


@pytest.fixture
def ceo(make_user):  # type: ignore[no-untyped-def]
    return make_user(Role.CEO)


@pytest.fixture
def setup(ceo, companies, client_for) -> dict[str, Any]:  # type: ignore[no-untyped-def]
    """Un cliente y un proyecto en cada sociedad, creados por el CEO vía API."""
    api = client_for(ceo)
    out: dict[str, Any] = {"api": api}
    for key, company in companies.items():
        client = api.post("/api/v1/clients", {"company_id": str(company.id), "name": f"Cliente {key}"}, format="json")
        assert client.status_code == 201, client.json()
        project = api.post(
            "/api/v1/projects",
            {
                "company_id": str(company.id),
                "client_id": client.json()["id"],
                "name": f"Proyecto {key}",
                "code": f"P{key.upper()}",
                "billing_model": "FIXED_PRICE",
                "currency": company.default_currency,
            },
            format="json",
        )
        assert project.status_code == 201, project.json()
        out[key] = project.json()
    return out


def _feature(api, project_id: str, **extra: Any):  # type: ignore[no-untyped-def]
    body = {"title": "Exportar reporte", "source_channel": "WHATSAPP", **extra}
    return api.post(f"/api/v1/projects/{project_id}/features", body, format="json")


def _transition(api, feature: dict[str, Any], to: str, note: str = ""):  # type: ignore[no-untyped-def]
    return api.post(
        f"/api/v1/features/{feature['id']}/transitions",
        {"to": to, "note": note},
        format="json",
        HTTP_IF_MATCH=f'"{feature["version"]}"',
    )


# --- Clientes y proyectos -----------------------------------------------------------------------


@pytest.mark.parametrize("role", ALL_ROLES)
def test_create_client_matrix(role, make_user, client_for, companies) -> None:  # type: ignore[no-untyped-def]
    expected = 201 if role == Role.CEO else 403
    body = {"company_id": str(companies["llc"].id), "name": "ACME"}
    assert client_for(make_user(role)).post("/api/v1/clients", body, format="json").status_code == expected


@pytest.mark.parametrize("role", ALL_ROLES)
def test_create_project_matrix(role, make_user, client_for, setup, companies) -> None:  # type: ignore[no-untyped-def]
    expected = 201 if role in {Role.CEO, Role.CTO} else 403
    client = Client.objects.get(name="Cliente llc")
    body = {
        "company_id": str(companies["llc"].id),
        "client_id": str(client.id),
        "name": "Nuevo",
        "code": "NEW",
        "billing_model": "HOURLY",
        "currency": "USD",
    }
    assert client_for(make_user(role)).post("/api/v1/projects", body, format="json").status_code == expected


def test_duplicate_client_name_is_conflict(ceo, client_for, companies) -> None:  # type: ignore[no-untyped-def]
    api = client_for(ceo)
    body = {"company_id": str(companies["llc"].id), "name": "ACME"}
    assert api.post("/api/v1/clients", body, format="json").status_code == 201
    assert api.post("/api/v1/clients", {**body, "name": "acme"}, format="json").status_code == 409


def test_project_client_must_belong_to_same_company(ceo, client_for, setup, companies) -> None:  # type: ignore[no-untyped-def]
    sas_client = Client.objects.get(name="Cliente sas")
    body = {
        "company_id": str(companies["llc"].id),
        "client_id": str(sas_client.id),
        "name": "Cruzado",
        "code": "CROSS",
        "billing_model": "HOURLY",
        "currency": "USD",
    }
    assert client_for(ceo).post("/api/v1/projects", body, format="json").status_code == 422


def test_unknown_fields_rejected(ceo, client_for, companies) -> None:  # type: ignore[no-untyped-def]
    body = {"company_id": str(companies["llc"].id), "name": "ACME", "status": "INACTIVE"}
    assert client_for(ceo).post("/api/v1/clients", body, format="json").status_code == 400


def test_project_visibility_by_scope(make_user, client_for, setup, companies) -> None:  # type: ignore[no-untyped-def]
    llc_project = setup["llc"]["id"]
    cto_sas = make_user((Role.CTO, ScopeType.COMPANY, companies["sas"].id))
    dev_llc = make_user((Role.DEVELOPER, ScopeType.PROJECT, llc_project))

    codes = [p["code"] for p in client_for(cto_sas).get("/api/v1/projects").json()["results"]]
    assert codes == ["PSAS"]
    codes = [p["code"] for p in client_for(dev_llc).get("/api/v1/projects").json()["results"]]
    assert codes == ["PLLC"]
    # Fuera de alcance: 404 (no se revela la existencia)
    assert client_for(cto_sas).get(f"/api/v1/projects/{llc_project}").status_code == 404
    assert client_for(dev_llc).get(f"/api/v1/projects/{setup['sas']['id']}").status_code == 404
    # Con rol de proyecto ve la sociedad del proyecto
    names = [c["short_name"] for c in client_for(dev_llc).get("/api/v1/companies").json()]
    assert names == ["AUXO LLC"]


def test_invalid_query_uuid_is_400(ceo, client_for, setup) -> None:  # type: ignore[no-untyped-def]
    assert client_for(ceo).get("/api/v1/projects?company_id=nope").status_code == 400


def test_project_patch_requires_if_match(ceo, client_for, setup) -> None:  # type: ignore[no-untyped-def]
    api = client_for(ceo)
    url = f"/api/v1/projects/{setup['llc']['id']}"
    assert api.patch(url, {"name": "Renombrado"}, format="json").status_code == 428
    assert api.patch(url, {"name": "Renombrado"}, format="json", HTTP_IF_MATCH='"99"').status_code == 412
    ok = api.patch(url, {"name": "Renombrado"}, format="json", HTTP_IF_MATCH='"1"')
    assert ok.status_code == 200
    assert ok["ETag"] == '"2"'
    # La versión anterior ya no sirve
    assert api.patch(url, {"name": "Otro"}, format="json", HTTP_IF_MATCH='"1"').status_code == 412


def test_project_role_cannot_manage_project(make_user, client_for, setup) -> None:  # type: ignore[no-untyped-def]
    pm = make_user((Role.PROJECT, ScopeType.PROJECT, setup["llc"]["id"]))
    url = f"/api/v1/projects/{setup['llc']['id']}"
    response = client_for(pm).patch(url, {"name": "Otro nombre"}, format="json", HTTP_IF_MATCH='"1"')
    assert response.status_code == 403


def test_role_grant_on_unknown_project_rejected(ceo, make_user, client_for) -> None:  # type: ignore[no-untyped-def]
    target = make_user()
    body = {"role": "DEVELOPER", "scope_type": "PROJECT", "scope_id": "01900000-0000-7000-8000-000000000000"}
    response = client_for(ceo).post(f"/api/v1/users/{target.id}/role-assignments", body, format="json")
    assert response.status_code == 403


# --- Funcionalidades ----------------------------------------------------------------------------


def test_feature_numbering_per_project(ceo, client_for, setup) -> None:  # type: ignore[no-untyped-def]
    api = client_for(ceo)
    numbers = [_feature(api, setup["llc"]["id"]).json()["number"] for _ in range(3)]
    assert numbers == [1, 2, 3]
    assert _feature(api, setup["sas"]["id"]).json()["number"] == 1


@pytest.mark.parametrize("role", ALL_ROLES)
def test_create_feature_matrix(role, make_user, client_for, setup) -> None:  # type: ignore[no-untyped-def]
    project_id = setup["llc"]["id"]
    scope = ScopeType.GLOBAL if role in {Role.CEO, Role.CTO, Role.PLATFORM_ADMIN} else ScopeType.PROJECT
    user = make_user((role, scope, None if scope == ScopeType.GLOBAL else project_id))
    expected = {Role.CEO: 201, Role.CTO: 201, Role.PROJECT: 201, Role.PLATFORM_ADMIN: 403}.get(role, 403)
    assert _feature(client_for(user), project_id).status_code == expected


def test_feature_outside_scope_is_404(make_user, client_for, ceo, setup) -> None:  # type: ignore[no-untyped-def]
    feature = _feature(client_for(ceo), setup["sas"]["id"]).json()
    dev_llc = make_user((Role.DEVELOPER, ScopeType.PROJECT, setup["llc"]["id"]))
    api = client_for(dev_llc)
    assert api.get(f"/api/v1/features/{feature['id']}").status_code == 404
    assert api.get(f"/api/v1/features/{feature['id']}/history").status_code == 404
    assert _feature(api, setup["sas"]["id"]).status_code == 404


def test_feature_not_in_active_project(ceo, client_for, setup) -> None:  # type: ignore[no-untyped-def]
    api = client_for(ceo)
    api.patch(f"/api/v1/projects/{setup['llc']['id']}", {"status": "ON_HOLD"}, format="json", HTTP_IF_MATCH='"1"')
    assert _feature(api, setup["llc"]["id"]).status_code == 422


def test_future_requested_at_rejected(ceo, client_for, setup) -> None:  # type: ignore[no-untyped-def]
    response = _feature(client_for(ceo), setup["llc"]["id"], requested_at="2999-01-01T00:00:00Z")
    assert response.status_code == 422


def test_full_delivery_flow_with_role_separation(make_user, client_for, ceo, setup) -> None:  # type: ignore[no-untyped-def]
    project_id = setup["llc"]["id"]
    pm = client_for(make_user((Role.PROJECT, ScopeType.PROJECT, project_id)))
    dev = client_for(make_user((Role.DEVELOPER, ScopeType.PROJECT, project_id)))
    qa = client_for(make_user((Role.QA, ScopeType.PROJECT, project_id)))
    boss = client_for(ceo)

    feature = _feature(pm, project_id).json()
    feature = _transition(pm, feature, "ESTIMATING").json()
    # Los pasos de precio los hará el módulo de precios; por API no se permiten.
    assert _transition(boss, feature, "PRICE_APPROVED").status_code == 422
    Feature.objects.filter(id=feature["id"]).update(status="PRICE_APPROVED")
    feature = boss.get(f"/api/v1/features/{feature['id']}").json()

    # Aceptación del cliente: solo Dirección y con evidencia
    assert _transition(pm, feature, "CLIENT_ACCEPTED", "ok por correo").status_code == 403
    assert _transition(boss, feature, "CLIENT_ACCEPTED").status_code == 422
    feature = _transition(boss, feature, "CLIENT_ACCEPTED", "Correo del cliente 12/11").json()
    feature = _transition(pm, feature, "IN_PROGRESS").json()

    # El desarrollador no puede aprobar QA; QA sí
    feature = _transition(dev, feature, "IN_QA").json()
    assert _transition(dev, feature, "DELIVERED").status_code == 403
    feature = _transition(qa, feature, "IN_PROGRESS", "Falla el filtro de fechas").json()
    feature = _transition(dev, feature, "IN_QA").json()
    feature = _transition(qa, feature, "DELIVERED").json()
    feature = _transition(pm, feature, "CLOSED").json()
    assert feature["status"] == "CLOSED"

    history = boss.get(f"/api/v1/features/{feature['id']}/history").json()
    assert [h["to_status"] for h in history][-3:] == ["IN_QA", "DELIVERED", "CLOSED"]
    assert FeatureStatusChange.objects.filter(feature_id=feature["id"]).count() == len(history)
    assert AuditEvent.objects.filter(action="delivery.feature.transitioned", entity_id=feature["id"]).count() == 8
    assert OutboxEvent.objects.filter(event_type="delivery.feature_status_changed").count() == 8

    # Estado final: no editable
    response = pm.patch(
        f"/api/v1/features/{feature['id']}", {"title": "Nuevo"}, format="json", HTTP_IF_MATCH=f'"{feature["version"]}"'
    )
    assert response.status_code == 422


def test_transition_stale_version(ceo, client_for, setup) -> None:  # type: ignore[no-untyped-def]
    api = client_for(ceo)
    feature = _feature(api, setup["llc"]["id"]).json()
    assert _transition(api, feature, "ESTIMATING").status_code == 200
    assert _transition(api, feature, "CANCELLED", "duplicada").status_code == 412


def test_available_transitions_reflect_role(make_user, client_for, ceo, setup) -> None:  # type: ignore[no-untyped-def]
    project_id = setup["llc"]["id"]
    feature = _feature(client_for(ceo), project_id).json()
    dev = client_for(make_user((Role.DEVELOPER, ScopeType.PROJECT, project_id)))
    detail = dev.get(f"/api/v1/features/{feature['id']}").json()
    assert detail["available_transitions"] == []
    assert detail["can_edit"] is False
    options = {
        t["to"] for t in client_for(ceo).get(f"/api/v1/features/{feature['id']}").json()["available_transitions"]
    }
    assert options == {"ESTIMATING", "CANCELLED"}


def test_owner_must_be_active_user(ceo, make_user, client_for, setup) -> None:  # type: ignore[no-untyped-def]
    suspended = make_user(status="SUSPENDED")
    response = _feature(client_for(ceo), setup["llc"]["id"], owner_id=str(suspended.id))
    assert response.status_code == 422
    assert Project.objects.get(id=setup["llc"]["id"]).next_feature_number == 1

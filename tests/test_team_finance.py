"""Finanzas del equipo: roles con tarifa de venta, ajustes por persona y proyecto, tasa USD/COP (de referencia y
de cierre del pago en Honorarios) y márgenes en USD. Solo C-level."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any

import pytest
from django.utils import timezone

from auxo.access.roles import Role
from auxo.audit.models import AuditEvent
from auxo.delivery.models import Project, Task
from auxo.fees.models import FeeInvoice
from auxo.team.models import MemberFinance, TeamRole

pytestmark = pytest.mark.django_db

T = "/api/v1/team"


@pytest.fixture
def ctx(make_user, client_for, companies) -> dict[str, Any]:  # type: ignore[no-untyped-def]
    ceo_user = make_user(Role.CEO)
    cto_user = make_user(Role.CTO, email="cto@auxo.co")
    ceo = client_for(ceo_user)
    client = ceo.post("/api/v1/clients", {"company_id": str(companies["llc"].id), "name": "ACME"}, format="json")
    project = ceo.post(
        "/api/v1/projects",
        {
            "company_id": str(companies["llc"].id),
            "client_id": client.json()["id"],
            "name": "Portal",
            "code": "ACME-01",
            "billing_model": "HOURLY",
            "currency": "USD",
        },
        format="json",
    ).json()
    dev = make_user(Role.DEVELOPER, email="dev@auxo.co")
    return {
        "ceo": ceo,
        "ceo_user": ceo_user,
        "cto": client_for(cto_user),
        "cto_user": cto_user,
        "dev": dev,
        "dev_api": client_for(dev),
        "project": project,
    }


def _role(api, name: str = "Desarrollador Senior", margin: str | None = "60", **extra: Any) -> dict[str, Any]:  # type: ignore[no-untyped-def]
    body = {"name": name, "target_margin_pct": margin, "project_access": "DEVELOPER", **extra}
    response = api.post(f"{T}/roles", body, format="json")
    assert response.status_code == 201, response.json()
    return response.json()  # type: ignore[no-any-return]


def _dev_backend() -> str | None:
    """Rol para asignar al dev: el suyo (None = el principal) si ya tiene; si no, Dev Backend."""
    if MemberFinance.objects.filter(team_role__isnull=False).exists():
        return None
    return str(TeamRole.objects.get(name="Dev Backend").id)


def _finance(api, user, role_id: str | None, version: int = 0, margin: str | None = None):  # type: ignore[no-untyped-def]
    body = {"team_role_id": role_id, "target_margin_pct": margin}
    return api.put(f"{T}/members/{user.id}/finance", body, format="json", HTTP_IF_MATCH=f'"{version}"')


def _member(api, user) -> dict[str, Any]:  # type: ignore[no-untyped-def]
    response = api.get(f"{T}/finance?user={user.id}")
    assert response.status_code == 200, response.json()
    return response.json()["members"][0]  # type: ignore[no-any-return]


def _allocate(ctx: dict[str, Any], **extra: Any) -> dict[str, Any]:
    body = {
        "user_id": str(ctx["dev"].id),
        "project_id": ctx["project"]["id"],
        "team_role_id": _dev_backend(),
        "monthly_hours": "100",
        "start_date": timezone.localdate().replace(day=1).isoformat(),
        **extra,
    }
    response = ctx["ceo"].post(f"{T}/allocations", body, format="json")
    assert response.status_code == 201, response.json()
    return response.json()  # type: ignore[no-any-return]


def _cost(ctx: dict[str, Any], cost: str, currency: str) -> None:
    body = {"hourly_cost": cost, "currency": currency, "valid_from": timezone.localdate().replace(day=1).isoformat()}
    assert ctx["ceo"].post(f"{T}/members/{ctx['dev'].id}/rates", body, format="json").status_code == 201


def test_only_ceo_sees_or_changes_team_finance(ctx) -> None:  # type: ignore[no-untyped-def]
    role = _role(ctx["ceo"])
    for api in (ctx["dev_api"], ctx["cto"]):
        for path in ("finance", "roles", "fx", "client-rates"):
            assert api.get(f"{T}/{path}").status_code == 403
        body = {"name": "x", "target_margin_pct": "40", "project_access": "DEVELOPER"}
        assert api.post(f"{T}/roles", body, format="json").status_code == 403
        assert _finance(api, ctx["dev"], role["id"]).status_code == 403
        assert api.put(f"{T}/fx/2026-12", {"usd_cop": "4000"}, format="json").status_code == 403
    assert ctx["ceo"].get(f"{T}/finance").status_code == 200


def test_cto_assigns_people_without_seeing_costs(ctx) -> None:  # type: ignore[no-untyped-def]
    _cost(ctx, "20", "USD")
    allocation = _allocate(ctx, hourly_cost_override="25", override_currency="USD")
    cto = ctx["cto"]
    # El CTO no registra costos ni pone costos o tarifas propios a una asignación.
    body = {"hourly_cost": "30", "currency": "USD", "valid_from": timezone.localdate().isoformat()}
    assert cto.post(f"{T}/members/{ctx['dev'].id}/rates", body, format="json").status_code == 403
    team = cto.get(f"{T}/allocations?project={ctx['project']['id']}").json()
    row = team["allocations"][0]
    assert team["can_see_costs"] is False
    for key in ("hourly_cost", "hourly_cost_override", "monthly_cost"):
        assert row[key] is None
    assert team["monthly_cost"] == []
    detail = cto.get(f"{T}/members/{ctx['dev'].id}").json()
    assert detail["rate"] is None
    assert detail["rates"] == []
    # Edita horas sin tocar el costo propio que puso el CEO.
    patch = {"monthly_hours": "60", "end_date": None, "hourly_cost_override": None, "override_currency": ""}
    updated = cto.patch(
        f"{T}/allocations/{allocation['id']}", patch, format="json", HTTP_IF_MATCH=f'"{allocation["version"]}"'
    )
    assert updated.status_code == 200, updated.json()
    ceo_view = ctx["ceo"].get(f"{T}/allocations?project={ctx['project']['id']}").json()["allocations"][0]
    assert ceo_view["monthly_hours"] == "60.00"
    assert ceo_view["hourly_cost_override"] == "25.00"
    patch["hourly_cost_override"], patch["override_currency"] = "1", "USD"
    denied = cto.patch(f"{T}/allocations/{allocation['id']}", patch, format="json", HTTP_IF_MATCH='"2"')
    assert denied.status_code == 403


def test_client_rate_card_takes_precedence_over_person_and_role(ctx) -> None:  # type: ignore[no-untyped-def]
    role = _role(ctx["ceo"])
    _finance(ctx["ceo"], ctx["dev"], role["id"])
    _finance(ctx["ceo"], ctx["dev"], role["id"], version=1, margin="50")
    _cost(ctx, "20", "USD")
    _allocate(ctx)
    client_id = ctx["project"]["client"]
    url = f"{T}/client-rates/{client_id}/{role['id']}"
    body = {"bill_rate": "80", "bill_currency": "USD"}
    assert ctx["ceo"].put(url, body, format="json", HTTP_IF_MATCH='"0"').status_code == 200
    assert ctx["ceo"].put(url, body, format="json", HTTP_IF_MATCH='"0"').status_code == 412
    rates = ctx["ceo"].get(f"{T}/client-rates").json()
    card = next(c for c in rates["clients"] if c["id"] == client_id)
    assert card["rates"][0]["bill_rate"] == "80.00"
    row = _member(ctx["ceo"], ctx["dev"])["allocations"][0]
    assert row["bill"] == {"amount": "80.00", "currency": "USD", "source": "client"}
    assert row["margin_hour_usd"] == "60.00"
    assert AuditEvent.objects.filter(action="team.client_rate.set").exists()
    assert ctx["ceo"].delete(url, HTTP_IF_MATCH='"1"').status_code == 204
    # Sin tarifa del cliente vuelve la venta calculada: 20 / (1 - 0,50) = 40 con el margen propio.
    back = _member(ctx["ceo"], ctx["dev"])["allocations"][0]["bill"]
    assert back == {"amount": "40.00", "currency": "USD", "source": "person"}


def test_role_names_are_unique_and_editable(ctx) -> None:  # type: ignore[no-untyped-def]
    role = _role(ctx["ceo"])
    dup = {"name": "desarrollador senior", "target_margin_pct": "40", "project_access": "DEVELOPER"}
    assert ctx["ceo"].post(f"{T}/roles", dup, format="json").status_code == 409
    body = {"name": "Dev Senior", "target_margin_pct": "35", "project_access": "QA", "is_active": True}
    updated = ctx["ceo"].put(f"{T}/roles/{role['id']}", body, format="json", HTTP_IF_MATCH='"1"')
    assert updated.status_code == 200
    assert updated.json()["target_margin_pct"] == "35.00"
    assert ctx["ceo"].put(f"{T}/roles/{role['id']}", body, format="json", HTTP_IF_MATCH='"1"').status_code == 412
    assert AuditEvent.objects.filter(action="team.role.updated").exists()


def test_margin_usd_cost_role_margin(ctx) -> None:  # type: ignore[no-untyped-def]
    role = _role(ctx["ceo"], margin="60")
    assert _finance(ctx["ceo"], ctx["dev"], role["id"]).status_code == 200
    _cost(ctx, "20", "USD")
    _allocate(ctx)
    member = _member(ctx["ceo"], ctx["dev"])
    assert member["team_role"] == {"id": role["id"], "name": "Desarrollador Senior", "target_margin_pct": "60.00"}
    assert (member["target_margin_pct"], member["margin_source"], member["own_margin_pct"]) == ("60.00", "role", None)
    # 20 / (1 - 0,60) = 50.
    assert member["bill"] == {"amount": "50.00", "currency": "USD", "source": "role"}
    assert member["margin_hour_usd"] == "30.00"
    assert member["margin_pct"] == "60.0"
    row = member["allocations"][0]
    assert row["revenue_usd"] == "5000.00"
    assert row["cost_month_usd"] == "2000.00"
    assert row["margin_month_usd"] == "3000.00"


def test_person_and_project_overrides_take_precedence(ctx) -> None:  # type: ignore[no-untyped-def]
    role = _role(ctx["ceo"])
    _finance(ctx["ceo"], ctx["dev"], role["id"])
    assert _finance(ctx["ceo"], ctx["dev"], role["id"], version=1, margin="50").status_code == 200
    _cost(ctx, "20", "USD")
    _allocate(ctx, bill_rate_override="70", bill_override_currency="USD")
    member = _member(ctx["ceo"], ctx["dev"])
    assert member["bill"]["source"] == "person"
    assert member["bill"]["amount"] == "40.00"
    assert member["allocations"][0]["bill"] == {"amount": "70.00", "currency": "USD", "source": "allocation"}
    assert member["allocations"][0]["margin_hour_usd"] == "50.00"
    bad = _allocate_raw(ctx, bill_rate_override="70", bill_override_currency="")
    assert bad.status_code == 422


def _allocate_raw(ctx: dict[str, Any], **extra: Any):  # type: ignore[no-untyped-def]
    other = (
        ctx["ceo"]
        .post(
            "/api/v1/projects",
            {
                "company_id": ctx["project"]["company"],
                "client_id": ctx["project"]["client"],
                "name": "Otro",
                "code": "ACME-02",
                "billing_model": "HOURLY",
                "currency": "USD",
            },
            format="json",
        )
        .json()
    )
    body = {
        "user_id": str(ctx["dev"].id),
        "project_id": other["id"],
        "team_role_id": _dev_backend(),
        "monthly_hours": "10",
        "start_date": timezone.localdate().isoformat(),
        **extra,
    }
    return ctx["ceo"].post(f"{T}/allocations", body, format="json")


def test_cop_cost_uses_reference_rate_then_payment_rate(ctx) -> None:  # type: ignore[no-untyped-def]
    role = _role(ctx["ceo"], margin="50")
    _finance(ctx["ceo"], ctx["dev"], role["id"])
    _cost(ctx, "80000", "COP")
    _allocate(ctx)
    month = timezone.localdate().strftime("%Y-%m")

    member = _member(ctx["ceo"], ctx["dev"])
    assert member["needs_fx"] is True
    assert member["margin_hour_usd"] is None

    assert ctx["ceo"].put(f"{T}/fx/{month}", {"usd_cop": "400"}, format="json").status_code == 422
    assert ctx["ceo"].put(f"{T}/fx/{month}", {"usd_cop": "4000"}, format="json").status_code == 200
    member = _member(ctx["ceo"], ctx["dev"])
    assert member["fx"] == {"rate": "4000.00", "source": "reference"}
    assert member["cost_usd"] == "20.00"
    assert member["margin_hour_usd"] == "20.00"

    # El pago del mes se cierra a 3.200: los márgenes pasan a usar esa tasa real.
    invoice = _approved_invoice(ctx, amount="8000000.00")
    paid = ctx["ceo"].post(
        f"/api/v1/fees/invoices/{invoice.id}/payment",
        {"paid_on": timezone.localdate().isoformat(), "fx_usd_cop": "3200"},
        format="json",
        HTTP_IF_MATCH=f'"{invoice.version}"',
    )
    assert paid.status_code == 200, paid.json()
    assert paid.json()["paid_amount_usd"] == "2500.00"
    member = _member(ctx["ceo"], ctx["dev"])
    assert member["fx"] == {"rate": "3200.00", "source": "payment"}
    assert member["cost_usd"] == "25.00"
    fx = ctx["ceo"].get(f"{T}/fx").json()
    assert fx["payments"][0]["fx_usd_cop"] == "3200.00"
    assert fx["reference"][0]["month"] == month


def _approved_invoice(ctx: dict[str, Any], amount: str, currency: str = "COP") -> FeeInvoice:
    today = timezone.localdate()
    first = today.replace(day=1)
    return FeeInvoice.objects.create(
        user=ctx["dev"],
        period_start=first,
        period_end=max(first, today),
        total_hours=Decimal("160"),
        amount_requested=Decimal(amount),
        currency=currency,
        document_key="fees/x.pdf",
        document_name="cuenta.pdf",
        document_content_type="application/pdf",
        document_size=100,
        document_sha256="0" * 64,
        timeoff_hours_off=Decimal("0"),
        timeoff_hours_made_up=Decimal("0"),
        timeoff_pending_total=Decimal("0"),
        status=FeeInvoice.Status.APPROVED,
        approved_amount=Decimal(amount),
        reviewed_by=ctx["ceo_user"],
        reviewed_at=timezone.now(),
    )


def test_payment_rules(ctx) -> None:  # type: ignore[no-untyped-def]
    cop = _approved_invoice(ctx, amount="1000000.00")
    url = f"/api/v1/fees/invoices/{cop.id}/payment"
    today = timezone.localdate().isoformat()
    # COP sin tasa: rechazado. Quien cobra no puede registrar su propio pago.
    assert ctx["ceo"].post(url, {"paid_on": today}, format="json", HTTP_IF_MATCH='"1"').status_code == 422
    own = ctx["dev_api"].post(url, {"paid_on": today, "fx_usd_cop": "4000"}, format="json", HTTP_IF_MATCH='"1"')
    assert own.status_code == 403
    # El CTO valida honorarios, pero el pago y su tasa son costos: solo el CEO.
    cto = ctx["cto"].post(url, {"paid_on": today, "fx_usd_cop": "4000"}, format="json", HTTP_IF_MATCH='"1"')
    assert cto.status_code == 403
    assert "payment_fx_usd_cop" not in ctx["cto"].get(f"/api/v1/fees/invoices/{cop.id}").json()
    ok = ctx["ceo"].post(url, {"paid_on": today, "fx_usd_cop": "4000"}, format="json", HTTP_IF_MATCH='"1"')
    assert ok.status_code == 200
    # Quien cobra ve que está pagada, pero no la tasa interna.
    mine = ctx["dev_api"].get(f"/api/v1/fees/invoices/{cop.id}").json()
    assert mine["paid_on"] == today
    assert "payment_fx_usd_cop" not in mine
    assert AuditEvent.objects.filter(action="fees.invoice.paid").exists()

    usd = _approved_invoice(ctx, amount="2000.00", currency="USD")
    usd.period_start = date(2026, 1, 1)
    usd.period_end = date(2026, 1, 31)
    usd.save()
    paid = ctx["ceo"].post(
        f"/api/v1/fees/invoices/{usd.id}/payment",
        {"paid_on": today, "fx_usd_cop": "4000"},
        format="json",
        HTTP_IF_MATCH='"1"',
    )
    assert paid.status_code == 200
    assert paid.json()["payment_fx_usd_cop"] is None
    assert paid.json()["paid_amount_usd"] == "2000.00"


def test_default_roles_have_required_margin(ctx) -> None:  # type: ignore[no-untyped-def]
    roles = {r["name"]: r for r in ctx["ceo"].get(f"{T}/roles").json()}
    defaults = ("CEO", "CTO", "Project Manager", "Product Owner (PO)", "QA", "Dev Frontend", "Dev Backend")
    defaults += ("Dev Fullstack", "Designer", "DevOps", "IT Analyst")
    for name in defaults:
        assert roles[name]["target_margin_pct"] == "40.00"
        assert roles[name]["follows_default"] is True  # Siguen el margen por defecto (40 % inicial).
        assert "bill_rate" not in roles[name]
    # El margen propio del rol, si se pone, va de más de 0 a 95 %; el permiso en proyectos es obligatorio.
    for body in (
        {"name": "Data Engineer", "target_margin_pct": "30"},
        {"name": "ML", "target_margin_pct": "0", "project_access": "DEVELOPER"},
        {"name": "ML", "target_margin_pct": "96", "project_access": "DEVELOPER"},
    ):
        assert ctx["ceo"].post(f"{T}/roles", body, format="json").status_code in (400, 422)
    # El rol de la persona también es obligatorio.
    assert _finance(ctx["ceo"], ctx["dev"], None).status_code in (400, 422)
    # Ya no hay tarifa de venta fija por persona.
    body = {"team_role_id": roles["QA"]["id"], "bill_rate_override": "70", "bill_override_currency": "USD"}
    fixed = ctx["ceo"].put(f"{T}/members/{ctx['dev'].id}/finance", body, format="json", HTTP_IF_MATCH='"0"')
    assert fixed.status_code in (400, 422)


def test_default_margin_is_a_live_variable(ctx) -> None:  # type: ignore[no-untyped-def]
    url = f"{T}/default-margin"
    assert ctx["ceo"].get(url).json()["default_margin_pct"] == "40.00"
    # Rol sin margen propio: sigue el por defecto. Rol con margen propio: no cambia.
    follows = _role(ctx["ceo"], name="Data Engineer", margin=None)
    assert (follows["target_margin_pct"], follows["follows_default"]) == ("40.00", True)
    own = _role(ctx["ceo"], name="Arquitecto", margin="55")
    _cost(ctx, "30", "USD")
    assert _finance(ctx["ceo"], ctx["dev"], follows["id"]).status_code == 200
    assert _member(ctx["ceo"], ctx["dev"])["bill"]["amount"] == "50.00"  # 30 / (1 - 0,40)
    # Solo el CEO lo cambia; fuera de rango se rechaza.
    assert ctx["cto"].put(url, {"default_margin_pct": "30"}, format="json").status_code == 403
    assert ctx["cto"].get(url).status_code == 403
    assert ctx["ceo"].put(url, {"default_margin_pct": "0"}, format="json").status_code in (400, 422)
    changed = ctx["ceo"].put(url, {"default_margin_pct": "25"}, format="json")
    assert changed.status_code == 200, changed.json()
    assert changed.json()["default_margin_pct"] == "25.00"
    roles = {r["name"]: r for r in ctx["ceo"].get(f"{T}/roles").json()}
    assert roles["Data Engineer"]["target_margin_pct"] == "25.00"
    assert roles["Dev Backend"]["target_margin_pct"] == "25.00"
    assert roles["Arquitecto"]["target_margin_pct"] == own["target_margin_pct"] == "55.00"
    # La venta se recalcula de inmediato: 30 / (1 - 0,25) = 40.
    assert _member(ctx["ceo"], ctx["dev"])["bill"]["amount"] == "40.00"
    assert AuditEvent.objects.filter(action="team.default_margin.set").exists()


def test_bill_comes_from_cost_and_margin(ctx) -> None:  # type: ignore[no-untyped-def]
    role = _role(ctx["ceo"], margin="40")
    _cost(ctx, "30", "USD")
    _allocate(ctx)
    _allocate(ctx, hourly_cost_override="60", override_currency="USD", project_id=_second_project(ctx))
    assert _finance(ctx["ceo"], ctx["dev"], role["id"]).status_code == 200
    member = _member(ctx["ceo"], ctx["dev"])
    # 30 / (1 - 0,40) = 50: el margen en % sobre la venta es exactamente el del rol.
    assert member["bill"] == {"amount": "50.00", "currency": "USD", "source": "role"}
    assert member["margin_pct"] == "40.0"
    rows = {r["cost"]["amount"]: r for r in member["allocations"]}
    assert rows["60.00"]["bill"] == {"amount": "100.00", "currency": "USD", "source": "role"}
    assert rows["60.00"]["margin_pct"] == "40.0"
    # Margen propio de la persona: reemplaza el del rol.
    assert _finance(ctx["ceo"], ctx["dev"], role["id"], version=1, margin="25").status_code == 200
    member = _member(ctx["ceo"], ctx["dev"])
    assert (member["own_margin_pct"], member["target_margin_pct"], member["margin_source"]) == (
        "25.00",
        "25.00",
        "person",
    )
    assert member["bill"] == {"amount": "40.00", "currency": "USD", "source": "person"}
    # Fuera de rango se rechaza; vacío vuelve al del rol.
    assert _finance(ctx["ceo"], ctx["dev"], role["id"], version=2, margin="100").status_code in (400, 422)
    assert _finance(ctx["ceo"], ctx["dev"], role["id"], version=2).status_code == 200
    assert _member(ctx["ceo"], ctx["dev"])["bill"]["source"] == "role"
    assert AuditEvent.objects.filter(action="team.member_finance.set").count() == 3


def test_project_roles_are_the_global_roles(ctx) -> None:  # type: ignore[no-untyped-def]
    roles = {r["name"]: r for r in ctx["ceo"].get(f"{T}/roles").json()}
    names = ("CTO", "Project Manager", "QA", "Designer", "Dev Backend")
    access = {name: roles[name]["project_access"] for name in names}
    assert access == {
        "CTO": "PROJECT",
        "Project Manager": "PROJECT",
        "QA": "QA",
        "Designer": "DESIGN",
        "Dev Backend": "DEVELOPER",
    }
    # El CTO asigna: ve los roles activos, pero sin márgenes.
    options = ctx["cto"].get(f"{T}/role-options")
    assert options.status_code == 200
    assert {"id", "name", "project_access"} == set(options.json()[0])
    assert ctx["dev_api"].get(f"{T}/role-options").status_code == 403
    # Sin rol en la asignación ni rol en la persona: hay que elegirlo.
    body = {
        "user_id": str(ctx["dev"].id),
        "project_id": ctx["project"]["id"],
        "monthly_hours": "40",
        "start_date": timezone.localdate().isoformat(),
    }
    assert ctx["ceo"].post(f"{T}/allocations", body, format="json").status_code in (400, 422)
    # Sin rol en la asignación: se usa el principal de la persona (QA) y su permiso en el proyecto.
    finance = {"team_role_id": roles["QA"]["id"], "extra_role_ids": [roles["Project Manager"]["id"]]}
    url = f"{T}/members/{ctx['dev'].id}/finance"
    assert ctx["ceo"].put(url, finance, format="json", HTTP_IF_MATCH='"0"').status_code == 200
    created = ctx["ceo"].post(f"{T}/allocations", body, format="json")
    assert created.status_code == 201, created.json()
    assert created.json()["team_role"] == {"id": roles["QA"]["id"], "name": "QA"}
    assert created.json()["role"] == "QA"
    # Con otro de sus roles: manda ese (Project Manager → permiso PROJECT).
    other = ctx["cto"].post(
        f"{T}/allocations",
        {**body, "project_id": _second_project(ctx), "team_role_id": roles["Project Manager"]["id"]},
        format="json",
    )
    assert other.status_code == 201, other.json()
    assert (other.json()["role"], other.json()["team_role"]["name"]) == ("PROJECT", "Project Manager")
    detail = ctx["cto"].get(f"{T}/members/{ctx['dev'].id}").json()
    assert detail["team_role"] == {"id": roles["QA"]["id"], "name": "QA"}
    # El permiso en proyectos es obligatorio y válido al crear un rol.
    bad = {"name": "X", "target_margin_pct": "30", "project_access": "CEO"}
    assert ctx["ceo"].post(f"{T}/roles", bad, format="json").status_code in (400, 422)


def test_person_has_several_roles_and_is_assigned_with_one_of_them(ctx) -> None:  # type: ignore[no-untyped-def]
    roles = {r["name"]: r for r in ctx["ceo"].get(f"{T}/roles").json()}
    body = {"team_role_id": roles["Dev Backend"]["id"], "extra_role_ids": [roles["DevOps"]["id"], roles["QA"]["id"]]}
    url = f"{T}/members/{ctx['dev'].id}/finance"
    assert ctx["ceo"].put(url, body, format="json", HTTP_IF_MATCH='"0"').status_code == 200
    member = _member(ctx["ceo"], ctx["dev"])
    assert member["team_role"]["name"] == "Dev Backend"  # El margen sale del principal.
    assert [r["name"] for r in member["extra_roles"]] == ["DevOps", "QA"]
    # El CTO ve sus roles (sin márgenes) para asignarla.
    detail = ctx["cto"].get(f"{T}/members/{ctx['dev'].id}").json()
    assert [(r["name"], r["principal"]) for r in detail["team_roles"]] == [
        ("Dev Backend", True),
        ("DevOps", False),
        ("QA", False),
    ]
    # Al asignar se elige entre los suyos; otro rol se rechaza.
    alloc = {
        "user_id": str(ctx["dev"].id),
        "project_id": ctx["project"]["id"],
        "monthly_hours": "20",
        "start_date": timezone.localdate().isoformat(),
    }
    designer = {**alloc, "team_role_id": roles["Designer"]["id"]}
    assert ctx["cto"].post(f"{T}/allocations", designer, format="json").status_code in (400, 422)
    devops = ctx["cto"].post(f"{T}/allocations", {**alloc, "team_role_id": roles["DevOps"]["id"]}, format="json")
    assert devops.status_code == 201, devops.json()
    assert (devops.json()["team_role"]["name"], devops.json()["role"]) == ("DevOps", "DEVOPS")
    # Sin enviar otros roles no cambian; con lista vacía se quitan.
    only = {"team_role_id": roles["Dev Backend"]["id"]}
    assert ctx["ceo"].put(url, only, format="json", HTTP_IF_MATCH='"1"').status_code == 200
    assert len(_member(ctx["ceo"], ctx["dev"])["extra_roles"]) == 2
    assert ctx["ceo"].put(url, {**only, "extra_role_ids": []}, format="json", HTTP_IF_MATCH='"2"').status_code == 200
    assert _member(ctx["ceo"], ctx["dev"])["extra_roles"] == []


def test_company_dates_and_people_without_tasks_alert(ctx) -> None:  # type: ignore[no-untyped-def]
    url = f"{T}/members/{ctx['dev'].id}/profile"
    base = {"position": "Dev", "area": "", "phone": "", "city": "", "contract_type": ""}
    bad = {**base, "start_date": "2026-05-01", "end_date": "2026-04-01"}
    assert ctx["cto"].put(url, bad, format="json", HTTP_IF_MATCH='"0"').status_code in (400, 422)
    ok = ctx["cto"].put(url, {**base, "start_date": "2026-05-01", "end_date": None}, format="json", HTTP_IF_MATCH='"0"')
    assert ok.status_code == 200, ok.json()
    assert ok.json()["profile"]["start_date"] == "2026-05-01"
    # Sin tareas abiertas: aparece en la alerta de C-level.
    overview = ctx["cto"].get(f"{T}/members").json()
    assert str(ctx["dev"].id) in {m["id"] for m in overview["idle_members"]}
    # Con una tarea abierta asignada sale de la alerta.
    project = Project.objects.get(id=ctx["project"]["id"])
    Task.objects.create(
        company_id=project.company_id,
        project=project,
        number=1,
        title="Algo",
        assignee=ctx["dev"],
        created_by=ctx["ceo_user"],
    )
    overview = ctx["cto"].get(f"{T}/members").json()
    assert str(ctx["dev"].id) not in {m["id"] for m in overview["idle_members"]}
    dev_row = next(m for m in overview["members"] if m["id"] == str(ctx["dev"].id))
    assert dev_row["open_tasks"] == 1
    # Ya retirado (fecha de retiro pasada) no se alerta aunque no tenga tareas.
    Task.objects.update(status=Task.Status.DONE)
    retired = {**base, "start_date": "2026-01-01", "end_date": "2026-02-01"}
    assert ctx["cto"].put(url, retired, format="json", HTTP_IF_MATCH='"1"').status_code == 200
    overview = ctx["cto"].get(f"{T}/members").json()
    assert str(ctx["dev"].id) not in {m["id"] for m in overview["idle_members"]}


def _second_project(ctx: dict[str, Any]) -> str:
    project = ctx["ceo"].post(
        "/api/v1/projects",
        {
            "company_id": ctx["project"]["company"],
            "client_id": ctx["project"]["client"],
            "name": "App",
            "code": "ACME-02",
            "billing_model": "HOURLY",
            "currency": "USD",
        },
        format="json",
    )
    assert project.status_code == 201, project.json()
    return project.json()["id"]  # type: ignore[no-any-return]

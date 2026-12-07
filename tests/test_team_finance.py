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
from auxo.fees.models import FeeInvoice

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


def _role(api, name: str = "Desarrollador Senior", rate: str = "50", **extra: Any) -> dict[str, Any]:  # type: ignore[no-untyped-def]
    response = api.post(f"{T}/roles", {"name": name, "bill_rate": rate, "bill_currency": "USD", **extra}, format="json")
    assert response.status_code == 201, response.json()
    return response.json()  # type: ignore[no-any-return]


def _finance(api, user, role_id: str | None, version: int = 0, rate: str | None = None, currency: str = ""):  # type: ignore[no-untyped-def]
    body = {"team_role_id": role_id, "bill_rate_override": rate, "bill_override_currency": currency}
    return api.put(f"{T}/members/{user.id}/finance", body, format="json", HTTP_IF_MATCH=f'"{version}"')


def _member(api, user) -> dict[str, Any]:  # type: ignore[no-untyped-def]
    response = api.get(f"{T}/finance?user={user.id}")
    assert response.status_code == 200, response.json()
    return response.json()["members"][0]  # type: ignore[no-any-return]


def _allocate(ctx: dict[str, Any], **extra: Any) -> dict[str, Any]:
    body = {
        "user_id": str(ctx["dev"].id),
        "project_id": ctx["project"]["id"],
        "role": "DEVELOPER",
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
        body = {"name": "x", "bill_rate": "1", "bill_currency": "USD"}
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
    role = _role(ctx["ceo"], rate="50")
    _finance(ctx["ceo"], ctx["dev"], role["id"])
    _finance(ctx["ceo"], ctx["dev"], role["id"], version=1, rate="60", currency="USD")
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
    assert _member(ctx["ceo"], ctx["dev"])["allocations"][0]["bill"]["source"] == "person"


def test_role_names_are_unique_and_editable(ctx) -> None:  # type: ignore[no-untyped-def]
    role = _role(ctx["ceo"])
    dup = ctx["ceo"].post(
        f"{T}/roles", {"name": "desarrollador senior", "bill_rate": "40", "bill_currency": "USD"}, format="json"
    )
    assert dup.status_code == 409
    body = {"name": "Dev Senior", "bill_rate": "55", "bill_currency": "USD", "is_active": True}
    updated = ctx["ceo"].put(f"{T}/roles/{role['id']}", body, format="json", HTTP_IF_MATCH='"1"')
    assert updated.status_code == 200
    assert updated.json()["bill_rate"] == "55.00"
    assert ctx["ceo"].put(f"{T}/roles/{role['id']}", body, format="json", HTTP_IF_MATCH='"1"').status_code == 412
    assert AuditEvent.objects.filter(action="team.role.updated").exists()


def test_margin_usd_cost_role_rate(ctx) -> None:  # type: ignore[no-untyped-def]
    role = _role(ctx["ceo"], rate="50")
    assert _finance(ctx["ceo"], ctx["dev"], role["id"]).status_code == 200
    _cost(ctx, "20", "USD")
    _allocate(ctx)
    member = _member(ctx["ceo"], ctx["dev"])
    assert member["team_role"]["name"] == "Desarrollador Senior"
    assert member["bill"] == {"amount": "50.00", "currency": "USD", "source": "role"}
    assert member["margin_hour_usd"] == "30.00"
    assert member["margin_pct"] == "60.0"
    row = member["allocations"][0]
    assert row["revenue_usd"] == "5000.00"
    assert row["cost_month_usd"] == "2000.00"
    assert row["margin_month_usd"] == "3000.00"


def test_person_and_project_overrides_take_precedence(ctx) -> None:  # type: ignore[no-untyped-def]
    role = _role(ctx["ceo"], rate="50")
    _finance(ctx["ceo"], ctx["dev"], role["id"])
    assert _finance(ctx["ceo"], ctx["dev"], role["id"], version=1, rate="60", currency="USD").status_code == 200
    _cost(ctx, "20", "USD")
    _allocate(ctx, bill_rate_override="70", bill_override_currency="USD")
    member = _member(ctx["ceo"], ctx["dev"])
    assert member["bill"]["source"] == "person"
    assert member["bill"]["amount"] == "60.00"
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
        "role": "DEVELOPER",
        "monthly_hours": "10",
        "start_date": timezone.localdate().isoformat(),
        **extra,
    }
    return ctx["ceo"].post(f"{T}/allocations", body, format="json")


def test_cop_cost_uses_reference_rate_then_payment_rate(ctx) -> None:  # type: ignore[no-untyped-def]
    role = _role(ctx["ceo"], rate="40")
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

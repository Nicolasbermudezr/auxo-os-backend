"""Facturación: tarifa del proyecto, auditoría estimado vs. real, desgloses y QuickBooks (HTTP simulado)."""

from __future__ import annotations

import base64
import os
from datetime import timedelta
from decimal import Decimal
from typing import Any
from urllib.parse import parse_qs, urlparse
from uuid import UUID

import pytest
from django.utils import timezone

from auxo.access.roles import Role, ScopeType
from auxo.audit.models import AuditEvent
from auxo.billing import crypto
from auxo.billing.models import Breakdown, QuickBooksConnection
from auxo.delivery.models import Task, TaskTimeLog
from auxo.team.models import CostRate

pytestmark = pytest.mark.django_db

KEY = base64.b64encode(os.urandom(32)).decode()


@pytest.fixture(autouse=True)
def _qbo_settings(settings: Any) -> None:
    settings.AUXO_QUICKBOOKS = {
        **settings.AUXO_QUICKBOOKS,
        "CLIENT_ID": "test-client",
        "CLIENT_SECRET": "test-secret",
        "REDIRECT_URI": "http://localhost:3100/integrations/quickbooks/callback",
        "TOKEN_ENCRYPTION_KEY": KEY,
        "ENVIRONMENT": "sandbox",
        "API_BASE": "https://sandbox-quickbooks.api.intuit.com/v3",
    }


class FakeResponse:
    def __init__(self, status: int, body: dict[str, Any]) -> None:
        self.status_code = status
        self._body = body
        self.headers = {"intuit_tid": "tid-123"}

    def json(self) -> dict[str, Any]:
        return self._body


class FakeIntuit:
    """Simula los endpoints de Intuit que usa el cliente y guarda lo que recibió."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.token_counter = 0
        self.customers: list[dict[str, Any]] = []
        self.items = [{"Id": "7", "Name": "Services"}]
        self.invoice_balance = "750.00"

    def _tokens(self) -> FakeResponse:
        self.token_counter += 1
        n = self.token_counter
        return FakeResponse(
            200,
            {
                "access_token": f"access-{n}",
                "refresh_token": f"refresh-{n}",
                "expires_in": 3600,
                "x_refresh_token_expires_in": 8726400,
            },
        )

    def post(self, url: str, data: Any = None, json: Any = None, headers: Any = None, timeout: Any = None) -> Any:
        self.calls.append({"method": "POST", "url": url, "data": data, "json": json, "headers": headers})
        if url.endswith("/tokens/bearer"):
            return self._tokens()
        return FakeResponse(200, {})

    def request(self, method: str, url: str, **kwargs: Any) -> FakeResponse:
        self.calls.append({"method": method, "url": url, **kwargs})
        path = urlparse(url).path
        if path.endswith("/query"):
            sql = kwargs["data"].decode()
            if "from Customer" in sql:
                return FakeResponse(200, {"QueryResponse": {"Customer": self.customers} if self.customers else {}})
            return FakeResponse(200, {"QueryResponse": {"Item": self.items} if self.items else {}})
        if path.endswith("/customer"):
            self.customers = [{"Id": "55", "DisplayName": kwargs["json"]["DisplayName"]}]
            return FakeResponse(200, {"Customer": self.customers[0]})
        if path.endswith("/invoice"):
            total = sum(line["Amount"] for line in kwargs["json"]["Line"])
            created = {"Id": "901", "DocNumber": "1038", "TotalAmt": total, "Balance": total}
            return FakeResponse(200, {"Invoice": created})
        if "/invoice/" in path:
            read = {"Id": "901", "TotalAmt": 750.0, "Balance": float(self.invoice_balance)}
            return FakeResponse(200, {"Invoice": read})
        return FakeResponse(404, {"Fault": {"Error": [{"Message": "Not found", "code": "610"}]}})


@pytest.fixture
def intuit(monkeypatch: pytest.MonkeyPatch) -> FakeIntuit:
    fake = FakeIntuit()
    monkeypatch.setattr("auxo.billing.quickbooks.requests.post", fake.post)
    monkeypatch.setattr("auxo.billing.quickbooks.requests.request", fake.request)
    return fake


@pytest.fixture
def world(make_user, companies, client_for) -> dict[str, Any]:  # type: ignore[no-untyped-def]
    ceo_user = make_user(Role.CEO)
    ceo = client_for(ceo_user)
    client = ceo.post("/api/v1/clients", {"company_id": str(companies["llc"].id), "name": "O'Brien Co"}, format="json")
    project = ceo.post(
        "/api/v1/projects",
        {
            "company_id": str(companies["llc"].id),
            "client_id": client.json()["id"],
            "name": "Portal",
            "code": "PORTAL",
            "billing_model": "HOURLY",
            "currency": "USD",
        },
        format="json",
    ).json()
    dev = make_user((Role.DEVELOPER, ScopeType.PROJECT, UUID(project["id"])))
    tasks = {}
    for kind, hours in (("FEATURE", "10"), ("IMPROVEMENT", "4"), ("BUG", "2")):
        response = ceo.post(
            f"/api/v1/projects/{project['id']}/tasks",
            {"title": f"Tarea {kind}", "kind": kind, "estimated_hours": hours},
            format="json",
        )
        tasks[kind] = response.json()["id"]
    return {
        "ceo": ceo,
        "ceo_user": ceo_user,
        "dev_user": dev,
        "dev": client_for(dev),
        "cto": client_for(make_user(Role.CTO)),
        "project": project["id"],
        "tasks": tasks,
        "llc": companies["llc"],
        "sas": companies["sas"],
    }


def _rate(api, project_id: str, rate: str = "50"):  # type: ignore[no-untyped-def]
    return api.post(
        f"/api/v1/billing/projects/{project_id}/rates",
        {"hourly_rate": rate, "valid_from": timezone.localdate().isoformat()},
        format="json",
    )


def _breakdown(api, project_id: str) -> dict[str, Any]:  # type: ignore[no-untyped-def]
    response = api.post(f"/api/v1/billing/projects/{project_id}/breakdowns", {"title": "Sprint 1"}, format="json")
    assert response.status_code == 201, response.json()
    return response.json()  # type: ignore[no-any-return]


def _add(api, bd: dict[str, Any], task_ids: list[str]):  # type: ignore[no-untyped-def]
    return api.post(
        f"/api/v1/billing/breakdowns/{bd['id']}/lines",
        {"task_ids": task_ids},
        format="json",
        HTTP_IF_MATCH=f'"{bd["version"]}"',
    )


# --- Permisos ----------------------------------------------------------------------------------------


def test_only_c_level_sees_billing(world) -> None:  # type: ignore[no-untyped-def]
    path = f"/api/v1/billing/projects/{world['project']}/audit"
    assert world["dev"].get(path).status_code == 403
    assert world["cto"].get(path).status_code == 200
    assert world["ceo"].get(path).status_code == 200


def test_task_board_never_exposes_rates_or_costs(world) -> None:  # type: ignore[no-untyped-def]
    _rate(world["ceo"], world["project"])
    board = world["dev"].get(f"/api/v1/projects/{world['project']}/tasks").json()
    assert {"hourly_rate", "amount", "internal_cost"}.isdisjoint(board["tasks"][0])


# --- Auditoría -----------------------------------------------------------------------------------------


def test_audit_compares_estimated_billable_and_internal_cost(world) -> None:  # type: ignore[no-untyped-def]
    assert _rate(world["ceo"], world["project"], "50").status_code == 201
    today = timezone.localdate()
    CostRate.objects.create(
        user=world["dev_user"],
        hourly_cost=Decimal("20"),
        currency="USD",
        valid_from=today - timedelta(days=30),
        created_by=world["ceo_user"],
    )
    for kind, hours in (("FEATURE", "12"), ("IMPROVEMENT", "3"), ("BUG", "5")):
        TaskTimeLog.objects.create(
            task_id=world["tasks"][kind], user=world["dev_user"], work_date=today, hours=Decimal(hours)
        )
    audit = world["ceo"].get(f"/api/v1/billing/projects/{world['project']}/audit").json()
    feature, improvement, bug = (audit["by_kind"][k] for k in ("FEATURE", "IMPROVEMENT", "BUG"))
    assert feature["billable_value"] == "500.00"  # 10 h estimadas x 50
    assert feature["internal_cost"] == "240.00"  # 12 h reales x 20
    assert feature["over_hours"] == "2.00"
    assert feature["margin"] == "260.00"
    assert improvement["billable_value"] == "200.00"
    assert bug["billable_value"] == "0.00"  # Los bugs no se facturan
    assert bug["margin"] == "-100.00"
    assert audit["total"]["billable_value"] == "700.00"
    assert audit["total"]["margin"] == "300.00"
    assert audit["overruns"][0]["over_hours"] == "3.00"  # El bug: 5 reales vs 2 estimadas


# --- Desgloses -------------------------------------------------------------------------------------------


def test_breakdown_only_features_and_improvements_once(world) -> None:  # type: ignore[no-untyped-def]
    ceo, tasks = world["ceo"], world["tasks"]
    _rate(ceo, world["project"])
    listing = ceo.get(f"/api/v1/billing/projects/{world['project']}/breakdowns").json()
    assert {t["kind"] for t in listing["billable_tasks"]} == {"FEATURE", "IMPROVEMENT"}

    bd = _breakdown(ceo, world["project"])
    assert _add(ceo, bd, [tasks["BUG"]]).status_code == 422
    added = _add(ceo, bd, [tasks["FEATURE"], tasks["IMPROVEMENT"]])
    assert added.status_code == 200, added.json()
    assert added.json()["total"] == "700.00"

    other = _breakdown(ceo, world["project"])
    assert _add(ceo, other, [tasks["FEATURE"]]).status_code == 409


def test_line_adjustment_requires_reason_and_cancel_frees_tasks(world) -> None:  # type: ignore[no-untyped-def]
    ceo, tasks = world["ceo"], world["tasks"]
    _rate(ceo, world["project"])
    bd = _add(ceo, _breakdown(ceo, world["project"]), [tasks["FEATURE"]]).json()
    line = bd["lines"][0]
    patch = {"amount": "450.00", "reason": ""}
    url = f"/api/v1/billing/lines/{line['id']}"
    assert ceo.patch(url, patch, format="json", HTTP_IF_MATCH=f'"{bd["version"]}"').status_code == 422
    patch["reason"] = "Descuento acordado"
    adjusted = ceo.patch(url, patch, format="json", HTTP_IF_MATCH=f'"{bd["version"]}"')
    assert adjusted.status_code == 200
    assert adjusted.json()["total"] == "450.00"
    adjusted_events = AuditEvent.objects.filter(action="billing.breakdown.line_adjusted")
    assert adjusted_events.filter(justification="Descuento acordado").exists()

    bd = adjusted.json()
    cancelled = ceo.post(
        f"/api/v1/billing/breakdowns/{bd['id']}/cancel",
        {"reason": "Se rehace"},
        format="json",
        HTTP_IF_MATCH=f'"{bd["version"]}"',
    )
    assert cancelled.json()["status"] == "CANCELLED"
    assert _add(ceo, _breakdown(ceo, world["project"]), [tasks["FEATURE"]]).status_code == 200


def test_rate_required_before_adding_lines(world) -> None:  # type: ignore[no-untyped-def]
    bd = _breakdown(world["ceo"], world["project"])
    assert _add(world["ceo"], bd, [world["tasks"]["FEATURE"]]).status_code == 422


# --- QuickBooks: conexión ------------------------------------------------------------------------------


def _connect(world, intuit) -> None:  # type: ignore[no-untyped-def]
    started = world["ceo"].post(
        "/api/v1/billing/quickbooks/connect", {"company_id": str(world["llc"].id)}, format="json"
    )
    assert started.status_code == 200, started.json()
    state = parse_qs(urlparse(started.json()["authorization_url"]).query)["state"][0]
    done = world["ceo"].post(
        "/api/v1/billing/quickbooks/callback", {"code": "auth-code", "state": state, "realm_id": "9130"}, format="json"
    )
    assert done.status_code == 200, done.json()


def test_connect_stores_tokens_encrypted_and_never_returns_them(world, intuit) -> None:  # type: ignore[no-untyped-def]
    _connect(world, intuit)
    connection = QuickBooksConnection.objects.get(company=world["llc"])
    assert "access-1" not in connection.access_token_enc
    assert "refresh-1" not in connection.refresh_token_enc
    assert crypto.decrypt(KEY, connection.refresh_token_enc, f"{connection.company_id}:9130:refresh") == "refresh-1"
    status = world["ceo"].get("/api/v1/billing/quickbooks").json()
    assert status["connections"][0]["realm_hint"] == "…9130"
    assert "access-1" not in str(status)
    token_call = intuit.calls[0]
    assert token_call["data"]["grant_type"] == "authorization_code"
    assert token_call["headers"]["Authorization"].startswith("Basic ")


def test_state_is_single_use_and_bound_to_user(world, intuit, make_user, client_for) -> None:  # type: ignore[no-untyped-def]
    body_company = {"company_id": str(world["llc"].id)}
    started = world["ceo"].post("/api/v1/billing/quickbooks/connect", body_company, format="json")
    state = parse_qs(urlparse(started.json()["authorization_url"]).query)["state"][0]
    body = {"code": "c", "state": state, "realm_id": "9130"}
    other_ceo = client_for(make_user(Role.CEO))
    assert other_ceo.post("/api/v1/billing/quickbooks/callback", body, format="json").status_code == 422
    # El intento ya se consumió: tampoco sirve para quien lo inició.
    assert world["ceo"].post("/api/v1/billing/quickbooks/callback", body, format="json").status_code == 422
    assert not QuickBooksConnection.objects.exists()


def test_only_ceo_connects_and_only_us_usd_company(world, intuit) -> None:  # type: ignore[no-untyped-def]
    body = {"company_id": str(world["llc"].id)}
    assert world["cto"].post("/api/v1/billing/quickbooks/connect", body, format="json").status_code == 403
    sas = {"company_id": str(world["sas"].id)}
    assert world["ceo"].post("/api/v1/billing/quickbooks/connect", sas, format="json").status_code == 422


def test_not_configured_answers_503(world, settings) -> None:  # type: ignore[no-untyped-def]
    settings.AUXO_QUICKBOOKS = {**settings.AUXO_QUICKBOOKS, "CLIENT_SECRET": ""}
    response = world["ceo"].post(
        "/api/v1/billing/quickbooks/connect", {"company_id": str(world["llc"].id)}, format="json"
    )
    assert response.status_code == 503
    assert world["ceo"].get("/api/v1/billing/quickbooks").json()["configured"] is False


# --- QuickBooks: facturas --------------------------------------------------------------------------------


def _invoiced(world, intuit) -> dict[str, Any]:  # type: ignore[no-untyped-def]
    ceo = world["ceo"]
    _connect(world, intuit)
    _rate(ceo, world["project"])
    bd = _add(ceo, _breakdown(ceo, world["project"]), [world["tasks"]["FEATURE"], world["tasks"]["IMPROVEMENT"]]).json()
    response = ceo.post(f"/api/v1/billing/breakdowns/{bd['id']}/invoice", HTTP_IF_MATCH=f'"{bd["version"]}"')
    assert response.status_code == 200, response.json()
    return response.json()  # type: ignore[no-any-return]


def test_invoice_created_unsent_with_customer_and_lines(world, intuit) -> None:  # type: ignore[no-untyped-def]
    bd = _invoiced(world, intuit)
    assert bd["status"] == "INVOICED"
    assert bd["qbo_doc_number"] == "1038"
    assert bd["payment_status"] == "PENDING"
    invoice_call = next(c for c in intuit.calls if c["url"].endswith("/invoice"))
    payload = invoice_call["json"]
    assert payload["CustomerRef"] == {"value": "55"}
    assert [line["SalesItemLineDetail"]["Qty"] for line in payload["Line"]] == [10.0, 4.0]
    assert payload["Line"][0]["SalesItemLineDetail"]["ItemRef"] == {"value": "7"}
    assert "EmailStatus" not in payload  # No se envía al cliente
    assert invoice_call["params"]["minorversion"] == "75"
    customer_query = next(c for c in intuit.calls if c["url"].endswith("/query"))
    assert "'O\\'Brien Co'" in customer_query["data"].decode()  # Comilla escapada en el SQL de QuickBooks
    # Ya facturado: no se puede editar ni volver a facturar.
    assert _add(world["ceo"], bd, [world["tasks"]["FEATURE"]]).status_code in {409, 422}


def test_sync_reads_payment_status(world, intuit) -> None:  # type: ignore[no-untyped-def]
    bd = _invoiced(world, intuit)
    intuit.invoice_balance = "0"
    synced = world["ceo"].post(f"/api/v1/billing/breakdowns/{bd['id']}/sync").json()
    assert synced["payment_status"] == "PAID"
    assert AuditEvent.objects.filter(action="billing.invoice.status_changed").exists()


def test_expired_access_token_is_refreshed_and_rotated(world, intuit) -> None:  # type: ignore[no-untyped-def]
    bd = _invoiced(world, intuit)
    QuickBooksConnection.objects.update(access_expires_at=timezone.now() - timedelta(minutes=1))
    world["ceo"].post(f"/api/v1/billing/breakdowns/{bd['id']}/sync")
    connection = QuickBooksConnection.objects.get()
    assert crypto.decrypt(KEY, connection.refresh_token_enc, f"{connection.company_id}:9130:refresh") == "refresh-2"
    refresh_call = [c for c in intuit.calls if c["url"].endswith("/tokens/bearer")][-1]
    assert refresh_call["data"] == {"grant_type": "refresh_token", "refresh_token": "refresh-1"}


def test_invoice_without_connection_is_rejected(world) -> None:  # type: ignore[no-untyped-def]
    ceo = world["ceo"]
    _rate(ceo, world["project"])
    bd = _add(ceo, _breakdown(ceo, world["project"]), [world["tasks"]["FEATURE"]]).json()
    response = ceo.post(f"/api/v1/billing/breakdowns/{bd['id']}/invoice", HTTP_IF_MATCH=f'"{bd["version"]}"')
    assert response.status_code == 422
    assert Breakdown.objects.get(id=bd["id"]).status == "DRAFT"


def test_cipher_rejects_wrong_context() -> None:
    sealed = crypto.encrypt(KEY, "secreto", "a:1:refresh")
    assert crypto.decrypt(KEY, sealed, "a:1:refresh") == "secreto"
    with pytest.raises(crypto.TokenCipherError):
        crypto.decrypt(KEY, sealed, "b:1:refresh")


def test_tasks_are_unchanged_by_billing(world) -> None:  # type: ignore[no-untyped-def]
    _rate(world["ceo"], world["project"])
    bd = _breakdown(world["ceo"], world["project"])
    _add(world["ceo"], bd, [world["tasks"]["FEATURE"]])
    assert Task.objects.get(id=world["tasks"]["FEATURE"]).estimated_hours == Decimal("10.00")

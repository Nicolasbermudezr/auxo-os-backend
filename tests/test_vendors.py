"""Proveedores: gastos de Brex (sincronización y webhook firmado) y su reparto entre proyectos. Solo el CEO."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time
from datetime import date
from typing import Any
from unittest import mock

import pytest
from django.utils import timezone

from auxo.access.roles import Role
from auxo.audit.models import AuditEvent
from auxo.team.models import Allocation, TeamRole
from auxo.vendors import brex
from auxo.vendors.models import BrexWebhookEvent, Vendor, VendorExpense

pytestmark = pytest.mark.django_db

V = "/api/v1/vendors"
SECRET = base64.b64encode(b"s" * 32).decode()
OTHER = base64.b64encode(b"o" * 32).decode()


@pytest.fixture(autouse=True)
def _brex(settings: Any) -> None:
    settings.AUXO_BREX = {**settings.AUXO_BREX, "API_TOKEN": "bxt_test", "WEBHOOK_SECRETS": [SECRET]}


def _sign(body: str, webhook_id: str = "msg_1", ts: int | None = None, secret: str = SECRET) -> dict[str, str]:
    stamp = str(ts if ts is not None else int(time.time()))
    key = base64.b64decode(secret.removeprefix("whsec_"))
    digest = hmac.new(key, f"{webhook_id}.{stamp}.{body}".encode(), hashlib.sha256).digest()
    return {"webhook_id": webhook_id, "timestamp": stamp, "signature": f"v1,{base64.b64encode(digest).decode()}"}


def _expense_event(expense_id: str = "exp_1", cents: int = 4500, name: str = "FIGMA", **extra: Any) -> str:
    payload = {
        "event_type": "EXPENSE_PAYMENT_UPDATED",
        "expense_id": expense_id,
        "company_id": "cuacc_1",
        "card_id": "card_1",
        "payment_status": "PENDING",
        "payment_type": "PURCHASE",
        "payment_status_reason": "APPROVED",
        "merchant": {"raw_descriptor": name, "mcc": "5734", "country": "USA"},
        "billing_amount": {"amount": cents, "currency": "USD"},
        "purchased_at": timezone.now().isoformat(),
        "version": 1,
        **extra,
    }
    return json.dumps(payload)


def _post_webhook(client: Any, body: str, **sig: str) -> Any:
    return client.post(f"{V}/brex/webhook", {**_sign(body, **sig), "body": body}, format="json")


@pytest.fixture
def ctx(make_user, client_for, companies) -> dict[str, Any]:  # type: ignore[no-untyped-def]
    ceo_user = make_user(Role.CEO)
    ceo = client_for(ceo_user)
    client = ceo.post("/api/v1/clients", {"company_id": str(companies["llc"].id), "name": "ACME"}, format="json")
    projects = []
    for code in ("ACME-01", "ACME-02", "ACME-03"):
        body = {
            "company_id": str(companies["llc"].id),
            "client_id": client.json()["id"],
            "name": code,
            "code": code,
            "billing_model": "HOURLY",
            "currency": "USD",
        }
        projects.append(ceo.post("/api/v1/projects", body, format="json").json())
    dev = make_user(Role.DEVELOPER, email="dev@auxo.co")
    return {
        "ceo": ceo,
        "ceo_user": ceo_user,
        "cto": client_for(make_user(Role.CTO, email="cto@auxo.co")),
        "dev": dev,
        "projects": projects,
    }


def _allocate(ctx: dict[str, Any], project: dict[str, Any], start: date, end: date | None = None) -> None:
    Allocation.objects.create(
        user=ctx["dev"],
        project_id=project["id"],
        role="DEVELOPER",
        team_role=TeamRole.objects.get(name="Dev Backend"),
        monthly_hours=10,
        start_date=start,
        end_date=end,
        created_by=ctx["ceo_user"],
    )


def test_signature_matches_brex_scheme_and_rotation() -> None:
    body = '{"event_type":"TRANSFER_PROCESSED"}'
    sig = _sign(body)
    args = {"webhook_id": sig["webhook_id"], "timestamp": sig["timestamp"], "body": body}
    assert brex.signature_valid(**args, signature=sig["signature"], secrets=[SECRET])
    # Prefijo whsec_ y rotación: dos secretos y dos firmas en el encabezado.
    assert brex.signature_valid(**args, signature=sig["signature"], secrets=[OTHER, f"whsec_{SECRET}"])
    both = f"{_sign(body, secret=OTHER)['signature']} {sig['signature']}"
    assert brex.signature_valid(**args, signature=both, secrets=[SECRET])
    # Otro secreto, cuerpo alterado o versión desconocida: no vale.
    assert not brex.signature_valid(**args, signature=sig["signature"], secrets=[OTHER])
    assert not brex.signature_valid(**{**args, "body": body + " "}, signature=sig["signature"], secrets=[SECRET])
    assert not brex.signature_valid(**args, signature=sig["signature"].replace("v1,", "v9,"), secrets=[SECRET])


def test_webhook_stores_expense_once_and_rejects_bad_signatures(anon_client) -> None:  # type: ignore[no-untyped-def]
    body = _expense_event()
    first = _post_webhook(anon_client, body)
    assert first.status_code == 200, first.json()
    assert first.json() == {"received": True, "duplicate": False}
    expense = VendorExpense.objects.get(brex_id="exp_1")
    assert (expense.amount, expense.currency, expense.vendor.name, expense.source) == (45, "USD", "FIGMA", "WEBHOOK")
    event = BrexWebhookEvent.objects.get()
    assert (event.event_type, event.result) == ("EXPENSE_PAYMENT_UPDATED", "PROCESSED")
    # Reintento de Brex (mismo Webhook-Id): no se procesa dos veces.
    assert _post_webhook(anon_client, body).json()["duplicate"] is True
    assert BrexWebhookEvent.objects.count() == 1
    # Firma de otro secreto, mensaje viejo o sin encabezados: 401 y no se guarda.
    assert _post_webhook(anon_client, body, webhook_id="msg_2", secret=OTHER).status_code == 401
    assert _post_webhook(anon_client, body, webhook_id="msg_3", ts=int(time.time()) - 3600).status_code == 401
    empty = {"webhook_id": "", "timestamp": "", "signature": "", "body": body}
    assert anon_client.post(f"{V}/brex/webhook", empty, format="json").status_code == 401
    assert BrexWebhookEvent.objects.count() == 1
    # Sin la identidad de servicio de la web no se llega ni a la firma.
    anon_client.credentials()
    assert _post_webhook(anon_client, body, webhook_id="msg_4").status_code in (401, 403)


def test_webhook_decline_refund_and_other_events(anon_client) -> None:  # type: ignore[no-untyped-def]
    _post_webhook(anon_client, _expense_event("exp_2", 1000, payment_type="DECLINED"), webhook_id="m1")
    assert VendorExpense.objects.get(brex_id="exp_2").counts is False
    _post_webhook(anon_client, _expense_event("exp_3", 1000, payment_type="REFUND"), webhook_id="m2")
    assert VendorExpense.objects.get(brex_id="exp_3").amount == -10
    other = json.dumps({"event_type": "TRANSFER_PROCESSED", "transfer_id": "t1", "company_id": "c"})
    assert _post_webhook(anon_client, other, webhook_id="m3").status_code == 200
    assert BrexWebhookEvent.objects.get(webhook_id="m3").result == "IGNORED"


def test_only_ceo_sees_vendors(ctx) -> None:  # type: ignore[no-untyped-def]
    assert ctx["cto"].get(V).status_code == 403
    assert ctx["cto"].post(f"{V}/brex/sync", {}, format="json").status_code == 403
    assert ctx["ceo"].get(V).status_code == 200


def test_sync_and_split_marked_vendors_among_active_projects(ctx) -> None:  # type: ignore[no-untyped-def]
    month = date(2026, 11, 1)
    items = [
        {
            "id": "e1",
            "memo": "Plan equipo",
            "merchant": {"raw_descriptor": "FIGMA  INC"},
            "billing_amount": {"amount": 10000, "currency": "USD"},
            "original_amount": {"amount": 10000, "currency": "USD"},
            "purchased_at": "2026-11-05T15:00:00Z",
            "status": "APPROVED",
        },
        {
            "id": "e2",
            "merchant": {"raw_descriptor": "Uber"},
            "billing_amount": {"amount": 2500, "currency": "USD"},
            "purchased_at": "2026-11-06T15:00:00Z",
            "status": "SETTLED",
        },
        {
            "id": "e3",
            "merchant": {"raw_descriptor": "figma inc"},
            "billing_amount": {"amount": 999, "currency": "USD"},
            "purchased_at": "2026-11-07T15:00:00Z",
            "status": "VOID",
        },
        # 1 de diciembre a las 2 a. m. UTC = 30 de noviembre en Colombia.
        {
            "id": "e4",
            "merchant": {"raw_descriptor": "Figma Inc"},
            "billing_amount": {"amount": 1, "currency": "USD"},
            "purchased_at": "2026-12-01T02:00:00Z",
            "status": "APPROVED",
        },
    ]
    with mock.patch.object(brex, "list_expenses", return_value=iter(items)) as fetch:
        response = ctx["ceo"].post(f"{V}/brex/sync", {"since": "2026-11-01"}, format="json")
    assert response.status_code == 200, response.json()
    assert response.json()["created"] == 4
    assert fetch.call_args.args[0].isoformat().startswith("2026-11-01T00:00:00-05:00")
    assert AuditEvent.objects.filter(action="vendors.brex.synced").exists()
    # Proyectos activos en noviembre: dos con asignación que se cruza; uno terminó en octubre.
    _allocate(ctx, ctx["projects"][0], date(2026, 10, 1))
    _allocate(ctx, ctx["projects"][1], date(2026, 11, 20), date(2026, 12, 31))
    _allocate(ctx, ctx["projects"][2], date(2026, 9, 1), date(2026, 10, 31))

    data = ctx["ceo"].get(f"{V}?month=2026-11").json()
    figma = next(v for v in data["vendors"] if v["name"] == "FIGMA INC")
    # Se agrupa por nombre normalizado; el anulado no suma.
    assert figma["month_total"] == [{"currency": "USD", "amount": "100.01"}]
    assert data["distribution"]["total"] == []  # Aún no se reparte nada.
    url, mark = f"{V}/{figma['id']}", {"is_project_cost": True}
    patch = ctx["ceo"].patch(url, mark, format="json", HTTP_IF_MATCH='"1"')
    assert patch.status_code == 200, patch.json()
    assert ctx["ceo"].patch(url, mark, format="json", HTTP_IF_MATCH='"1"').status_code == 412

    data = ctx["ceo"].get(f"{V}?month={month:%Y-%m}").json()
    dist = data["distribution"]
    assert dist["active_projects"] == 2
    assert dist["total"] == [{"currency": "USD", "amount": "100.01"}]
    shares = [p["share"][0]["amount"] for p in dist["projects"]]
    assert shares == ["50.01", "50.00"]  # El centavo sobrante va al primero; la suma cuadra.
    assert {p["code"] for p in dist["projects"]} == {"ACME-01", "ACME-02"}
    assert Vendor.objects.get(id=figma["id"]).is_project_cost is True
    assert AuditEvent.objects.filter(action="vendors.vendor.updated").exists()


def test_sync_reports_brex_errors_and_missing_token(ctx, settings) -> None:  # type: ignore[no-untyped-def]
    with mock.patch.object(brex, "list_expenses", side_effect=brex.BrexError("Brex respondió 500.")):
        failed = ctx["ceo"].post(f"{V}/brex/sync", {}, format="json")
    assert failed.status_code == 502
    assert failed.json()["ok"] is False
    settings.AUXO_BREX = {**settings.AUXO_BREX, "API_TOKEN": ""}
    assert ctx["ceo"].post(f"{V}/brex/sync", {}, format="json").status_code == 503
    assert ctx["ceo"].get(V).json()["brex"]["configured"] is False

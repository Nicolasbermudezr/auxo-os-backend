"""Honorarios: cuentas de cobro con horas por día, resumen de permisos y validación del monto por CEO/CTO."""

from __future__ import annotations

import uuid
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.utils import timezone

from auxo.access.roles import Role, ScopeType
from auxo.audit.models import AuditEvent
from auxo.core import holidays_co
from auxo.fees.models import FeeInvoice

pytestmark = pytest.mark.django_db

PDF = b"%PDF-1.7\n1 0 obj\n<<>>\nendobj\ntrailer\n<<>>\n%%EOF\n"


@pytest.fixture(autouse=True)
def files_dir(settings: Any, tmp_path: Path) -> Path:
    settings.AUXO_EVIDENCE_ROOT = str(tmp_path)
    return tmp_path


@pytest.fixture
def dev(make_user):  # type: ignore[no-untyped-def]
    return make_user(Role.DEVELOPER)


@pytest.fixture
def api(dev, client_for):  # type: ignore[no-untyped-def]
    return client_for(dev)


@pytest.fixture
def cto(make_user, client_for):  # type: ignore[no-untyped-def]
    return client_for(make_user(Role.CTO))


def _period() -> tuple[date, date]:
    """Lunes a viernes pasados sin festivos de Colombia (siempre en el pasado y con 40 h hábiles)."""
    today = timezone.localdate()
    start = today - timedelta(days=today.weekday() + 14)
    while not all(holidays_co.is_business_day(start + timedelta(days=i)) for i in range(5)):
        start -= timedelta(days=7)
    return start, start + timedelta(days=4)


def _submit(api, *, start: date | None = None, end: date | None = None, document: Any = "pdf", **extra: Any):  # type: ignore[no-untyped-def]
    p_start, p_end = _period()
    start, end = start or p_start, end or p_end
    body: dict[str, Any] = {
        "period_start": start.isoformat(),
        "period_end": end.isoformat(),
        "currency": "USD",
        "amount_requested": "1200.00",
        "notes": "",
        **extra,
    }
    if document == "pdf":
        body["document"] = SimpleUploadedFile("cuenta-cobro.pdf", PDF, content_type="application/pdf")
    elif document is not None:
        body["document"] = document
    return api.post("/api/v1/fees/invoices", body, format="multipart")


def _review(client, invoice: dict[str, Any], **body: Any):  # type: ignore[no-untyped-def]
    return client.post(
        f"/api/v1/fees/invoices/{invoice['id']}/review", body, format="json", HTTP_IF_MATCH=f'"{invoice["version"]}"'
    )


# --- Envío -------------------------------------------------------------------------------------------


def test_hours_are_computed_from_workdays_timeoff_and_makeups(api, files_dir: Path) -> None:  # type: ignore[no-untyped-def]
    start, _ = _period()
    sunday = start + timedelta(days=6)
    api.post(
        "/api/v1/time-off/entries", {"date": start.isoformat(), "hours": "3", "category": "MEDICAL"}, format="json"
    )
    for day, hours in ((start + timedelta(days=1), "1"), (start + timedelta(days=5), "2")):  # Martes y sábado.
        api.post(
            "/api/v1/time-off/makeups",
            {"date": day.isoformat(), "hours": hours, "description": "Reposición", "confirmed": True},
            format="json",
        )

    response = _submit(api, end=sunday)
    assert response.status_code == 201, response.json()
    body = response.json()
    worked = {line["date"]: line["hours"] for line in body["lines"]}
    assert worked[start.isoformat()] == "5.00"  # 8 - 3 off
    assert worked[(start + timedelta(days=1)).isoformat()] == "9.00"  # 8 + 1 repuesta
    assert worked[(start + timedelta(days=2)).isoformat()] == "8.00"
    assert worked[(start + timedelta(days=5)).isoformat()] == "2.00"  # Sábado: solo la reposición
    assert sunday.isoformat() not in worked  # Domingo sin nada: no se guarda.
    assert body["total_hours"] == "40.00"  # 40 - 3 + 1 + 2
    monday = body["lines"][0]
    assert (monday["scheduled_hours"], monday["off_hours"], monday["made_up_hours"]) == ("8.00", "3.00", "0.00")
    # Saldo: 3 h off - 3 h repuestas = 0 pendientes.
    assert (body["timeoff_hours_off"], body["timeoff_hours_made_up"], body["timeoff_pending_total"]) == (
        "3.00",
        "3.00",
        "0.00",
    )
    stored = FeeInvoice.objects.get(id=body["id"])
    assert stored.document_key.startswith("fees/")
    assert (files_dir / stored.document_key).read_bytes() == PDF
    assert AuditEvent.objects.filter(action="fees.invoice.submitted").count() == 1


def test_client_cannot_send_its_own_hours(api) -> None:  # type: ignore[no-untyped-def]
    response = _submit(api, lines='[{"date": "2026-01-01", "hours": "24"}]')
    assert response.status_code == 400  # Campo no permitido: las horas las calcula el servidor.


def test_colombian_holidays_are_not_workdays(api) -> None:  # type: ignore[no-untyped-def]
    today = timezone.localdate()
    holiday = next(
        today - timedelta(days=i)
        for i in range(7, 330)
        if (today - timedelta(days=i)).weekday() < 5 and holidays_co.holiday_name(today - timedelta(days=i))
    )
    only_holiday = _submit(api, start=holiday, end=holiday)
    assert only_holiday.status_code == 422
    assert "no tiene horas" in only_holiday.json()["detail"]

    monday = holiday - timedelta(days=holiday.weekday())
    preview = api.get(f"/api/v1/fees/preview?start={monday.isoformat()}&end={(monday + timedelta(days=6)).isoformat()}")
    day = next(d for d in preview.json()["days"] if d["date"] == holiday.isoformat())
    assert day["scheduled_hours"] == "0.00"
    assert day["holiday"] == holidays_co.holiday_name(holiday)
    expected = sum(1 for i in range(7) if holidays_co.is_business_day(monday + timedelta(days=i))) * 8
    assert preview.json()["total_hours"] == f"{expected:.2f}"
    assert preview.json()["business_days"] == expected // 8


def test_preview_summarizes_timeoff_for_period(api) -> None:  # type: ignore[no-untyped-def]
    start, end = _period()
    api.post("/api/v1/time-off/entries", {"date": start.isoformat(), "hours": "2", "category": "ERRAND"}, format="json")
    response = api.get(f"/api/v1/fees/preview?start={start.isoformat()}&end={end.isoformat()}")
    assert response.status_code == 200
    body = response.json()
    assert body["timeoff"] == {"hours_off": "2.00", "hours_made_up": "0.00", "pending_total": "2.00"}
    assert body["total_hours"] == "38.00"
    assert body["business_days"] == 5
    assert len(body["days"]) == 5


def test_document_is_required_and_validated(api, files_dir: Path) -> None:  # type: ignore[no-untyped-def]
    assert _submit(api, document=None).status_code == 400
    fake = SimpleUploadedFile("cuenta.pdf", b"MZ\x90\x00 no es un pdf", content_type="application/pdf")
    response = _submit(api, document=fake)
    assert response.status_code == 422
    assert not any(p.is_file() for p in files_dir.rglob("*"))


@pytest.mark.parametrize(
    ("days_from_start", "length", "message"),
    [(-40, 41, "31 días"), (30, 1, "futuro"), (0, -1, "posterior")],
)
def test_invalid_periods(api, days_from_start: int, length: int, message: str) -> None:  # type: ignore[no-untyped-def]
    base = timezone.localdate() if message == "futuro" else _period()[0]
    start = base + timedelta(days=days_from_start)
    response = _submit(
        api, start=start, end=start + timedelta(days=length - 1) if length > 0 else start - timedelta(days=1)
    )
    assert response.status_code == 422, response.json()
    assert message in response.json()["detail"]


def test_overlapping_active_invoices_are_rejected(api) -> None:  # type: ignore[no-untyped-def]
    first = _submit(api).json()
    start, _ = _period()
    response = _submit(api, start=start + timedelta(days=2), end=start + timedelta(days=3))
    assert response.status_code == 422
    assert "se cruza" in response.json()["detail"]
    cancel = api.post(
        f"/api/v1/fees/invoices/{first['id']}/cancel", format="json", HTTP_IF_MATCH=f'"{first["version"]}"'
    )
    assert cancel.status_code == 200
    assert _submit(api, start=start + timedelta(days=2), end=start + timedelta(days=3)).status_code == 201


def test_platform_admin_cannot_submit(make_user, client_for) -> None:  # type: ignore[no-untyped-def]
    admin = client_for(make_user(Role.PLATFORM_ADMIN))
    assert _submit(admin).status_code == 403
    assert admin.get("/api/v1/fees/invoices").status_code == 403


# --- Visibilidad --------------------------------------------------------------------------------------


def test_visibility_owner_and_reviewers_only(api, cto, make_user, client_for) -> None:  # type: ignore[no-untyped-def]
    invoice = _submit(api).json()
    other = client_for(make_user(Role.DEVELOPER))
    url = f"/api/v1/fees/invoices/{invoice['id']}"

    assert api.get(url).json()["can_review"] is False
    assert other.get(url).status_code == 404
    assert other.get(f"{url}/document").status_code == 404
    assert other.get("/api/v1/fees/invoices").json()["invoices"] == []

    detail = cto.get(url)
    assert detail.status_code == 200
    assert detail.json()["can_review"] is True
    assert set(detail.json()["timeoff_now"]) == {"hours_off", "hours_made_up", "pending_total"}
    download = cto.get(f"{url}/document")
    assert download.status_code == 200
    assert b"".join(download.streaming_content) == PDF
    assert download["Content-Disposition"].startswith("attachment")


def test_review_list_for_ceo_and_cto_only(api, cto, make_user, client_for) -> None:  # type: ignore[no-untyped-def]
    _submit(api)
    rows = cto.get("/api/v1/fees/review").json()["invoices"]
    assert len(rows) == 1
    assert rows[0]["user_name"]
    assert rows[0]["total_hours"] == "40.00"
    assert client_for(make_user(Role.CEO)).get("/api/v1/fees/review?status=ALL").status_code == 200
    assert cto.get("/api/v1/fees/review?status=NOPE").status_code == 400
    assert api.get("/api/v1/fees/review").status_code == 403
    assert (
        client_for(make_user((Role.PROJECT, ScopeType.PROJECT, uuid.uuid4()))).get("/api/v1/fees/review").status_code
        == 403
    )


# --- Validación del monto -------------------------------------------------------------------------------


def test_cto_validates_amount_with_rules(api, cto) -> None:  # type: ignore[no-untyped-def]
    invoice = _submit(api).json()
    assert (
        api.post(f"/api/v1/fees/invoices/{invoice['id']}/review", {"decision": "APPROVE"}, format="json").status_code
        == 403
    )
    assert (
        cto.post(f"/api/v1/fees/invoices/{invoice['id']}/review", {"decision": "APPROVE"}, format="json").status_code
        == 428
    )

    response = _review(cto, invoice, decision="REJECT", note="")
    assert response.status_code == 422
    assert "motivo" in response.json()["detail"]
    response = _review(cto, invoice, decision="APPROVE", approved_amount="1000.00")
    assert response.status_code == 422
    assert "distinto" in response.json()["detail"]

    approved = _review(cto, invoice, decision="APPROVE", approved_amount="1000.00", note="2 h off sin reponer")
    assert approved.status_code == 200, approved.json()
    assert (approved.json()["status"], approved.json()["approved_amount"]) == ("APPROVED", "1000.00")
    assert approved.json()["reviewed_by_name"]
    event = AuditEvent.objects.get(action="fees.invoice.approved")
    assert event.justification == "2 h off sin reponer"

    assert _review(cto, approved.json(), decision="REJECT", note="tarde").status_code == 422
    cancel = api.post(
        f"/api/v1/fees/invoices/{invoice['id']}/cancel", format="json", HTTP_IF_MATCH=f'"{approved.json()["version"]}"'
    )
    assert cancel.status_code == 422  # Ya revisada.


def test_ceo_approves_requested_amount_by_default(api, make_user, client_for) -> None:  # type: ignore[no-untyped-def]
    invoice = _submit(api).json()
    response = _review(client_for(make_user(Role.CEO)), invoice, decision="APPROVE")
    assert response.status_code == 200
    assert response.json()["approved_amount"] == "1200.00"


def test_nobody_reviews_their_own_invoice(make_user, client_for) -> None:  # type: ignore[no-untyped-def]
    cto_user = make_user(Role.CTO)
    cto = client_for(cto_user)
    invoice = _submit(cto).json()
    response = _review(cto, invoice, decision="APPROVE")
    assert response.status_code == 403
    assert "propia" in response.json()["detail"]
    assert cto.get(f"/api/v1/fees/invoices/{invoice['id']}").json()["can_review"] is False

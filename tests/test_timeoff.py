"""Permisos fuera del trabajo: registro de horas off, reposición con doble confirmación y evidencia, resumen."""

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
from auxo.timeoff.models import TimeOffMakeup

pytestmark = pytest.mark.django_db

PDF = b"%PDF-1.7\n1 0 obj\n<<>>\nendobj\ntrailer\n<<>>\n%%EOF\n"


@pytest.fixture(autouse=True)
def evidence_dir(settings: Any, tmp_path: Path) -> Path:
    settings.AUXO_EVIDENCE_ROOT = str(tmp_path)
    return tmp_path


@pytest.fixture
def dev(make_user):  # type: ignore[no-untyped-def]
    return make_user(Role.DEVELOPER)


@pytest.fixture
def api(dev, client_for):  # type: ignore[no-untyped-def]
    return client_for(dev)


def _today(days: int = 0) -> str:
    return (timezone.localdate() + timedelta(days=days)).isoformat()


def _off(api, hours: str = "2", **extra: Any):  # type: ignore[no-untyped-def]
    body = {"date": _today(-3), "hours": hours, "category": "MEDICAL", "description": "Cita", **extra}
    return api.post("/api/v1/time-off/entries", body, format="json")


def _makeup(api, hours: str = "1", **extra: Any):  # type: ignore[no-untyped-def]
    body = {"date": _today(-1), "hours": hours, "description": "Trabajé el sábado", "confirmed": True, **extra}
    return api.post("/api/v1/time-off/makeups", body, format="json")


def _summary(api) -> dict[str, str]:  # type: ignore[no-untyped-def]
    response = api.get("/api/v1/time-off/me")
    assert response.status_code == 200, response.json()
    return response.json()["summary"]  # type: ignore[no-any-return]


# --- Registro y resumen -----------------------------------------------------------------------------


def test_register_and_summarize(api) -> None:  # type: ignore[no-untyped-def]
    assert _off(api, "2").status_code == 201
    assert _off(api, "1.5").status_code == 201
    assert _makeup(api, "1").status_code == 201
    assert _summary(api) == {"hours_off": "3.50", "hours_made_up": "1.00", "pending": "2.50"}
    assert AuditEvent.objects.filter(action="timeoff.entry.created").count() == 2
    assert AuditEvent.objects.filter(action="timeoff.makeup.created").count() == 1


@pytest.mark.parametrize("hours", ["0.10", "0", "25", "1.30"])
def test_hours_must_be_quarters_between_limits(api, hours: str) -> None:  # type: ignore[no-untyped-def]
    assert _off(api, hours).status_code in {400, 422}


def test_platform_admin_cannot_register(make_user, client_for) -> None:  # type: ignore[no-untyped-def]
    admin = client_for(make_user(Role.PLATFORM_ADMIN))
    assert admin.get("/api/v1/time-off/me").status_code == 403
    assert _off(admin).status_code == 403


# --- Reposición: confirmación, evidencia y saldo ----------------------------------------------------------


def test_makeup_requires_explicit_confirmation(api) -> None:  # type: ignore[no-untyped-def]
    _off(api, "2")
    response = _makeup(api, confirmed=False)
    assert response.status_code == 422
    assert "confirmar" in response.json()["detail"]
    assert TimeOffMakeup.objects.count() == 0


def test_makeup_requires_description_or_document(api) -> None:  # type: ignore[no-untyped-def]
    _off(api, "2")
    assert _makeup(api, description="   ").status_code == 422


def test_makeup_cannot_exceed_pending_balance(api) -> None:  # type: ignore[no-untyped-def]
    _off(api, "2")
    response = _makeup(api, "2.25")
    assert response.status_code == 422
    assert "2 h pendientes" in response.json()["detail"]
    assert _makeup(api, "2").status_code == 201
    assert _makeup(api, "0.25").status_code == 422  # Saldo en cero.


def test_makeup_date_cannot_be_future(api) -> None:  # type: ignore[no-untyped-def]
    _off(api, "2")
    assert _makeup(api, date=_today(5)).status_code == 422


def test_makeup_with_pdf_evidence_and_owner_only_download(  # type: ignore[no-untyped-def]
    api, make_user, client_for, evidence_dir: Path
) -> None:
    _off(api, "4")
    document = SimpleUploadedFile("../../acta reposición.pdf", PDF, content_type="text/html")
    response = api.post(
        "/api/v1/time-off/makeups",
        {"date": _today(-1), "hours": "3", "description": "", "confirmed": "true", "evidence": document},
        format="multipart",
    )
    assert response.status_code == 201, response.json()
    body = response.json()
    assert body["has_evidence"] is True
    assert body["evidence_name"] == "acta reposición.pdf"  # Sin rutas.
    assert "evidence_key" not in body

    stored = TimeOffMakeup.objects.get(id=body["id"])
    assert stored.evidence_content_type == "application/pdf"  # Detectado por firma, no por el cliente.
    assert (evidence_dir / stored.evidence_key).read_bytes() == PDF

    download = api.get(f"/api/v1/time-off/makeups/{body['id']}/evidence")
    assert download.status_code == 200
    assert b"".join(download.streaming_content) == PDF
    assert download["Content-Type"] == "application/pdf"
    assert download["Content-Disposition"].startswith("attachment")

    other = client_for(make_user(Role.CEO))
    assert other.get(f"/api/v1/time-off/makeups/{body['id']}/evidence").status_code == 404


def test_rejects_disguised_or_oversized_documents(api, settings: Any, evidence_dir: Path) -> None:  # type: ignore[no-untyped-def]
    _off(api, "4")
    fake = SimpleUploadedFile("evidencia.pdf", b"<script>alert(1)</script>", content_type="application/pdf")
    response = api.post(
        "/api/v1/time-off/makeups",
        {"date": _today(-1), "hours": "1", "confirmed": "true", "evidence": fake},
        format="multipart",
    )
    assert response.status_code == 422
    assert "PDF, PNG o JPG" in response.json()["detail"]

    settings.AUXO_EVIDENCE_MAX_BYTES = 10
    big = SimpleUploadedFile("grande.pdf", PDF, content_type="application/pdf")
    response = api.post(
        "/api/v1/time-off/makeups",
        {"date": _today(-1), "hours": "1", "confirmed": "true", "evidence": big},
        format="multipart",
    )
    assert response.status_code == 422
    assert TimeOffMakeup.objects.count() == 0
    assert not any(p.is_file() for p in evidence_dir.rglob("*"))  # Nada huérfano en disco.


def test_failed_makeup_leaves_no_orphan_file(api, evidence_dir: Path) -> None:  # type: ignore[no-untyped-def]
    _off(api, "1")
    document = SimpleUploadedFile("acta.pdf", PDF, content_type="application/pdf")
    response = api.post(
        "/api/v1/time-off/makeups",
        {"date": _today(-1), "hours": "2", "confirmed": "true", "evidence": document},
        format="multipart",
    )
    assert response.status_code == 422  # Supera el saldo.
    assert not any(p.is_file() for p in evidence_dir.rglob("*"))


# --- Anulaciones -----------------------------------------------------------------------------------------


def test_cancel_entry_cannot_leave_more_made_up_than_off(api) -> None:  # type: ignore[no-untyped-def]
    entry = _off(api, "2").json()["entries"][0]
    makeup = _makeup(api, "2").json()
    url = f"/api/v1/time-off/entries/{entry['id']}/cancel"
    assert api.post(url, format="json").status_code == 428  # Falta If-Match.
    assert api.post(url, format="json", HTTP_IF_MATCH=f'"{entry["version"]}"').status_code == 422

    cancel_makeup = f"/api/v1/time-off/makeups/{makeup['id']}/cancel"
    assert api.post(cancel_makeup, format="json", HTTP_IF_MATCH=f'"{makeup["version"]}"').status_code == 200
    assert api.post(url, format="json", HTTP_IF_MATCH=f'"{entry["version"]}"').status_code == 200
    assert _summary(api) == {"hours_off": "0.00", "hours_made_up": "0.00", "pending": "0.00"}
    assert api.post(url, format="json", HTTP_IF_MATCH=f'"{entry["version"] + 1}"').status_code == 422


def test_cannot_touch_someone_elses_records(api, make_user, client_for) -> None:  # type: ignore[no-untyped-def]
    entry = _off(api, "2").json()["entries"][0]
    intruder = client_for(make_user(Role.CEO))
    url = f"/api/v1/time-off/entries/{entry['id']}/cancel"
    assert intruder.post(url, format="json", HTTP_IF_MATCH=f'"{entry["version"]}"').status_code == 404
    assert intruder.get("/api/v1/time-off/me").json()["entries"] == []


# --- Resumen del equipo ----------------------------------------------------------------------------------


def test_team_summary_visibility(make_user, client_for) -> None:  # type: ignore[no-untyped-def]
    project_a, project_b = uuid.uuid4(), uuid.uuid4()
    in_a = make_user((Role.DEVELOPER, ScopeType.PROJECT, project_a))
    in_b = make_user((Role.DEVELOPER, ScopeType.PROJECT, project_b))
    for person in (in_a, in_b):
        _off(client_for(person), "3")
    _makeup(client_for(in_a), "1")

    ceo = client_for(make_user(Role.CEO)).get("/api/v1/time-off/team").json()["people"]
    assert {p["user_id"] for p in ceo} == {str(in_a.id), str(in_b.id)}
    row_a = next(p for p in ceo if p["user_id"] == str(in_a.id))
    assert (row_a["hours_off"], row_a["hours_made_up"], row_a["pending"]) == ("3.00", "1.00", "2.00")
    assert set(row_a) == {"user_id", "name", "hours_off", "hours_made_up", "pending"}  # Sin motivos.

    leader_a = client_for(make_user((Role.PROJECT, ScopeType.PROJECT, project_a)))
    assert [p["user_id"] for p in leader_a.get("/api/v1/time-off/team").json()["people"]] == [str(in_a.id)]

    assert client_for(in_b).get("/api/v1/time-off/team").status_code == 403


# --- Rangos de días y detalle diario ---------------------------------------------------------------------


def _monday(weeks_ago: int = 2) -> date:
    today = timezone.localdate()
    return today - timedelta(days=today.weekday() + 7 * weeks_ago)


def test_range_registers_hours_on_each_working_day(api) -> None:  # type: ignore[no-untyped-def]
    start = _monday()
    end = start + timedelta(days=6)  # Lunes a domingo.
    response = _off(api, "2", date=start.isoformat(), end_date=end.isoformat())
    assert response.status_code == 201, response.json()
    days = [e["date"] for e in response.json()["entries"]]
    assert days == [(start + timedelta(days=i)).isoformat() for i in range(5)]  # Sin sábado ni domingo.
    assert {e["hours"] for e in response.json()["entries"]} == {"2.00"}
    assert _summary(api)["hours_off"] == "10.00"
    assert AuditEvent.objects.filter(action="timeoff.entry.created").count() == 5


def test_range_can_include_weekends(api) -> None:  # type: ignore[no-untyped-def]
    start = _monday()
    response = _off(
        api, "2", date=start.isoformat(), end_date=(start + timedelta(days=6)).isoformat(), skip_weekends=False
    )
    assert len(response.json()["entries"]) == 7
    assert _summary(api)["hours_off"] == "14.00"


@pytest.mark.parametrize(
    ("offset_end", "skip", "message"),
    [(-1, True, "posterior"), (31, True, "máximo"), (1, True, "hábiles")],
)
def test_invalid_ranges(api, offset_end: int, skip: bool, message: str) -> None:  # type: ignore[no-untyped-def]
    start = _monday() + timedelta(days=5)  # Sábado (para el caso «sin días hábiles»: sábado-domingo).
    response = _off(
        api, date=start.isoformat(), end_date=(start + timedelta(days=offset_end)).isoformat(), skip_weekends=skip
    )
    assert response.status_code == 422
    assert message in response.json()["detail"]


def test_day_cannot_exceed_24_hours_off(api) -> None:  # type: ignore[no-untyped-def]
    assert _off(api, "20").status_code == 201
    response = _off(api, "4.25")
    assert response.status_code == 422
    assert "24 h" in response.json()["detail"]
    assert _off(api, "4").status_code == 201


def test_daily_breakdown_for_month(api) -> None:  # type: ignore[no-untyped-def]
    start = _monday()
    if (start + timedelta(days=1)).month != start.month:  # Lunes y martes en el mismo mes.
        start -= timedelta(days=7)
    _off(api, "2", date=start.isoformat(), end_date=(start + timedelta(days=1)).isoformat())
    _off(api, "1.5", date=start.isoformat())
    _makeup(api, "1", date=(start + timedelta(days=1)).isoformat())

    month = start.strftime("%Y-%m")
    response = api.get(f"/api/v1/time-off/daily?month={month}")
    assert response.status_code == 200
    days = {d["date"]: d for d in response.json()["days"]}
    assert len(days) >= 28  # Todos los días del mes, incluidos los que están en cero.
    assert days[start.isoformat()] == {"date": start.isoformat(), "hours_off": "3.50", "hours_made_up": "0.00"}
    second = (start + timedelta(days=1)).isoformat()
    assert (days[second]["hours_off"], days[second]["hours_made_up"]) == ("2.00", "1.00")

    assert api.get("/api/v1/time-off/daily?month=2026-13").status_code == 400
    assert api.get("/api/v1/time-off/daily?month=nov").status_code == 400

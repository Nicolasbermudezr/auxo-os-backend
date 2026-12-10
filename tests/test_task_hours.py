"""Tareas: tipo (funcionalidad, mejora, bug), horas estimadas y horas reales registradas (uso interno)."""

from __future__ import annotations

from datetime import timedelta
from typing import Any
from uuid import UUID

import pytest
from django.utils import timezone

from auxo.access.roles import Role, ScopeType
from auxo.audit.models import AuditEvent
from auxo.delivery.models import TaskTimeLog

pytestmark = pytest.mark.django_db


@pytest.fixture
def setup(make_user, companies, client_for) -> dict[str, Any]:  # type: ignore[no-untyped-def]
    ceo = make_user(Role.CEO)
    api = client_for(ceo)
    client = api.post("/api/v1/clients", {"company_id": str(companies["llc"].id), "name": "ACME"}, format="json")
    project = api.post(
        "/api/v1/projects",
        {
            "company_id": str(companies["llc"].id),
            "client_id": client.json()["id"],
            "name": "Proyecto ACME",
            "code": "ACME",
            "billing_model": "HOURLY",
            "currency": "USD",
        },
        format="json",
    ).json()
    dev = make_user((Role.DEVELOPER, ScopeType.PROJECT, UUID(project["id"])))
    other = make_user((Role.DEVELOPER, ScopeType.PROJECT, UUID(project["id"])))
    return {"ceo": api, "dev": client_for(dev), "other": client_for(other), "project": project["id"]}


def _task(api, project_id: str, **extra: Any) -> dict[str, Any]:  # type: ignore[no-untyped-def]
    response = api.post(f"/api/v1/projects/{project_id}/tasks", {"title": "Login", **extra}, format="json")
    assert response.status_code == 201, response.json()
    return response.json()  # type: ignore[no-any-return]


def _log(api, task_id: str, hours: str = "2.5", days_ago: int = 0):  # type: ignore[no-untyped-def]
    work_date = (timezone.localdate() - timedelta(days=days_ago)).isoformat()
    return api.post(f"/api/v1/tasks/{task_id}/time-logs", {"work_date": work_date, "hours": hours}, format="json")


def test_task_kind_and_estimate(setup) -> None:  # type: ignore[no-untyped-def]
    task = _task(setup["dev"], setup["project"], kind="IMPROVEMENT", estimated_hours="6")
    assert task["kind"] == "IMPROVEMENT"
    assert task["estimated_hours"] == "6.00"
    assert task["logged_hours"] == "0.00"
    default = _task(setup["dev"], setup["project"])
    assert default["kind"] == "FEATURE"
    assert default["estimated_hours"] is None

    response = setup["ceo"].patch(
        f"/api/v1/tasks/{task['id']}",
        {"kind": "BUG", "estimated_hours": None},
        format="json",
        HTTP_IF_MATCH=f'"{task["version"]}"',
    )
    assert response.status_code == 200, response.json()
    assert response.json()["kind"] == "BUG"
    assert response.json()["estimated_hours"] is None


@pytest.mark.parametrize("bad", [{"kind": "OTRO"}, {"estimated_hours": "0"}, {"estimated_hours": "-2"}])
def test_task_rejects_bad_kind_or_hours(setup, bad) -> None:  # type: ignore[no-untyped-def]
    response = setup["dev"].post(f"/api/v1/projects/{setup['project']}/tasks", {"title": "X1", **bad}, format="json")
    assert response.status_code == 400


def test_log_time_adds_up_on_board_and_is_audited(setup) -> None:  # type: ignore[no-untyped-def]
    task = _task(setup["dev"], setup["project"], estimated_hours="4")
    assert _log(setup["dev"], task["id"], "2.5").status_code == 201
    assert _log(setup["other"], task["id"], "3", days_ago=1).status_code == 201
    board = setup["dev"].get(f"/api/v1/projects/{setup['project']}/tasks").json()
    assert board["tasks"][0]["logged_hours"] == "5.50"
    logs = setup["dev"].get(f"/api/v1/tasks/{task['id']}/time-logs").json()
    # Quien no tiene TIMESHEET_VIEW_OTHERS ve solo sus horas; Dirección ve todas.
    assert [entry["hours"] for entry in logs] == ["2.50"]
    assert setup["other"].get(f"/api/v1/tasks/{task['id']}/time-logs").json()[0]["hours"] == "3.00"
    assert [entry["hours"] for entry in setup["ceo"].get(f"/api/v1/tasks/{task['id']}/time-logs").json()] == [
        "2.50",
        "3.00",
    ]
    assert AuditEvent.objects.filter(action="delivery.task.time_logged", entity_id=task["id"]).count() == 2


@pytest.mark.parametrize(("hours", "days_ago"), [("2", -1), ("2", 61), ("25", 0), ("0", 0)])
def test_log_time_rejects_bad_dates_and_hours(setup, hours, days_ago) -> None:  # type: ignore[no-untyped-def]
    task = _task(setup["dev"], setup["project"])
    assert _log(setup["dev"], task["id"], hours, days_ago).status_code in {400, 422}


def test_log_time_caps_24_hours_per_day(setup) -> None:  # type: ignore[no-untyped-def]
    a = _task(setup["dev"], setup["project"])
    b = _task(setup["dev"], setup["project"], title="Otra")
    assert _log(setup["dev"], a["id"], "20").status_code == 201
    assert _log(setup["dev"], b["id"], "5").status_code == 422


def test_outsider_cannot_see_or_log(setup, make_user, client_for) -> None:  # type: ignore[no-untyped-def]
    task = _task(setup["dev"], setup["project"])
    outsider = client_for(make_user(Role.PLATFORM_ADMIN))
    assert _log(outsider, task["id"]).status_code in {403, 404}
    assert outsider.get(f"/api/v1/tasks/{task['id']}/time-logs").status_code in {403, 404}


def test_only_author_or_c_level_deletes_log(setup) -> None:  # type: ignore[no-untyped-def]
    task = _task(setup["dev"], setup["project"])
    log_id = _log(setup["dev"], task["id"]).json()["id"]
    assert setup["other"].delete(f"/api/v1/time-logs/{log_id}").status_code == 403
    assert setup["dev"].delete(f"/api/v1/time-logs/{log_id}").status_code == 204
    second = _log(setup["dev"], task["id"]).json()["id"]
    assert setup["ceo"].delete(f"/api/v1/time-logs/{second}").status_code == 204
    assert not TaskTimeLog.objects.exists()
    assert AuditEvent.objects.filter(action="delivery.task.time_log_deleted").count() == 2


def test_billable_fields_need_feature_edit_and_are_audited(setup) -> None:  # type: ignore[no-untyped-def]
    task = _task(setup["dev"], setup["project"], kind="BUG", estimated_hours="2")
    url = f"/api/v1/tasks/{task['id']}"
    etag = f'"{task["version"]}"'
    for body in ({"kind": "FEATURE"}, {"estimated_hours": "50"}):
        assert setup["dev"].patch(url, body, format="json", HTTP_IF_MATCH=etag).status_code == 403
    # Un valor sin cambio o un campo no facturable sigue permitido para el equipo.
    assert (
        setup["dev"].patch(url, {"kind": "BUG", "title": "Otro"}, format="json", HTTP_IF_MATCH=etag).status_code == 200
    )
    etag = f'"{task["version"] + 1}"'
    response = setup["ceo"].patch(url, {"estimated_hours": "5"}, format="json", HTTP_IF_MATCH=etag)
    assert response.status_code == 200, response.json()
    event = AuditEvent.objects.filter(action="delivery.task.updated", entity_id=task["id"]).latest("occurred_at")
    assert event.changes["before"] == {"estimated_hours": "2.00"}

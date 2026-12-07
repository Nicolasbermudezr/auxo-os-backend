"""Tablero Kanban: tareas por proyecto (alcance, asignación, orden, concurrencia) y tablero de funcionalidades."""

from __future__ import annotations

from typing import Any

import pytest

from auxo.access.roles import Role, ScopeType
from auxo.audit.models import AuditEvent
from auxo.delivery.models import Project, Task

pytestmark = pytest.mark.django_db


@pytest.fixture
def ceo(make_user):  # type: ignore[no-untyped-def]
    return make_user(Role.CEO)


@pytest.fixture
def board(ceo, companies, client_for) -> dict[str, Any]:  # type: ignore[no-untyped-def]
    api = client_for(ceo)
    client = api.post("/api/v1/clients", {"company_id": str(companies["llc"].id), "name": "ACME"}, format="json")
    out: dict[str, Any] = {"api": api}
    for code in ("ACME", "OTRO"):
        project = api.post(
            "/api/v1/projects",
            {
                "company_id": str(companies["llc"].id),
                "client_id": client.json()["id"],
                "name": f"Proyecto {code}",
                "code": code,
                "billing_model": "FIXED_PRICE",
                "currency": "USD",
            },
            format="json",
        )
        assert project.status_code == 201, project.json()
        out[code] = project.json()["id"]
    return out


def _create(api, project_id: str, **extra: Any):  # type: ignore[no-untyped-def]
    return api.post(f"/api/v1/projects/{project_id}/tasks", {"title": "Diseñar login", **extra}, format="json")


def _move(api, task: dict[str, Any], status: str, position: int = 0):  # type: ignore[no-untyped-def]
    return api.post(
        f"/api/v1/tasks/{task['id']}/move",
        {"status": status, "position": position},
        format="json",
        HTTP_IF_MATCH=f'"{task["version"]}"',
    )


def _board(api, project_id: str) -> dict[str, Any]:  # type: ignore[no-untyped-def]
    response = api.get(f"/api/v1/projects/{project_id}/tasks")
    assert response.status_code == 200, response.json()
    return response.json()  # type: ignore[no-any-return]


def _column(api, project_id: str, status: str) -> list[str]:  # type: ignore[no-untyped-def]
    return [t["title"] for t in _board(api, project_id)["tasks"] if t["status"] == status]


# --- Permisos y alcance -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("role", "expected"),
    [
        (Role.CEO, 201),
        (Role.CTO, 201),
        (Role.PROJECT, 201),
        (Role.DEVELOPER, 201),
        (Role.QA, 201),
        (Role.DESIGN, 201),
        (Role.DEVOPS, 201),
        (Role.PLATFORM_ADMIN, 403),
    ],
)
def test_create_task_matrix(role, expected, board, make_user, client_for) -> None:  # type: ignore[no-untyped-def]
    project = Project.objects.get(id=board["ACME"])
    scope = ScopeType.GLOBAL if role in {Role.CEO, Role.CTO, Role.PLATFORM_ADMIN} else ScopeType.PROJECT
    user = make_user((role, scope, None if scope == ScopeType.GLOBAL else project.id))
    assert _create(client_for(user), board["ACME"]).status_code == expected


def test_out_of_scope_project_is_404(board, make_user, client_for) -> None:  # type: ignore[no-untyped-def]
    dev = make_user((Role.DEVELOPER, ScopeType.PROJECT, Project.objects.get(id=board["ACME"]).id))
    api = client_for(dev)
    assert api.get(f"/api/v1/projects/{board['OTRO']}/tasks").status_code == 404
    other = _create(board["api"], board["OTRO"]).json()
    assert _move(api, other, "DONE").status_code == 404


def test_create_numbers_and_audits(board) -> None:  # type: ignore[no-untyped-def]
    api = board["api"]
    first = _create(api, board["ACME"]).json()
    second = _create(api, board["ACME"], title="Segunda").json()
    assert (first["number"], second["number"]) == (1, 2)
    assert first["status"] == "TODO"
    assert _column(api, board["ACME"], "TODO") == ["Diseñar login", "Segunda"]
    assert AuditEvent.objects.filter(action="delivery.task.created").count() == 2


# --- Responsable ---------------------------------------------------------------------------------------


def test_assignee_must_be_project_member(board, make_user) -> None:  # type: ignore[no-untyped-def]
    project = Project.objects.get(id=board["ACME"])
    member = make_user((Role.DEVELOPER, ScopeType.PROJECT, project.id))
    outsider = make_user((Role.DEVELOPER, ScopeType.PROJECT, Project.objects.get(id=board["OTRO"]).id))
    admin_only = make_user(Role.PLATFORM_ADMIN)
    api = board["api"]

    ok = _create(api, board["ACME"], assignee_id=str(member.id))
    assert ok.status_code == 201
    assert ok.json()["assignee_name"] == member.full_name
    for user in (outsider, admin_only):
        assert _create(api, board["ACME"], assignee_id=str(user.id)).status_code == 422

    members = {m["id"] for m in _board(api, board["ACME"])["members"]}
    assert str(member.id) in members
    assert str(outsider.id) not in members
    assert str(admin_only.id) not in members


def test_reassign_with_if_match(board, make_user) -> None:  # type: ignore[no-untyped-def]
    project = Project.objects.get(id=board["ACME"])
    member = make_user((Role.QA, ScopeType.PROJECT, project.id))
    api = board["api"]
    task = _create(api, board["ACME"]).json()
    url = f"/api/v1/tasks/{task['id']}"
    body = {"assignee_id": str(member.id)}
    assert api.patch(url, body, format="json").status_code == 428
    assert api.patch(url, body, format="json", HTTP_IF_MATCH='"99"').status_code == 412
    updated = api.patch(url, body, format="json", HTTP_IF_MATCH=f'"{task["version"]}"')
    assert updated.status_code == 200
    assert updated.json()["assignee"] == str(member.id)


def test_feature_must_belong_to_same_project(board) -> None:  # type: ignore[no-untyped-def]
    api = board["api"]
    other_feature = api.post(
        f"/api/v1/projects/{board['OTRO']}/features", {"title": "Otra cosa", "source_channel": "EMAIL"}, format="json"
    ).json()
    own_feature = api.post(
        f"/api/v1/projects/{board['ACME']}/features", {"title": "Reporte", "source_channel": "EMAIL"}, format="json"
    ).json()
    assert _create(api, board["ACME"], feature_id=other_feature["id"]).status_code == 422
    linked = _create(api, board["ACME"], feature_id=own_feature["id"])
    assert linked.status_code == 201
    assert linked.json()["feature_number"] == own_feature["number"]


# --- Mover tarjetas ------------------------------------------------------------------------------------


def test_move_between_columns_and_reorder(board, make_user, client_for) -> None:  # type: ignore[no-untyped-def]
    dev = make_user((Role.DEVELOPER, ScopeType.PROJECT, Project.objects.get(id=board["ACME"]).id))
    api = client_for(dev)
    a = _create(api, board["ACME"], title="TA").json()
    b = _create(api, board["ACME"], title="TB").json()
    c = _create(api, board["ACME"], title="TC").json()

    moved = _move(api, a, "IN_PROGRESS")
    assert moved.status_code == 200
    assert moved.json()["status"] == "IN_PROGRESS"
    assert _move(api, b, "IN_PROGRESS", position=0).status_code == 200
    assert _column(api, board["ACME"], "IN_PROGRESS") == ["TB", "TA"]
    assert _column(api, board["ACME"], "TODO") == ["TC"]

    # Reordenar dentro de la misma columna (TC pasa arriba de TB).
    assert _move(api, c, "IN_PROGRESS", position=0).status_code == 200
    a_now = next(t for t in _board(api, board["ACME"])["tasks"] if t["title"] == "TA")
    assert _move(api, a_now, "IN_PROGRESS", position=0).status_code == 200
    assert _column(api, board["ACME"], "IN_PROGRESS") == ["TA", "TC", "TB"]

    # Posición fuera de rango: va al final.
    a_now = next(t for t in _board(api, board["ACME"])["tasks"] if t["title"] == "TA")
    assert _move(api, a_now, "DONE", position=999).status_code == 200
    assert AuditEvent.objects.filter(action="delivery.task.moved").count() == 5


def test_move_requires_current_version(board) -> None:  # type: ignore[no-untyped-def]
    api = board["api"]
    task = _create(api, board["ACME"]).json()
    assert _move(api, task, "IN_PROGRESS").status_code == 200
    assert _move(api, task, "DONE").status_code == 412  # versión vieja
    without_version = api.post(f"/api/v1/tasks/{task['id']}/move", {"status": "DONE", "position": 0}, format="json")
    assert without_version.status_code == 428


def test_invalid_column_rejected(board) -> None:  # type: ignore[no-untyped-def]
    api = board["api"]
    task = _create(api, board["ACME"]).json()
    assert _move(api, task, "CLOSED").status_code == 400


def test_board_read_only_when_project_not_active(board) -> None:  # type: ignore[no-untyped-def]
    api = board["api"]
    task = _create(api, board["ACME"]).json()
    Project.objects.filter(id=board["ACME"]).update(status=Project.Status.ON_HOLD)
    assert _board(api, board["ACME"])["can_edit"] is False
    assert _move(api, task, "DONE").status_code == 422
    assert _create(api, board["ACME"]).status_code == 422
    assert Task.objects.get(id=task["id"]).status == "TODO"


# --- Tablero de funcionalidades --------------------------------------------------------------------------


def test_feature_board_lists_allowed_transitions(board, make_user, client_for) -> None:  # type: ignore[no-untyped-def]
    project = Project.objects.get(id=board["ACME"])
    board["api"].post(
        f"/api/v1/projects/{board['ACME']}/features", {"title": "Reporte", "source_channel": "EMAIL"}, format="json"
    )
    ceo_view = board["api"].get(f"/api/v1/projects/{board['ACME']}/board/features").json()["features"]
    assert {t["to"] for t in ceo_view[0]["available_transitions"]} == {"ESTIMATING", "CANCELLED"}

    dev = make_user((Role.DEVELOPER, ScopeType.PROJECT, project.id))
    dev_view = client_for(dev).get(f"/api/v1/projects/{board['ACME']}/board/features").json()["features"]
    assert dev_view[0]["available_transitions"] == []

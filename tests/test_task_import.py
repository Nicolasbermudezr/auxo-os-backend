# ruff: noqa: F811  (las fixtures importadas de test_tasks se reciben como argumentos)
"""Carga de tareas desde Excel / Google Sheets: lectura de la hoja, vista previa, responsables y todo-o-nada."""

from __future__ import annotations

from datetime import date
from typing import Any

import pytest

from auxo.access.roles import Role, ScopeType
from auxo.audit.models import AuditEvent
from auxo.delivery import task_import
from auxo.delivery.models import Project, Task

from .test_tasks import board, ceo  # noqa: F401  (fixtures reutilizadas)

pytestmark = pytest.mark.django_db


def _import(api, project_id: str, text: str, **extra: Any):  # type: ignore[no-untyped-def]
    return api.post(f"/api/v1/projects/{project_id}/tasks/import", {"text": text, **extra}, format="json")


@pytest.fixture
def dev(board, make_user):  # type: ignore[no-untyped-def]
    user = make_user((Role.DEVELOPER, ScopeType.PROJECT, Project.objects.get(id=board["ACME"]).id))
    user.full_name = "María Pérez"
    user.save(update_fields=["full_name"])
    return user


# --- Lectura de la hoja (sin base de datos) -------------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        "Título,Responsable,Fecha límite\nLogin,ana@x.co,15/12/2026\n",  # CSV (Sheets, Excel en inglés)
        "﻿Título;Responsable;Fecha límite\r\nLogin;ana@x.co;15/12/2026\r\n",  # Excel en español con BOM
        "titulo\tresponsable\tfecha limite\nLogin\tana@x.co\t2026-12-15\n",  # celdas pegadas
        "sep=;\nTítulo;Responsable;Fecha límite\nLogin;ana@x.co;15/12/2026\n",  # Excel con línea «sep=»
    ],
)
def test_parse_formats(text: str) -> None:
    rows = task_import.parse_sheet(text)
    assert len(rows) == 1
    assert (rows[0].title, rows[0].assignee_text, rows[0].due_date) == ("Login", "ana@x.co", date(2026, 12, 15))
    assert rows[0].line == (3 if text.startswith("sep") else 2)


def test_parse_values_and_row_errors() -> None:
    text = (
        "Título,Descripción,Prioridad,Estado,Fecha límite\n"
        'Uno,"Varias\nlíneas",alta,En curso,\n'
        ",,,,\n"  # vacía: se ignora
        "X,,rápida,Archivada,31/02/2026\n"
    )
    first, second = task_import.parse_sheet(text)
    assert (first.description, first.priority, first.status) == ("Varias\nlíneas", "HIGH", "IN_PROGRESS")
    assert second.line == 5
    assert len(second.errors) == 4  # título corto, prioridad, estado, fecha


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("", "vacía"),
        ("Nombre del cliente,Monto\nA,1\n", "Falta la columna «Título»"),
        ("Título,Tarea\nA,B\n", "repetida"),
        ("Título\n", "solo tiene encabezados"),
        ("Título\n" + "Tarea\n" * 201, "Máximo 200"),
    ],
)
def test_sheet_errors(text: str, message: str) -> None:
    with pytest.raises(task_import.SheetError, match=message):
        task_import.parse_sheet(text)


# --- Vista previa y carga -----------------------------------------------------------------------------------


def test_preview_does_not_create_and_matches_assignee(board, dev) -> None:  # type: ignore[no-untyped-def]
    text = f"Título,Responsable\nPor correo,{dev.email.upper()}\nPor nombre,maria perez\nSin responsable,\n"
    response = _import(board["api"], board["ACME"], text)
    assert response.status_code == 200, response.json()
    body = response.json()
    assert body["error_count"] == 0
    assert [r["assignee_id"] for r in body["rows"]] == [str(dev.id), str(dev.id), None]
    assert any(m["id"] == str(dev.id) for m in body["members"])
    assert Task.objects.count() == 0


def test_unknown_assignee_is_row_error_and_blocks_commit(board, make_user) -> None:  # type: ignore[no-untyped-def]
    outsider = make_user((Role.DEVELOPER, ScopeType.PROJECT, Project.objects.get(id=board["OTRO"]).id))
    text = f"Título,Responsable\nBien,\nMal,{outsider.email}\n"
    body = _import(board["api"], board["ACME"], text).json()
    assert body["error_count"] == 1
    assert "no está activo en el equipo" in body["rows"][1]["assignee_error"]
    assert body["rows"][1]["errors"] == []

    response = _import(board["api"], board["ACME"], text, commit=True)
    assert response.status_code == 422
    assert Task.objects.count() == 0  # todo o nada


def test_commit_creates_tasks_in_their_columns(board, dev) -> None:  # type: ignore[no-untyped-def]
    api = board["api"]
    feature = api.post(
        f"/api/v1/projects/{board['ACME']}/features",
        {"title": "Autenticación", "source_channel": "EMAIL"},
        format="json",
    ).json()
    api.post(f"/api/v1/projects/{board['ACME']}/tasks", {"title": "Existente"}, format="json")
    text = (
        "Título,Responsable,Prioridad,Estado,Funcionalidad,Fecha límite\n"
        f"Pantalla de login,{dev.email},Urgente,Por hacer,#{feature['number']},20/12/2026\n"
        "Revisar contraste,,Baja,En revisión,,\n"
    )
    response = _import(api, board["ACME"], text, commit=True)
    assert response.status_code == 201, response.json()
    assert response.json()["created"] == [2, 3]

    login = Task.objects.get(title="Pantalla de login")
    assert (login.assignee_id, login.priority, login.status, login.position) == (dev.id, "URGENT", "TODO", 1)
    assert login.feature_id is not None
    assert login.due_date == date(2026, 12, 20)
    review = Task.objects.get(title="Revisar contraste")
    assert (review.status, review.position, review.assignee_id) == ("IN_REVIEW", 0, None)
    assert AuditEvent.objects.filter(action="delivery.task.imported").count() == 1
    assert AuditEvent.objects.filter(action="delivery.task.created", changes__source="import").count() == 2


def test_assignees_from_preview_override_sheet(board, dev) -> None:  # type: ignore[no-untyped-def]
    text = "Título,Responsable\nUna,alguien@fuera.co\nDos,\n"
    response = _import(board["api"], board["ACME"], text, commit=True, assignees=[str(dev.id), None])
    assert response.status_code == 201, response.json()
    assert Task.objects.get(title="Una").assignee_id == dev.id
    assert Task.objects.get(title="Dos").assignee_id is None

    misaligned = _import(board["api"], board["ACME"], text, assignees=[str(dev.id)])
    assert misaligned.status_code == 422


def test_duplicates_are_warnings_and_unknown_feature_is_error(board) -> None:  # type: ignore[no-untyped-def]
    api = board["api"]
    api.post(f"/api/v1/projects/{board['ACME']}/tasks", {"title": "Login"}, format="json")
    body = _import(api, board["ACME"], "Título,Funcionalidad\nlogin,\nOtra,\notra,\nZ9,99\n").json()
    rows = body["rows"]
    assert rows[0]["warnings"]
    assert rows[2]["warnings"]
    assert not rows[1]["warnings"]
    assert "no existe" in rows[3]["errors"][0]
    assert body["error_count"] == 1


def test_permissions_and_scope(board, make_user, client_for) -> None:  # type: ignore[no-untyped-def]
    admin = client_for(make_user(Role.PLATFORM_ADMIN))
    assert _import(admin, board["ACME"], "Título\nA1\n").status_code == 403
    dev = make_user((Role.DEVELOPER, ScopeType.PROJECT, Project.objects.get(id=board["ACME"]).id))
    assert _import(client_for(dev), board["OTRO"], "Título\nA1\n").status_code == 404
    assert _import(client_for(dev), board["ACME"], "Título\nA1\n", commit=True).status_code == 201

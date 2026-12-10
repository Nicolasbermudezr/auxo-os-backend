"""Peticiones de clientes: solo PM (en sus proyectos), CTO y CEO; máquina de estados con guardas; evidencia
(archivo o Google Drive) y tareas del tablero con su estimación."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile

from auxo.access.roles import Role, ScopeType
from auxo.audit.models import AuditEvent
from auxo.delivery.models import Task

pytestmark = pytest.mark.django_db

R = "/api/v1/intake/requests"
PDF = b"%PDF-1.7\n1 0 obj\n<<>>\nendobj\ntrailer\n<<>>\n%%EOF\n"
DOC_ID = "1AbCdEfGhIjKlMnOpQrStUvWxYz0123456789"


@pytest.fixture(autouse=True)
def files_dir(settings: Any, tmp_path: Path) -> Path:
    settings.AUXO_EVIDENCE_ROOT = str(tmp_path)
    return tmp_path


def _project(ceo, companies, code: str) -> dict[str, Any]:  # type: ignore[no-untyped-def]
    body = {"company_id": str(companies["llc"].id), "name": f"Cliente {code}"}
    client = ceo.post("/api/v1/clients", body, format="json")
    response = ceo.post(
        "/api/v1/projects",
        {
            "company_id": str(companies["llc"].id),
            "client_id": client.json()["id"],
            "name": f"Proyecto {code}",
            "code": code,
            "billing_model": "HOURLY",
            "currency": "USD",
        },
        format="json",
    )
    assert response.status_code == 201, response.json()
    return response.json()  # type: ignore[no-any-return]


@pytest.fixture
def ctx(make_user, client_for, companies) -> dict[str, Any]:  # type: ignore[no-untyped-def]
    ceo = client_for(make_user(Role.CEO))
    project = _project(ceo, companies, "ACME-01")
    other = _project(ceo, companies, "BETA-01")
    pm_user = make_user((Role.PROJECT, ScopeType.PROJECT, project["id"]), email="pm@auxo.co")
    return {
        "ceo": ceo,
        "cto": client_for(make_user(Role.CTO, email="cto@auxo.co")),
        "pm": client_for(pm_user),
        "pm_user": pm_user,
        "dev": client_for(make_user(Role.DEVELOPER, email="dev@auxo.co")),
        "project": project,
        "other": other,
    }


def _create(api, project: dict[str, Any], **extra: Any) -> dict[str, Any]:  # type: ignore[no-untyped-def]
    body = {"project_id": project["id"], "title": "Exportar reportes a Excel", "source_channel": "EMAIL", **extra}
    response = api.post(R, body, format="json")
    assert response.status_code == 201, response.json()
    return response.json()  # type: ignore[no-any-return]


def _move(api, req: dict[str, Any], to: str, note: str = ""):  # type: ignore[no-untyped-def]
    return api.post(
        f"{R}/{req['id']}/transition", {"to": to, "note": note}, format="json", HTTP_IF_MATCH=f'"{req["version"]}"'
    )


def _task(api, req: dict[str, Any], hours: str | None = "8", title: str = "Endpoint de exportación"):  # type: ignore[no-untyped-def]
    body: dict[str, Any] = {"title": title, "kind": "FEATURE"}
    if hours is not None:
        body["estimated_hours"] = hours
    return api.post(f"{R}/{req['id']}/tasks", body, format="json")


def test_only_pm_cto_and_ceo_reach_requests(ctx) -> None:  # type: ignore[no-untyped-def]
    assert ctx["dev"].get(R).status_code == 403
    assert ctx["dev"].post(R, {}, format="json").status_code == 403
    for api in (ctx["pm"], ctx["cto"], ctx["ceo"]):
        assert api.get(R).status_code == 200


def test_pm_sees_only_requests_of_their_projects(ctx) -> None:  # type: ignore[no-untyped-def]
    mine = _create(ctx["pm"], ctx["project"])
    theirs = _create(ctx["ceo"], ctx["other"], title="Otra cosa")
    listing = ctx["pm"].get(R).json()
    assert [r["id"] for r in listing["requests"]] == [mine["id"]]
    assert [p["id"] for p in listing["projects"]] == [ctx["project"]["id"]]
    assert ctx["pm"].get(f"{R}/{theirs['id']}").status_code == 404
    body = {"project_id": ctx["other"]["id"], "title": "Intento", "source_channel": "EMAIL"}
    assert ctx["pm"].post(R, body, format="json").status_code == 404
    # CTO y CEO ven ambas; el proyecto acota la lista y los conteos por estado.
    assert len(ctx["cto"].get(R).json()["requests"]) == 2
    assert ctx["cto"].get(R).json()["counts"]["RECEIVED"] == 2
    scoped = ctx["cto"].get(f"{R}?project={ctx['other']['id']}").json()
    assert [r["id"] for r in scoped["requests"]] == [theirs["id"]]
    assert scoped["counts"]["RECEIVED"] == 1
    assert mine["number"] == 1
    assert mine["status"] == "RECEIVED"
    assert mine["owner"]["id"] == str(ctx["pm_user"].id)
    assert [h["to_status"] for h in mine["history"]] == ["RECEIVED"]


def test_state_machine_with_guards_and_estimate_snapshot(ctx) -> None:  # type: ignore[no-untyped-def]
    pm = ctx["pm"]
    req = _create(pm, ctx["project"])
    # Salto inválido.
    assert _move(pm, req, "APPROVED").json()["type"].endswith("request-rule-violation")
    # Pedir información al cliente exige nota.
    assert _move(pm, req, "WAITING_CLIENT").status_code == 422
    req = _move(pm, req, "WAITING_CLIENT", "Falta el formato del archivo").json()
    req = _move(pm, req, "ESTIMATING").json()
    # Sin tareas no se cierra la estimación.
    assert _move(pm, req, "ESTIMATED").status_code == 422
    assert _task(pm, req, "8").status_code == 201
    req = _task(pm, req, None, "Pruebas").json()
    assert req["estimate"]["unestimated"] == 1
    assert _move(pm, req, "ESTIMATED").status_code == 422
    task_id = next(t["id"] for t in req["tasks"] if t["estimated_hours"] is None)
    Task.objects.filter(id=task_id).update(estimated_hours="4")
    req = pm.get(f"{R}/{req['id']}").json()
    req = _move(pm, req, "ESTIMATED").json()
    assert req["estimated_hours"] == "12.00"
    # Con la estimación presentada las tareas no cambian.
    assert _task(pm, req).status_code == 422
    # La aprobación exige nota, evidencia y otra persona distinta de quien estimó (PRICE_APPROVE exceptúa).
    assert _move(pm, req, "APPROVED").status_code == 422
    assert _move(pm, req, "APPROVED", "Correo del cliente").status_code == 422
    picked = {"name": "Aceptación", "file_id": DOC_ID, "mime_type": "application/vnd.google-apps.document"}
    assert pm.post(f"{R}/{req['id']}/evidence/google", picked, format="json").status_code == 201
    forbidden = _move(pm, req, "APPROVED", "Correo del cliente")
    assert forbidden.status_code == 422
    assert "otra persona" in forbidden.json()["detail"]
    req = pm.get(f"{R}/{req['id']}").json()
    req = _move(ctx["ceo"], req, "APPROVED", "Correo del cliente").json()
    assert req["status"] == "APPROVED"
    req = _move(pm, req, "IN_PROGRESS").json()
    # Trabajo adicional durante la ejecución: no altera lo presentado.
    req = _task(pm, req, "2", "Ajuste").json()
    assert req["estimated_hours"] == "12.00"
    assert req["estimate"]["hours"] == "14.00"
    assert _move(pm, req, "DELIVERED").status_code == 422
    Task.objects.filter(id__in=[t["id"] for t in req["tasks"]]).update(status=Task.Status.DONE)
    req = pm.get(f"{R}/{req['id']}").json()
    req = _move(pm, req, "DELIVERED").json()
    assert req["status"] == "DELIVERED"
    assert req["transitions"] == []
    assert req["can_edit"] is False
    # Versión vieja → 412.
    stale = {**req, "version": req["version"] - 1}
    assert _move(pm, stale, "CANCELLED", "x").status_code == 412
    assert AuditEvent.objects.filter(action="intake.request.transitioned").count() == 6


def test_tasks_are_created_on_the_board_and_linked(ctx) -> None:  # type: ignore[no-untyped-def]
    pm = ctx["pm"]
    req = _create(pm, ctx["project"])
    req = _task(pm, req, "5").json()
    created = req["tasks"][0]
    assert Task.objects.get(id=created["id"]).project_id.hex == ctx["project"]["id"].replace("-", "")
    # Vincular una tarea existente del tablero.
    board = pm.post(f"/api/v1/projects/{ctx['project']['id']}/tasks", {"title": "Tarea suelta"}, format="json")
    assert board.status_code == 201, board.json()
    linked = pm.post(f"{R}/{req['id']}/tasks/link", {"task_id": board.json()["id"]}, format="json")
    assert linked.status_code == 200, linked.json()
    assert len(linked.json()["tasks"]) == 2
    # Una tarea pertenece a lo sumo a una petición.
    second = _create(pm, ctx["project"], title="Segunda")
    again = pm.post(f"{R}/{second['id']}/tasks/link", {"task_id": board.json()["id"]}, format="json")
    assert again.status_code == 409
    # Quitarla no la borra del tablero.
    removed = pm.delete(f"{R}/{req['id']}/tasks/{board.json()['id']}")
    assert removed.status_code == 200
    assert len(removed.json()["tasks"]) == 1
    assert Task.objects.filter(id=board.json()["id"]).exists()


def test_file_and_google_evidence(ctx, files_dir) -> None:  # type: ignore[no-untyped-def]
    pm = ctx["pm"]
    req = _create(pm, ctx["project"])
    upload = SimpleUploadedFile("correo-cliente.pdf", PDF, content_type="application/pdf")
    response = pm.post(f"{R}/{req['id']}/evidence/file", {"file": upload, "description": "Correo"}, format="multipart")
    assert response.status_code == 201, response.json()
    ev = response.json()["evidence"][0]
    assert ev["kind"] == "FILE"
    assert "file_key" not in ev
    download = pm.get(f"{R}/evidence/{ev['id']}")
    assert download.status_code == 200
    assert b"".join(download.streaming_content) == PDF
    assert "attachment" in download["Content-Disposition"]
    # Ejecutables disfrazados no pasan.
    fake = SimpleUploadedFile("x.pdf", b"MZ\x90\x00 no es un pdf", content_type="application/pdf")
    assert pm.post(f"{R}/{req['id']}/evidence/file", {"file": fake}, format="multipart").status_code == 422

    # Google: el enlace lo arma el api, a partir del id o de un enlace de Google.
    picked = {"name": "Requerimientos", "file_id": DOC_ID, "mime_type": "application/vnd.google-apps.document"}
    response = pm.post(f"{R}/{req['id']}/evidence/google", picked, format="json")
    assert response.status_code == 201, response.json()
    google = next(e for e in response.json()["evidence"] if e["kind"] == "GOOGLE")
    assert google["url"] == f"https://docs.google.com/document/d/{DOC_ID}/edit"
    pasted = {"url": f"https://drive.google.com/file/d/{DOC_ID[:-1]}X/view?usp=sharing"}
    response = pm.post(f"{R}/{req['id']}/evidence/google", pasted, format="json")
    assert response.status_code == 201, response.json()
    duplicate = pm.post(f"{R}/{req['id']}/evidence/google", picked, format="json")
    assert duplicate.status_code == 409
    for bad in ("https://evil.example/document/d/abc", "javascript:alert(1)"):
        assert pm.post(f"{R}/{req['id']}/evidence/google", {"url": bad}, format="json").status_code == 422
    # Sin acceso al proyecto no se descarga ni se borra.
    outsider = ctx["dev"]
    assert outsider.get(f"{R}/evidence/{ev['id']}").status_code == 403
    assert pm.delete(f"{R}/evidence/{ev['id']}").status_code == 204
    assert list(files_dir.rglob("*.pdf")) == []
    assert pm.get(f"{R}/evidence/{ev['id']}").status_code == 404


def test_edit_request_and_owner_must_have_access(ctx, make_user) -> None:  # type: ignore[no-untyped-def]
    pm = ctx["pm"]
    req = _create(pm, ctx["project"])
    body = {
        "title": "Exportar a Excel y CSV",
        "description": "También CSV",
        "source_channel": "MEETING",
        "requested_by": "Ana, gerente",
        "requested_at": req["requested_at"],
        "priority": "HIGH",
        "due_date": None,
        "owner_id": None,
    }
    updated = pm.put(f"{R}/{req['id']}", body, format="json", HTTP_IF_MATCH=f'"{req["version"]}"')
    assert updated.status_code == 200, updated.json()
    assert updated.json()["title"] == "Exportar a Excel y CSV"
    assert updated.json()["owner"] is None
    dev = make_user(Role.DEVELOPER, email="otro@auxo.co")
    bad = {**body, "owner_id": str(dev.id)}
    response = pm.put(f"{R}/{req['id']}", bad, format="json", HTTP_IF_MATCH=f'"{updated.json()["version"]}"')
    assert response.status_code == 422


def test_other_person_without_price_approve_can_approve_with_evidence(ctx) -> None:  # type: ignore[no-untyped-def]
    pm = ctx["pm"]
    req = _create(pm, ctx["project"])
    req = _move(pm, _move(pm, req, "ANALYSIS").json(), "ESTIMATING").json()
    assert _task(pm, req, "8").status_code == 201
    req = pm.get(f"{R}/{req['id']}").json()
    req = _move(pm, req, "ESTIMATED").json()
    picked = {"name": "Aceptación", "file_id": DOC_ID, "mime_type": "application/vnd.google-apps.document"}
    assert pm.post(f"{R}/{req['id']}/evidence/google", picked, format="json").status_code == 201
    req = pm.get(f"{R}/{req['id']}").json()
    assert _move(ctx["cto"], req, "APPROVED", "Correo del cliente").json()["status"] == "APPROVED"


def test_task_kind_and_hours_frozen_while_request_is_estimated(ctx) -> None:  # type: ignore[no-untyped-def]
    pm = ctx["pm"]
    req = _create(pm, ctx["project"])
    req = _move(pm, _move(pm, req, "ANALYSIS").json(), "ESTIMATING").json()
    req = _task(pm, req, "8").json()
    task = req["tasks"][0]
    url = f"/api/v1/tasks/{task['id']}"
    patch = lambda body, version: pm.patch(url, body, format="json", HTTP_IF_MATCH=f'"{version}"')  # noqa: E731
    assert patch({"estimated_hours": "9"}, 1).status_code == 200
    req = pm.get(f"{R}/{req['id']}").json()
    req = _move(pm, req, "ESTIMATED").json()
    current = Task.objects.get(id=task["id"])
    assert patch({"estimated_hours": "1"}, current.version).status_code == 422
    assert patch({"kind": "BUG"}, current.version).status_code == 422
    assert patch({"title": "Otro título"}, current.version).status_code == 200

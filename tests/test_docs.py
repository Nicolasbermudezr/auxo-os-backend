"""Documentación de proyectos: páginas anidadas, permisos por proyecto, contenido validado, historial con
restauración y Google Drive (conexión por persona, vincular, importar y publicar) con un Google falso."""

from __future__ import annotations

import base64
import os
from typing import Any
from uuid import UUID, uuid4

import pytest

from auxo.access.roles import Role, ScopeType
from auxo.audit.models import AuditEvent
from auxo.delivery.models import Project
from auxo.docs import google
from auxo.docs.models import DocPageVersion, DriveLink, GoogleDriveConnection

pytestmark = pytest.mark.django_db

API = "/api/v1/docs"


def _doc(*paragraphs: str) -> dict[str, Any]:
    return {
        "type": "doc",
        "content": [{"type": "paragraph", "content": [{"type": "text", "text": p}]} for p in paragraphs],
    }


@pytest.fixture
def proj(make_user, companies, client_for) -> dict[str, Any]:  # type: ignore[no-untyped-def]
    ceo_user = make_user(Role.CEO, email="ceo@auxo.co")
    ceo = client_for(ceo_user)
    client = ceo.post("/api/v1/clients", {"company_id": str(companies["llc"].id), "name": "ACME"}, format="json")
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
    pid = UUID(project["id"])
    dev_user = make_user((Role.DEVELOPER, ScopeType.PROJECT, pid), email="dev@auxo.co")
    qa_user = make_user((Role.QA, ScopeType.PROJECT, pid), email="qa@auxo.co")
    outsider_user = make_user((Role.DEVELOPER, ScopeType.PROJECT, uuid4()), email="otro@auxo.co")
    return {
        "pid": str(pid),
        "ceo": ceo,
        "dev": client_for(dev_user),
        "dev_user": dev_user,
        "qa": client_for(qa_user),
        "outsider": client_for(outsider_user),
    }


def _create(api, pid: str, title: str = "Arquitectura", **extra: Any) -> dict[str, Any]:  # type: ignore[no-untyped-def]
    response = api.post(f"{API}/projects/{pid}/pages", {"title": title, **extra}, format="json")
    assert response.status_code == 201, response.json()
    return response.json()  # type: ignore[no-any-return]


def _save(api, page: dict[str, Any], version: int, **data: Any):  # type: ignore[no-untyped-def]
    return api.patch(f"{API}/pages/{page['id']}", data, format="json", HTTP_IF_MATCH=f'"{version}"')


# --- Páginas y permisos ------------------------------------------------------------------------------


def test_team_creates_reads_and_edits_outsiders_get_404(proj) -> None:  # type: ignore[no-untyped-def]
    page = _create(proj["dev"], proj["pid"], kind="TECHNICAL", content=_doc("Hola"))
    assert page["kind"] == "TECHNICAL"
    assert page["version"] == 1
    saved = _save(proj["qa"], page, 1, content=_doc("Hola", "QA estuvo aquí"))
    assert saved.status_code == 200
    assert saved["ETag"] == '"2"'
    detail = proj["ceo"].get(f"{API}/pages/{page['id']}").json()
    assert detail["content"] == _doc("Hola", "QA estuvo aquí")
    assert detail["updated_by"]["name"]
    tree = proj["dev"].get(f"{API}/projects/{proj['pid']}").json()
    assert [p["title"] for p in tree["pages"]] == ["Arquitectura"]
    assert tree["can_edit"] is True
    assert proj["outsider"].get(f"{API}/projects/{proj['pid']}").status_code == 404
    assert proj["outsider"].get(f"{API}/pages/{page['id']}").status_code == 404
    assert _save(proj["outsider"], page, 2, title="x").status_code == 404
    created = proj["outsider"].post(f"{API}/projects/{proj['pid']}/pages", {"title": "x"}, format="json")
    assert created.status_code == 404
    assert AuditEvent.objects.filter(action="docs.page.created", entity_id=page["id"]).exists()


def test_overview_lists_only_visible_projects(proj) -> None:  # type: ignore[no-untyped-def]
    page = _create(proj["dev"], proj["pid"], "Arquitectura")
    mine = proj["dev"].get(f"{API}/overview").json()
    assert [(p["id"], p["pages"]) for p in mine["projects"]] == [(proj["pid"], 1)]
    assert [r["id"] for r in mine["recent"]] == [page["id"]]
    assert mine["recent"][0]["project"]["code"] == "PORTAL"
    other = proj["outsider"].get(f"{API}/overview").json()
    assert other["projects"] == []
    assert other["recent"] == []


def test_concurrent_edit_is_rejected(proj) -> None:  # type: ignore[no-untyped-def]
    page = _create(proj["dev"], proj["pid"])
    assert _save(proj["dev"], page, 1, title="A").status_code == 200
    assert _save(proj["qa"], page, 1, title="B").status_code == 412
    assert proj["qa"].patch(f"{API}/pages/{page['id']}", {"title": "B"}, format="json").status_code == 428


def test_closed_project_is_read_only(proj) -> None:  # type: ignore[no-untyped-def]
    page = _create(proj["dev"], proj["pid"])
    Project.objects.filter(id=proj["pid"]).update(status=Project.Status.CLOSED)
    assert proj["dev"].get(f"{API}/pages/{page['id']}").json()["can_edit"] is False
    assert _save(proj["dev"], page, 1, title="x").status_code == 422
    assert proj["dev"].post(f"{API}/projects/{proj['pid']}/pages", {"title": "x"}, format="json").status_code == 422


def test_nested_pages_breadcrumb_moves_and_archive(proj) -> None:  # type: ignore[no-untyped-def]
    root = _create(proj["dev"], proj["pid"], "Producto")
    child = _create(proj["dev"], proj["pid"], "Requisitos", parent_id=root["id"])
    grandchild = _create(proj["dev"], proj["pid"], "Login", parent_id=child["id"])
    detail = proj["dev"].get(f"{API}/pages/{grandchild['id']}").json()
    assert [b["title"] for b in detail["breadcrumb"]] == ["Producto", "Requisitos"]
    assert [c["title"] for c in proj["dev"].get(f"{API}/pages/{root['id']}").json()["children"]] == ["Requisitos"]
    # No se puede mover una página dentro de su propia descendencia.
    assert _save(proj["dev"], root, 1, parent_id=grandchild["id"]).status_code == 422
    assert _save(proj["dev"], grandchild, 1, parent_id=None).status_code == 200
    response = proj["dev"].delete(f"{API}/pages/{root['id']}", HTTP_IF_MATCH='"1"')
    assert response.status_code == 204
    titles = [p["title"] for p in proj["dev"].get(f"{API}/projects/{proj['pid']}").json()["pages"]]
    assert titles == ["Login"]  # Producto y Requisitos se archivaron juntos; Login ya estaba en la raíz.


def test_content_is_sanitized(proj) -> None:  # type: ignore[no-untyped-def]
    dirty = {
        "type": "doc",
        "content": [
            {
                "type": "paragraph",
                "attrs": {"onclick": "alert(1)"},
                "content": [
                    {
                        "type": "text",
                        "text": "malo",
                        "marks": [{"type": "link", "attrs": {"href": "javascript:alert(1)"}}],
                    },
                    {
                        "type": "text",
                        "text": "bueno",
                        "marks": [{"type": "link", "attrs": {"href": "https://auxo.co"}}],
                    },
                ],
            },
            {"type": "iframe", "attrs": {"src": "https://evil"}},
            {"type": "heading", "attrs": {"level": 9}, "content": [{"type": "text", "text": "T"}]},
        ],
    }
    page = _create(proj["dev"], proj["pid"], content=dirty)
    assert page["content"] == {
        "type": "doc",
        "content": [
            {
                "type": "paragraph",
                "content": [
                    {"type": "text", "text": "malo"},
                    {
                        "type": "text",
                        "text": "bueno",
                        "marks": [{"type": "link", "attrs": {"href": "https://auxo.co"}}],
                    },
                ],
            },
            {"type": "heading", "attrs": {"level": 2}, "content": [{"type": "text", "text": "T"}]},
        ],
    }
    bad = proj["dev"].post(f"{API}/projects/{proj['pid']}/pages", {"title": "x", "content": "<b>"}, format="json")
    assert bad.status_code == 422


def test_versions_group_by_author_and_restore(proj) -> None:  # type: ignore[no-untyped-def]
    page = _create(proj["dev"], proj["pid"], content=_doc("v1"))
    _save(proj["dev"], page, 1, content=_doc("v1 editada"))  # Misma persona, < 10 min: misma versión.
    _save(proj["qa"], page, 2, content=_doc("v2 de QA"))  # Otra persona: versión nueva.
    versions = proj["dev"].get(f"{API}/pages/{page['id']}/versions").json()
    assert [v["number"] for v in versions] == [2, 1]
    first = proj["dev"].get(f"{API}/pages/{page['id']}/versions/{versions[1]['id']}").json()
    assert first["content"] == _doc("v1 editada")
    restored = proj["ceo"].post(
        f"{API}/pages/{page['id']}/restore", {"version_id": versions[1]["id"]}, format="json", HTTP_IF_MATCH='"3"'
    )
    assert restored.status_code == 200
    assert restored.json()["content"] == _doc("v1 editada")
    assert DocPageVersion.objects.filter(page_id=page["id"]).count() == 3
    assert AuditEvent.objects.filter(action="docs.page.restored").exists()


# --- Google Drive ------------------------------------------------------------------------------------


class FakeDrive:
    files: dict[str, dict[str, Any]] = {}
    shared: list[tuple[str, str]] = []
    exported = "<h1>Plan</h1><p>Del Drive</p>"

    def __init__(self, access_token: str) -> None:
        assert access_token == "access-1"

    def get_file(self, file_id: str) -> dict[str, Any]:
        if file_id not in self.files:
            raise google.GoogleError("no existe", code=404)
        return self.files[file_id]

    def export_html(self, file_id: str) -> str:
        return self.exported

    def create_doc(self, name: str, html: str) -> dict[str, Any]:
        info = {
            "id": "newdoc",
            "name": name,
            "mimeType": google.GOOGLE_DOC,
            "webViewLink": "https://docs.google.com/document/d/newdoc/edit",
        }
        self.files["newdoc"] = info
        return info

    def update_doc(self, file_id: str, name: str, html: str) -> dict[str, Any]:
        return {**self.files[file_id], "name": name}

    def share_with(self, file_id: str, email: str, role: str = "writer") -> None:
        self.shared.append((file_id, email))


@pytest.fixture
def drive(settings, monkeypatch) -> type[FakeDrive]:  # type: ignore[no-untyped-def]
    settings.AUXO_GOOGLE_DRIVE = {
        **settings.AUXO_GOOGLE_DRIVE,
        "CLIENT_ID": "client",
        "CLIENT_SECRET": "secret",
        "REDIRECT_URI": "http://localhost:3100/integrations/google/callback",
        "TOKEN_ENCRYPTION_KEY": base64.b64encode(os.urandom(32)).decode(),
        "PICKER_API_KEY": "browser-key",
        "APP_ID": "123456",
        "ALLOWED_DOMAINS": ["auxo.co"],
    }
    FakeDrive.files = {
        "doc1": {
            "id": "doc1",
            "name": "Especificación",
            "mimeType": google.GOOGLE_DOC,
            "webViewLink": "https://docs.google.com/document/d/doc1/edit",
        }
    }
    FakeDrive.shared = []
    monkeypatch.setattr(google, "Drive", FakeDrive)
    monkeypatch.setattr(google, "revoke", lambda token: None)
    return FakeDrive


def _connect(api, monkeypatch, email: str, scopes: str = f"{google.DRIVE_FILE_SCOPE} openid email"):  # type: ignore[no-untyped-def]
    monkeypatch.setattr(google, "exchange_code", lambda code: google.Tokens("access-1", "refresh-1", 3600, scopes))
    monkeypatch.setattr(google, "userinfo", lambda token: {"email": email, "email_verified": True})
    start = api.post(f"{API}/drive/connect", {}, format="json")
    assert start.status_code == 200
    url = start.json()["authorization_url"]
    assert "drive.file" in url
    assert "access_type=offline" in url
    state = url.split("state=")[1].split("&")[0]
    return api.post(f"{API}/drive/callback", {"code": "c", "state": state}, format="json")


def test_drive_not_configured_returns_503(proj) -> None:  # type: ignore[no-untyped-def]
    assert proj["dev"].get(f"{API}/drive").json()["configured"] is False
    assert proj["dev"].post(f"{API}/drive/connect", {}, format="json").status_code == 503


def test_connect_requires_same_company_account(proj, drive, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    assert _connect(proj["dev"], monkeypatch, "dev@gmail.com").status_code == 422
    assert _connect(proj["dev"], monkeypatch, "qa@auxo.co").status_code == 422
    assert _connect(proj["dev"], monkeypatch, "dev@auxo.co", scopes="openid email").status_code == 422
    assert _connect(proj["dev"], monkeypatch, "dev@auxo.co").status_code == 200
    conn = GoogleDriveConnection.objects.get(user=proj["dev_user"])
    assert "refresh-1" not in conn.refresh_token_enc  # Cifrado.
    status_ = proj["dev"].get(f"{API}/drive").json()
    assert status_ == {"configured": True, "picker": True, "connected": True, "email": "dev@auxo.co"}
    picker = proj["dev"].post(f"{API}/drive/picker", {}, format="json").json()
    assert picker["access_token"] == "access-1"
    assert picker["api_key"] == "browser-key"
    assert proj["qa"].post(f"{API}/drive/picker", {}, format="json").status_code == 409
    assert proj["dev"].delete(f"{API}/drive").status_code == 204
    assert not GoogleDriveConnection.objects.filter(user=proj["dev_user"]).exists()


def test_state_is_single_use_and_bound_to_the_user(proj, drive, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    start = proj["dev"].post(f"{API}/drive/connect", {}, format="json").json()["authorization_url"]
    state = start.split("state=")[1].split("&")[0]
    monkeypatch.setattr(google, "exchange_code", lambda code: google.Tokens("access-1", "r", 3600, "x"))
    assert proj["qa"].post(f"{API}/drive/callback", {"code": "c", "state": state}, format="json").status_code == 422
    assert proj["dev"].post(f"{API}/drive/callback", {"code": "c", "state": state}, format="json").status_code == 422


def test_link_import_and_unlink(proj, drive, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    assert _connect(proj["dev"], monkeypatch, "dev@auxo.co").status_code == 200
    missing = proj["dev"].post(f"{API}/projects/{proj['pid']}/links", {"file_id": "nope"}, format="json")
    assert missing.status_code == 404
    link = proj["dev"].post(f"{API}/projects/{proj['pid']}/links", {"file_id": "doc1"}, format="json")
    assert link.status_code == 201
    body = link.json()
    assert body["is_google_doc"] is True
    # QA (sin Drive conectado) ve el vínculo, pero importar necesita su propia conexión.
    assert proj["qa"].get(f"{API}/links/{body['id']}").status_code == 200
    assert proj["qa"].post(f"{API}/links/{body['id']}/export").status_code == 409
    assert proj["outsider"].get(f"{API}/links/{body['id']}").status_code == 404
    exported = proj["dev"].post(f"{API}/links/{body['id']}/export").json()
    assert exported == {"name": "Especificación", "html": drive.exported}
    assert proj["dev"].delete(f"{API}/links/{body['id']}").status_code == 204
    assert not DriveLink.objects.exists()


def test_publish_creates_shares_and_then_updates(proj, drive, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    page = _create(proj["dev"], proj["pid"], "Arquitectura", content=_doc("Hola"))
    not_connected = proj["dev"].post(f"{API}/pages/{page['id']}/publish", {"html": "<p>Hola</p>"}, format="json")
    assert not_connected.status_code == 409
    assert _connect(proj["dev"], monkeypatch, "dev@auxo.co").status_code == 200
    published = proj["dev"].post(f"{API}/pages/{page['id']}/publish", {"html": "<p>Hola</p>"}, format="json")
    assert published.status_code == 200
    detail = published.json()
    assert detail["drive_url"] == "https://docs.google.com/document/d/newdoc/edit"
    assert detail["version"] == 1  # Publicar no cambia la versión: el editor abierto sigue guardando.
    emails = {email for _, email in drive.shared}
    assert {"qa@auxo.co", "ceo@auxo.co"} <= emails
    assert "dev@auxo.co" not in emails
    assert DriveLink.objects.filter(file_id="newdoc").exists()
    drive.shared.clear()
    again = proj["dev"].post(f"{API}/pages/{page['id']}/publish", {"html": "<p>Otra</p>"}, format="json")
    assert again.status_code == 200
    assert drive.shared == []  # Actualizar no vuelve a compartir.
    assert AuditEvent.objects.filter(action="docs.page.published").count() == 2

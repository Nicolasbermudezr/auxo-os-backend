"""Chat tipo Slack: canal del proyecto, canales públicos y privados, directos privados, hilos, reacciones,
fijados, búsqueda, menciones, adjuntos, no leídos y cambios por cursor."""

from __future__ import annotations

from datetime import timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile

from auxo.access.models import RoleAssignment
from auxo.access.roles import Role, ScopeType
from auxo.audit.models import AuditEvent
from auxo.chat.models import ChatMessage
from auxo.delivery.models import Project

pytestmark = pytest.mark.django_db

_PDF = b"%PDF-1.4\n" + b"0" * 64
API = "/api/v1/chat"


@pytest.fixture
def room(make_user, companies, client_for) -> dict[str, Any]:  # type: ignore[no-untyped-def]
    ceo_user = make_user(Role.CEO)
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
    dev_user = make_user((Role.DEVELOPER, ScopeType.PROJECT, pid))
    qa_user = make_user((Role.QA, ScopeType.PROJECT, pid))
    # Desarrollador de OTRO proyecto (un rol GLOBAL vería todos los proyectos y su chat).
    outsider_user = make_user((Role.DEVELOPER, ScopeType.PROJECT, uuid4()), email="otro@auxo.co")
    dev = client_for(dev_user)
    task = ceo.post(f"/api/v1/projects/{pid}/tasks", {"title": "Login"}, format="json").json()
    conv = dev.get(f"{API}/projects/{pid}").json()["id"]
    return {
        "pid": str(pid),
        "conv": conv,
        "ceo": ceo,
        "ceo_user": ceo_user,
        "dev": dev,
        "dev_user": dev_user,
        "qa": client_for(qa_user),
        "qa_user": qa_user,
        "outsider": client_for(outsider_user),
        "outsider_user": outsider_user,
        "task": task,
    }


def _post(api, conv: str, body: str, **extra: Any):  # type: ignore[no-untyped-def]
    return api.post(f"{API}/conversations/{conv}/messages", {"body": body, **extra}, format="json")


def _changes(api, after: int) -> dict[str, Any]:  # type: ignore[no-untyped-def]
    response = api.get(f"{API}/changes?after={after}&wait=0")
    assert response.status_code == 200
    return response.json()  # type: ignore[no-any-return]


def _channel(api, name: str, **extra: Any) -> dict[str, Any]:  # type: ignore[no-untyped-def]
    response = api.post(f"{API}/channels", {"name": name, **extra}, format="json")
    assert response.status_code == 201, response.json()
    return response.json()  # type: ignore[no-any-return]


# --- Canal del proyecto ------------------------------------------------------------------------------


def test_project_team_and_c_level_chat_outsiders_dont(room) -> None:  # type: ignore[no-untyped-def]
    assert _post(room["dev"], room["conv"], "Hola equipo").status_code == 201
    assert _post(room["ceo"], room["conv"], "Hola desde Dirección").status_code == 201
    history = room["qa"].get(f"{API}/conversations/{room['conv']}/messages").json()
    assert [m["body"] for m in history["messages"]] == ["Hola equipo", "Hola desde Dirección"]
    detail = room["qa"].get(f"{API}/conversations/{room['conv']}").json()
    ids = {p["id"] for p in detail["participants"]}
    assert {str(room["dev_user"].id), str(room["ceo_user"].id), str(room["qa_user"].id)} <= ids
    assert detail["title"] == "PORTAL · Portal"
    assert room["outsider"].get(f"{API}/conversations/{room['conv']}").status_code == 404
    assert room["outsider"].get(f"{API}/conversations/{room['conv']}/messages").status_code == 404
    assert _post(room["outsider"], room["conv"], "hola").status_code == 404
    assert room["outsider"].get(f"{API}/projects/{room['pid']}").status_code == 404
    sidebar = room["dev"].get(f"{API}/sidebar").json()
    assert [p["id"] for p in sidebar["projects"]] == [room["conv"]]


def test_leaving_the_project_hides_the_chat(room) -> None:  # type: ignore[no-untyped-def]
    _post(room["dev"], room["conv"], "Hola")
    RoleAssignment.objects.filter(user=room["dev_user"]).update(revoked_at=room["dev_user"].created_at)
    assert room["dev"].get(f"{API}/conversations/{room['conv']}/messages").status_code in {403, 404}


def test_closed_project_chat_is_read_only(room) -> None:  # type: ignore[no-untyped-def]
    Project.objects.filter(id=room["pid"]).update(status=Project.Status.CLOSED)
    assert _post(room["dev"], room["conv"], "hola").status_code == 422


def test_task_references_are_resolved(room) -> None:  # type: ignore[no-untyped-def]
    number = room["task"]["number"]
    message = _post(room["dev"], room["conv"], f"Ya quedó T-{number} y T-9999").json()
    assert message["task_refs"] == [
        {"number": number, "id": room["task"]["id"], "title": "Login", "project_id": room["pid"]}
    ]


def test_people_without_chat_role_are_refused(room, make_user, client_for) -> None:  # type: ignore[no-untyped-def]
    nobody = client_for(make_user(email="sinrol@auxo.co"))
    assert nobody.get(f"{API}/sidebar").status_code == 403


# --- Mensajes: cambios, edición, menciones, adjuntos --------------------------------------------------


def test_changes_after_cursor_include_edits_and_deletes(room) -> None:  # type: ignore[no-untyped-def]
    first = _post(room["dev"], room["conv"], "uno").json()
    second = _post(room["qa"], room["conv"], "dos").json()
    changed = _changes(room["dev"], first["seq"])
    assert [m["id"] for m in changed["messages"]] == [second["id"]]
    assert changed["messages"][0]["conversation_id"] == room["conv"]
    assert _changes(room["outsider"], 0)["messages"] == []

    cursor = changed["cursor"]
    room["dev"].patch(f"{API}/messages/{first['id']}", {"body": "uno (editado)"}, format="json")
    changed = _changes(room["qa"], cursor)
    assert changed["messages"][0]["body"] == "uno (editado)"
    assert changed["messages"][0]["edited_at"] is not None

    cursor = changed["cursor"]
    assert room["dev"].delete(f"{API}/messages/{first['id']}").status_code == 204
    changed = _changes(room["qa"], cursor)
    assert changed["messages"][0]["deleted"] is True
    assert changed["messages"][0]["body"] == ""
    event = AuditEvent.objects.get(action="chat.message.deleted")
    assert "body" not in event.changes  # La auditoría no guarda contenido.


def test_only_author_edits_within_15_minutes(room) -> None:  # type: ignore[no-untyped-def]
    message = _post(room["dev"], room["conv"], "hola").json()
    url = f"{API}/messages/{message['id']}"
    assert room["qa"].patch(url, {"body": "hackeado"}, format="json").status_code == 403
    assert room["ceo"].delete(url).status_code == 403
    ChatMessage.objects.filter(id=message["id"]).update(
        created_at=ChatMessage.objects.get(id=message["id"]).created_at - timedelta(minutes=16)
    )
    assert room["dev"].patch(url, {"body": "tarde"}, format="json").status_code == 422


def test_mentions_count_until_read(room) -> None:  # type: ignore[no-untyped-def]
    qa_id = str(room["qa_user"].id)
    response = _post(room["dev"], room["conv"], "@QA revisa esto", mention_ids=[qa_id])
    assert response.json()["mentions"] == [{"id": qa_id, "name": room["qa_user"].full_name}]
    assert room["qa"].get(f"{API}/summary").json()["mentions"] == 1
    room["qa"].post(f"{API}/conversations/{room['conv']}/read")
    assert room["qa"].get(f"{API}/summary").json()["mentions"] == 0


def test_cannot_mention_outsiders(room) -> None:  # type: ignore[no-untyped-def]
    outsider = str(room["outsider_user"].id)
    assert _post(room["dev"], room["conv"], "hola", mention_ids=[outsider]).status_code == 422


def test_attachments_are_private_and_typed(room) -> None:  # type: ignore[no-untyped-def]
    pdf = SimpleUploadedFile("acta.pdf", _PDF, content_type="application/pdf")
    url = f"{API}/conversations/{room['conv']}/messages"
    response = room["dev"].post(url, {"body": "Acta", "files": [pdf]}, format="multipart")
    assert response.status_code == 201, response.json()
    attachment = response.json()["attachments"][0]
    assert attachment["content_type"] == "application/pdf"
    download = room["qa"].get(f"{API}/attachments/{attachment['id']}")
    assert download.status_code == 200
    assert download["Content-Disposition"].startswith("attachment")
    assert room["outsider"].get(f"{API}/attachments/{attachment['id']}").status_code == 404

    exe = SimpleUploadedFile("virus.pdf", b"MZ\x90\x00" + b"0" * 64, content_type="application/pdf")
    assert room["dev"].post(url, {"body": "x", "files": [exe]}, format="multipart").status_code == 422


def test_empty_message_is_rejected(room) -> None:  # type: ignore[no-untyped-def]
    assert _post(room["dev"], room["conv"], "   ").status_code == 422


# --- Canales ------------------------------------------------------------------------------------------


def test_anyone_creates_public_channels_others_join_to_write(room) -> None:  # type: ignore[no-untyped-def]
    channel = _channel(room["dev"], "#Diseño Web", topic="Todo lo visual")
    assert channel["name"] == "diseño-web"
    assert channel["is_member"] is True
    assert room["qa"].post(f"{API}/channels", {"name": "diseño-web"}, format="json").status_code == 409

    browse = room["outsider"].get(f"{API}/channels").json()
    assert [(c["name"], c["joined"]) for c in browse] == [("diseño-web", False)]
    # Un canal público se lee sin unirse, pero para escribir hay que unirse.
    assert room["outsider"].get(f"{API}/conversations/{channel['id']}/messages").status_code == 200
    assert _post(room["outsider"], channel["id"], "hola").status_code == 422
    joined = room["outsider"].post(f"{API}/conversations/{channel['id']}/join").json()
    assert joined["is_member"] is True
    assert joined["can_post"] is True
    assert _post(room["outsider"], channel["id"], "hola").status_code == 201


def test_private_channels_are_invisible_to_non_members(room) -> None:  # type: ignore[no-untyped-def]
    channel = _channel(room["dev"], "secreto", is_private=True)
    assert room["qa"].get(f"{API}/channels").json() == []
    assert room["qa"].get(f"{API}/conversations/{channel['id']}").status_code == 404
    assert room["ceo"].get(f"{API}/conversations/{channel['id']}").status_code == 404
    assert room["qa"].post(f"{API}/conversations/{channel['id']}/join").status_code == 404

    cursor = _changes(room["qa"], 0)["cursor"]
    added = room["dev"].post(
        f"{API}/conversations/{channel['id']}/members", {"user_ids": [str(room["qa_user"].id)]}, format="json"
    )
    assert added.status_code == 200
    assert _changes(room["qa"], cursor)["refresh"] is True
    assert [c["id"] for c in room["qa"].get(f"{API}/sidebar").json()["channels"]] == [channel["id"]]
    assert _post(room["qa"], channel["id"], "gracias").status_code == 201


def test_only_creator_or_c_level_archives(room) -> None:  # type: ignore[no-untyped-def]
    channel = _channel(room["dev"], "general")
    room["qa"].post(f"{API}/conversations/{channel['id']}/join")
    assert room["qa"].post(f"{API}/conversations/{channel['id']}/archive").status_code == 403
    assert room["ceo"].post(f"{API}/conversations/{channel['id']}/archive").status_code == 200
    assert _post(room["dev"], channel["id"], "hola").status_code == 422


# --- Mensajes directos ----------------------------------------------------------------------------------


def test_direct_messages_are_private_even_for_c_level(room) -> None:  # type: ignore[no-untyped-def]
    dm = room["dev"].post(f"{API}/directs", {"user_ids": [str(room["qa_user"].id)]}, format="json").json()
    again = room["qa"].post(f"{API}/directs", {"user_ids": [str(room["dev_user"].id)]}, format="json").json()
    assert again["id"] == dm["id"]  # Las mismas personas, la misma conversación.
    assert dm["title"] == room["qa_user"].full_name

    pdf = SimpleUploadedFile("nota.pdf", _PDF, content_type="application/pdf")
    sent = (
        room["dev"]
        .post(
            f"{API}/conversations/{dm['id']}/messages",
            {"body": "dato confidencial", "files": [pdf]},
            format="multipart",
        )
        .json()
    )
    for intruder in (room["ceo"], room["outsider"]):
        assert intruder.get(f"{API}/conversations/{dm['id']}").status_code == 404
        assert intruder.get(f"{API}/conversations/{dm['id']}/messages").status_code == 404
        assert intruder.get(f"{API}/messages/{sent['id']}/thread").status_code == 404
        assert intruder.get(f"{API}/attachments/{sent['attachments'][0]['id']}").status_code == 404
        assert intruder.get(f"{API}/search?q=confidencial").json()["results"] == []
        assert [m["id"] for m in _changes(intruder, 0)["messages"] if m["id"] == sent["id"]] == []

    sidebar = room["qa"].get(f"{API}/sidebar").json()
    assert [(d["id"], d["unread"]) for d in sidebar["directs"]] == [(dm["id"], 1)]
    assert room["qa"].get(f"{API}/summary").json()["direct_unread"] == 1
    room["qa"].post(f"{API}/conversations/{dm['id']}/read")
    assert room["qa"].get(f"{API}/sidebar").json()["directs"][0]["unread"] == 0
    assert room["qa"].get(f"{API}/search?q=confidencial").json()["results"][0]["id"] == sent["id"]


def test_direct_group_limit(room, make_user) -> None:  # type: ignore[no-untyped-def]
    people = [str(make_user((Role.DEVELOPER, ScopeType.PROJECT, UUID(room["pid"]))).id) for _ in range(8)]
    assert room["dev"].post(f"{API}/directs", {"user_ids": people}, format="json").status_code == 400
    assert room["dev"].post(f"{API}/directs", {"user_ids": people[:7]}, format="json").status_code == 200


# --- Hilos, reacciones, fijados y búsqueda --------------------------------------------------------------


def test_threads(room) -> None:  # type: ignore[no-untyped-def]
    root = _post(room["dev"], room["conv"], "¿Desplegamos hoy?").json()
    reply = _post(room["qa"], room["conv"], "Sí, después de QA", parent_id=root["id"]).json()
    nested = _post(room["dev"], room["conv"], "Listo", parent_id=reply["id"]).json()
    assert nested["parent_id"] == root["id"]  # Responder a una respuesta queda en el mismo hilo.

    history = room["dev"].get(f"{API}/conversations/{room['conv']}/messages").json()
    assert [m["id"] for m in history["messages"]] == [root["id"]]  # Las respuestas no salen en el canal.
    assert history["messages"][0]["reply_count"] == 2

    thread = room["ceo"].get(f"{API}/messages/{root['id']}/thread").json()
    assert [m["id"] for m in thread["replies"]] == [reply["id"], nested["id"]]
    room["dev"].delete(f"{API}/messages/{nested['id']}")
    assert room["dev"].get(f"{API}/messages/{root['id']}/thread").json()["root"]["reply_count"] == 1


def test_reactions_toggle(room) -> None:  # type: ignore[no-untyped-def]
    message = _post(room["dev"], room["conv"], "¡Salió a producción!").json()
    url = f"{API}/messages/{message['id']}/reactions"
    reacted = room["qa"].post(url, {"emoji": "🎉"}, format="json").json()
    assert reacted["reactions"] == [
        {"emoji": "🎉", "user_ids": [str(room["qa_user"].id)], "names": [room["qa_user"].full_name]}
    ]
    assert room["qa"].post(url, {"emoji": "🎉"}, format="json").json()["reactions"] == []
    assert room["qa"].post(url, {"emoji": "💩"}, format="json").status_code == 400
    assert room["outsider"].post(url, {"emoji": "👍"}, format="json").status_code == 404


def test_pins(room) -> None:  # type: ignore[no-untyped-def]
    message = _post(room["dev"], room["conv"], "Credenciales en el gestor, no aquí").json()
    pinned = room["qa"].post(f"{API}/messages/{message['id']}/pin").json()
    assert pinned["pinned"] is True
    assert pinned["pinned_by"] == room["qa_user"].full_name
    assert [m["id"] for m in room["dev"].get(f"{API}/conversations/{room['conv']}/pins").json()] == [message["id"]]
    assert room["dev"].get(f"{API}/conversations/{room['conv']}").json()["pinned_count"] == 1
    room["dev"].delete(f"{API}/messages/{message['id']}/pin")
    assert room["dev"].get(f"{API}/conversations/{room['conv']}/pins").json() == []


def test_search_only_where_you_can_read(room) -> None:  # type: ignore[no-untyped-def]
    _post(room["dev"], room["conv"], "El cliente aprobó el presupuesto")
    found = room["qa"].get(f"{API}/search?q=presupuesto").json()
    assert len(found["results"]) == 1
    assert found["conversations"][room["conv"]]["title"] == "PORTAL · Portal"
    assert room["outsider"].get(f"{API}/search?q=presupuesto").json()["results"] == []
    assert room["qa"].get(f"{API}/search?q=p").status_code == 422

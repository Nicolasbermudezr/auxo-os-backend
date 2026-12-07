from __future__ import annotations

import pytest
from django.db import DatabaseError, transaction

from auxo.audit import services as audit
from auxo.audit.models import AuditEvent
from auxo.core.ids import uuid7


def test_uuid7_version_variant_and_order() -> None:
    ids = [uuid7() for _ in range(50)]
    assert all(i.version == 7 for i in ids)
    assert all(i.variant == "specified in RFC 4122" for i in ids)
    timestamps = [i.int >> 80 for i in ids]
    assert timestamps == sorted(timestamps)
    assert len(set(ids)) == 50


def test_healthz_reveals_nothing(client) -> None:  # type: ignore[no-untyped-def]
    response = client.get("/healthz")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


@pytest.mark.django_db(transaction=True)
def test_audit_is_append_only_in_database() -> None:
    event = audit.record("test.action", actor_id=None, changes={"x": 1})
    with pytest.raises(DatabaseError), transaction.atomic():
        AuditEvent.objects.filter(id=event.id).update(action="tampered")
    with pytest.raises(DatabaseError), transaction.atomic():
        AuditEvent.objects.filter(id=event.id).delete()
    assert AuditEvent.objects.get(id=event.id).action == "test.action"


@pytest.mark.django_db
def test_audit_redacts_secrets() -> None:
    event = audit.record(
        "test.action",
        actor_id=None,
        changes={"client_secret": "x", "nested": {"access_token": "y"}, "code": "z", "country_code": "CO"},
    )
    assert event.changes == {
        "client_secret": "[omitido]",
        "nested": {"access_token": "[omitido]"},
        "code": "[omitido]",
        "country_code": "CO",
    }


def test_errors_use_problem_json(anon_client) -> None:  # type: ignore[no-untyped-def]
    response = anon_client.get("/api/v1/me")
    assert response.status_code in (401, 403)
    assert response["Content-Type"] == "application/problem+json"
    body = response.json()
    assert body["type"].startswith("https://errors.auxo.co/")
    assert "request_id" in body

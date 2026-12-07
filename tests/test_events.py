"""Outbox transaccional e idempotencia de consumidores."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta
from uuid import UUID

import pytest
from django.db import transaction

from auxo.events import services as events
from auxo.events.models import OutboxEvent, ProcessedEvent

pytestmark = pytest.mark.django_db(transaction=True)


class RecordingPublisher:
    def __init__(self, fail: bool = False) -> None:
        self.sent: list[UUID] = []
        self.fail = fail

    def send(self, event_id: UUID) -> None:
        if self.fail:
            raise ConnectionError("SQS no disponible")
        self.sent.append(event_id)


@pytest.fixture
def publisher() -> Iterator[RecordingPublisher]:
    recorder = RecordingPublisher()
    events.configure_publisher(recorder)
    yield recorder
    events.configure_publisher(events.LoggingPublisher())


@pytest.fixture
def handler_calls() -> Iterator[list[str]]:
    calls: list[str] = []
    events._handlers.pop("test.happened", None)

    @events.subscribe("test.happened", "test.counter")
    def _counter(event: OutboxEvent) -> None:
        calls.append(event.aggregate_id)

    yield calls
    events._handlers.pop("test.happened", None)


def test_publish_requires_transaction(publisher) -> None:  # type: ignore[no-untyped-def]
    with pytest.raises(RuntimeError):
        events.publish("test.happened", "thing", "1", {})


def test_event_dispatched_only_after_commit(publisher) -> None:  # type: ignore[no-untyped-def]
    with transaction.atomic():
        event = events.publish("test.happened", "thing", "1", {})
        assert publisher.sent == []
    assert publisher.sent == [event.id]
    assert OutboxEvent.objects.get(id=event.id).dispatched_at is not None


class BusinessFailure(Exception):
    pass


def _publish_then_fail() -> None:
    with transaction.atomic():
        events.publish("test.happened", "thing", "1", {})
        raise BusinessFailure


def test_rolled_back_transaction_emits_nothing(publisher) -> None:  # type: ignore[no-untyped-def]
    with pytest.raises(BusinessFailure):
        _publish_then_fail()
    assert publisher.sent == []
    assert OutboxEvent.objects.count() == 0


def test_failed_dispatch_is_recovered_by_sweep(publisher) -> None:  # type: ignore[no-untyped-def]
    publisher.fail = True
    with transaction.atomic():
        event = events.publish("test.happened", "thing", "1", {})
    assert OutboxEvent.objects.get(id=event.id).dispatched_at is None
    publisher.fail = False
    assert events.sweep_pending(older_than=timedelta(0)) == 1
    assert publisher.sent == [event.id]


def test_handlers_run_once_even_if_message_redelivered(publisher, handler_calls) -> None:  # type: ignore[no-untyped-def]
    with transaction.atomic():
        event = events.publish("test.happened", "thing", "42", {})
    assert events.process_event(event.id) == 1
    assert events.process_event(event.id) == 0
    assert handler_calls == ["42"]
    assert ProcessedEvent.objects.filter(event=event).count() == 1


def test_failing_handler_is_retried_later(publisher) -> None:  # type: ignore[no-untyped-def]
    attempts = {"n": 0}
    events._handlers.pop("test.flaky", None)

    @events.subscribe("test.flaky", "test.flaky_handler")
    def _flaky(event: OutboxEvent) -> None:
        attempts["n"] += 1
        if attempts["n"] == 1:
            raise RuntimeError("fallo transitorio")

    try:
        with transaction.atomic():
            event = events.publish("test.flaky", "thing", "1", {})
        with pytest.raises(RuntimeError):
            events.process_event(event.id)
        assert not ProcessedEvent.objects.filter(event=event).exists()  # La marca se revirtió
        assert events.process_event(event.id) == 1
        assert attempts["n"] == 2
    finally:
        events._handlers.pop("test.flaky", None)

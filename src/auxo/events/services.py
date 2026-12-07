"""Outbox transaccional, despacho y consumo idempotente.

Flujo: `publish()` dentro de la transacción de negocio → al hacer commit se envía el id a la cola
(SQS en AWS) → el worker llama a `process_event()` → cada manejador se ejecuta una sola vez.
Un barrido periódico (`sweep_pending`) reenvía eventos cuyo envío falló.
"""

from __future__ import annotations

import logging
from collections import defaultdict
from collections.abc import Callable
from datetime import timedelta
from typing import Any, Protocol
from uuid import UUID

from django.db import IntegrityError, transaction
from django.db.models import F
from django.utils import timezone

from auxo.events.models import OutboxEvent, ProcessedEvent

logger = logging.getLogger(__name__)

Handler = Callable[[OutboxEvent], None]
_handlers: dict[str, list[tuple[str, Handler]]] = defaultdict(list)


class QueuePublisher(Protocol):
    def send(self, event_id: UUID) -> None: ...


class LoggingPublisher:
    """Publicador local: no envía nada; el worker local procesa por barrido. En AWS se usa SQS."""

    def send(self, event_id: UUID) -> None:
        logger.info("Evento listo para despacho", extra={"event": str(event_id)})


_publisher: QueuePublisher = LoggingPublisher()


def configure_publisher(publisher: QueuePublisher) -> None:
    global _publisher
    _publisher = publisher


def subscribe(event_type: str, name: str) -> Callable[[Handler], Handler]:
    """Registra un manejador. `name` es estable: forma parte de la clave de idempotencia."""

    def decorator(func: Handler) -> Handler:
        _handlers[event_type].append((name, func))
        return func

    return decorator


def publish(event_type: str, aggregate_type: str, aggregate_id: UUID | str, payload: dict[str, Any]) -> OutboxEvent:
    conn = transaction.get_connection()
    if not conn.in_atomic_block:
        raise RuntimeError("publish() debe ejecutarse dentro de transaction.atomic()")
    event = OutboxEvent.objects.create(
        event_type=event_type, aggregate_type=aggregate_type, aggregate_id=str(aggregate_id), payload=payload
    )
    transaction.on_commit(lambda: _dispatch(event.id))
    return event


def _dispatch(event_id: UUID) -> None:
    OutboxEvent.objects.filter(id=event_id).update(dispatch_attempts=F("dispatch_attempts") + 1)
    try:
        _publisher.send(event_id)
    except Exception:  # El barrido reintentará; nunca se pierde el evento.
        logger.exception("Fallo al despachar evento", extra={"event": str(event_id)})
        return
    OutboxEvent.objects.filter(id=event_id, dispatched_at__isnull=True).update(dispatched_at=timezone.now())


def sweep_pending(older_than: timedelta = timedelta(minutes=1), limit: int = 200) -> int:
    cutoff = timezone.now() - older_than
    ids = list(
        OutboxEvent.objects.filter(dispatched_at__isnull=True, occurred_at__lt=cutoff)
        .order_by("occurred_at")
        .values_list("id", flat=True)[:limit]
    )
    for event_id in ids:
        _dispatch(event_id)
    return len(ids)


def process_event(event_id: UUID) -> int:
    """Ejecuta los manejadores pendientes del evento. Devuelve cuántos se ejecutaron ahora."""
    event = OutboxEvent.objects.filter(id=event_id).first()
    if event is None:
        logger.warning("Evento inexistente", extra={"event": str(event_id)})
        return 0
    executed = 0
    for name, handler in _handlers.get(event.event_type, []):
        with transaction.atomic():
            try:
                with transaction.atomic():
                    ProcessedEvent.objects.create(event=event, handler=name)
            except IntegrityError:
                continue  # Ya procesado por este manejador (reintento, duplicado o worker concurrente).
            # Si el manejador falla, la excepción revierte la marca y se propaga: la cola reintentará.
            handler(event)
        executed += 1
    return executed

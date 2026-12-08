"""Cliente HTTP mínimo de Brex y verificación de la firma de sus webhooks.

Referencias (documentación oficial de Brex, revisada 2026-12-08):
- API: https://api.brex.com con `Authorization: Bearer <token>`. El token lo crea un administrador en
  dashboard.brex.com → Developer → Settings → Create token (se muestra una sola vez; vence tras 90 días sin uso).
- Gastos: GET /v1/expenses (scope `expenses.card.readonly`), `expand[]=merchant`, `purchased_at_start`, `limit`
  (máx. 100) y paginación con `cursor` / `next_cursor`. Montos `{amount: entero en la unidad mínima, currency}`.
- Webhooks: POST /v1/webhooks registra la URL (uno por cliente) con `event_types`; GET /v1/webhooks/secrets da
  los secretos (dos durante una rotación). Cada envío trae `Webhook-Id`, `Webhook-Timestamp` (segundos) y
  `Webhook-Signature` (lista separada por espacios de `v1,<base64>`). Firma: HMAC-SHA256 con el secreto
  decodificado de base64 sobre `{id}.{timestamp}.{cuerpo crudo}`.

Nada de este módulo registra el token, los secretos ni los montos.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import logging
import time
from collections.abc import Iterator
from datetime import datetime
from typing import Any
from uuid import uuid4

import requests
from django.conf import settings
from rest_framework import status

from auxo.core.errors import ProblemError

log = logging.getLogger(__name__)

EXPENSE_EVENT = "EXPENSE_PAYMENT_UPDATED"
_MAX_PAGES = 200
_SECRETS_TTL = 600.0
_secrets_cache: tuple[float, list[str]] = (0.0, [])


class NotConfigured(ProblemError):
    def __init__(self) -> None:
        super().__init__(
            "brex-not-configured",
            "Brex no está configurado",
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "Falta el token de Brex en el backend (.env.brex o el gestor de secretos).",
        )


class BrexError(ProblemError):
    """Fallo al hablar con Brex. El detalle nunca incluye el token."""

    def __init__(self, detail: str) -> None:
        super().__init__("brex-error", "Brex rechazó la operación", status.HTTP_502_BAD_GATEWAY, detail)


def cfg() -> dict[str, Any]:
    conf: dict[str, Any] = settings.AUXO_BREX
    if not conf["API_TOKEN"]:
        raise NotConfigured()
    return conf


def is_configured() -> bool:
    return bool(settings.AUXO_BREX["API_TOKEN"])


def _request(method: str, path: str, **kwargs: Any) -> Any:
    conf = cfg()
    headers = {"Authorization": f"Bearer {conf['API_TOKEN']}", "Accept": "application/json"}
    headers.update(kwargs.pop("headers", {}))
    try:
        response = requests.request(
            method, f"{conf['API_BASE']}{path}", headers=headers, timeout=conf["HTTP_TIMEOUT"], **kwargs
        )
    except requests.RequestException as exc:
        log.warning("brex: sin respuesta en %s (%s)", path, type(exc).__name__)
        raise BrexError("No se pudo conectar con Brex. Intenta de nuevo en unos minutos.") from exc
    if response.status_code in (401, 403):
        log.warning("brex: %s en %s", response.status_code, path)
        raise BrexError("Brex rechazó el token: revisa que siga vigente y tenga el permiso de lectura de gastos.")
    if response.status_code >= 400:
        log.warning("brex: %s en %s", response.status_code, path)
        raise BrexError(f"Brex respondió {response.status_code}.")
    return response.json()


def list_expenses(since: datetime) -> Iterator[dict[str, Any]]:
    """Todos los gastos con compra desde `since` (con el comercio expandido)."""
    cursor: str | None = None
    for _ in range(_MAX_PAGES):
        params: list[tuple[str, str]] = [
            ("expand[]", "merchant"),
            ("purchased_at_start", since.isoformat()),
            ("limit", "100"),
        ]
        if cursor:
            params.append(("cursor", cursor))
        data = _request("GET", "/v1/expenses", params=params)
        yield from data.get("items") or []
        cursor = data.get("next_cursor")
        if not cursor:
            return
    log.warning("brex: se alcanzó el máximo de páginas de gastos")


def register_webhook(url: str) -> dict[str, Any]:
    body = {"url": url, "event_types": [EXPENSE_EVENT]}
    result: dict[str, Any] = _request("POST", "/v1/webhooks", json=body, headers={"Idempotency-Key": str(uuid4())})
    return result


def list_webhooks() -> list[dict[str, Any]]:
    data = _request("GET", "/v1/webhooks")
    return list(data.get("items") or []) if isinstance(data, dict) else list(data)


def webhook_secrets(*, refresh: bool = False) -> list[str]:
    """Secretos vigentes: los de BREX_WEBHOOK_SECRET o, si no hay, los que da Brex (en caché 10 min)."""
    global _secrets_cache
    configured = settings.AUXO_BREX["WEBHOOK_SECRETS"]
    if configured:
        return list(configured)
    fetched_at, cached = _secrets_cache
    if cached and not refresh and time.monotonic() - fetched_at < _SECRETS_TTL:
        return cached
    data = _request("GET", "/v1/webhooks/secrets")
    items = data if isinstance(data, list) else data.get("items") or []
    secrets = [s["secret"] for s in items if s.get("secret") and s.get("status") != "REVOKED"]
    _secrets_cache = (time.monotonic(), secrets)
    return secrets


def _key(secret: str) -> bytes | None:
    raw = secret.strip()
    if raw.startswith("whsec_"):
        raw = raw[len("whsec_") :]
    try:
        return base64.b64decode(raw, validate=True)
    except (binascii.Error, ValueError):
        return None


def signature_valid(*, webhook_id: str, timestamp: str, signature: str, body: str, secrets: list[str]) -> bool:
    """Compara en tiempo constante contra cada secreto y cada firma `v1,` del encabezado."""
    signed = f"{webhook_id}.{timestamp}.{body}".encode()
    candidates: list[bytes] = []
    for part in signature.split():
        version, _, value = part.partition(",")
        if version != "v1" or not value:
            continue
        try:
            candidates.append(base64.b64decode(value, validate=True))
        except (binascii.Error, ValueError):
            continue
    for secret in secrets:
        key = _key(secret)
        if key is None:
            continue
        expected = hmac.new(key, signed, hashlib.sha256).digest()
        if any(hmac.compare_digest(expected, c) for c in candidates):
            return True
    return False


def timestamp_fresh(timestamp: str, now: float | None = None) -> bool:
    try:
        sent = int(timestamp)
    except ValueError:
        return False
    tolerance: int = settings.AUXO_BREX["WEBHOOK_TOLERANCE_SECONDS"]
    return abs((now if now is not None else time.time()) - sent) <= tolerance

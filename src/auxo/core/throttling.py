"""Límites de uso. La API solo recibe tráfico del BFF (misma IP para todos), así que se limita por usuario
autenticado; solo los endpoints sin sesión se limitan por IP (la que reenvía `web`, o la de la conexión).

Los contadores usan la API de caché de Django (`CACHES`): con `LocMemCache` cada proceso cuenta por separado;
en producción hace falta una caché compartida (Redis o tabla) para que los límites sean globales."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager, suppress
from typing import Any

from django.core.cache import cache
from rest_framework.request import Request
from rest_framework.throttling import SimpleRateThrottle

from auxo.core.http import client_ip


class UserThrottle(SimpleRateThrottle):
    """Por usuario autenticado. Sin sesión no limita (esos endpoints usan `IpThrottle`)."""

    scope = "user"

    def get_cache_key(self, request: Request, view: Any) -> str | None:
        user = request.user
        if user is None or not getattr(user, "is_authenticated", False):
            return None
        return self.cache_format % {"scope": self.scope, "ident": str(user.pk)}


class ChatChangesThrottle(UserThrottle):
    scope = "chat_changes"


class ChatSearchThrottle(UserThrottle):
    scope = "chat_search"


class IpThrottle(SimpleRateThrottle):
    """Por IP del usuario final (reenviada por `web` con identidad de servicio válida) o, si no, la de la conexión."""

    def get_cache_key(self, request: Request, view: Any) -> str | None:
        return self.cache_format % {"scope": self.scope, "ident": client_ip(request) or self.get_ident(request)}


class OidcStartThrottle(IpThrottle):
    scope = "oidc_start"


class BrexWebhookThrottle(IpThrottle):
    scope = "brex_webhook"


def allow_hit(scope: str, ident: str, *, limit: int, window: int) -> bool:
    """Contador de ventana fija para vistas que no son de DRF (p. ej. el admin). True si aún cabe."""
    key = f"hit:{scope}:{ident}"
    cache.add(key, 0, window)
    try:
        return int(cache.incr(key)) <= limit
    except ValueError:  # La clave expiró entre `add` e `incr`.
        cache.add(key, 1, window)
        return True


def first_in_window(key: str, window: int) -> bool:
    """True solo para la primera llamada dentro de `window` segundos (enfriamiento global)."""
    return bool(cache.add(f"cooldown:{key}", 1, window))


@contextmanager
def concurrency_slot(scope: str, ident: str, *, limit: int, ttl: int) -> Iterator[bool]:
    """Reserva uno de `limit` cupos simultáneos por `ident`; se libera al salir. Entrega False si no hay cupo.
    `ttl` evita cupos huérfanos si un proceso muere sin liberar."""
    key = f"slots:{scope}:{ident}"
    cache.add(key, 0, ttl)
    try:
        taken = int(cache.incr(key)) <= limit
    except ValueError:
        cache.add(key, 1, ttl)
        taken = True
    if not taken:
        _release(key)
        yield False
        return
    try:
        yield True
    finally:
        _release(key)


def _release(key: str) -> None:
    with suppress(ValueError):  # La clave ya expiró.
        cache.decr(key)


__all__: list[Any] = [
    "BrexWebhookThrottle",
    "ChatChangesThrottle",
    "ChatSearchThrottle",
    "IpThrottle",
    "OidcStartThrottle",
    "UserThrottle",
    "allow_hit",
    "concurrency_slot",
    "first_in_window",
]

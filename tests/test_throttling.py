"""Límites de uso: chat en vivo (tasa y long-polls simultáneos), webhook de Brex, inicio de sesión OIDC y purga."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest
from django.core.exceptions import ImproperlyConfigured
from django.core.management import call_command
from django.test import Client as HttpClient
from django.utils import timezone
from rest_framework.throttling import SimpleRateThrottle

from auxo.access.roles import Role
from auxo.chat import services as chat_services
from auxo.core.config_checks import require_brex_webhook_secret
from auxo.core.throttling import concurrency_slot
from auxo.identity.models import LoginAttempt
from auxo.vendors import brex
from tests.test_vendors import OTHER, SECRET, _post_webhook

pytestmark = pytest.mark.django_db

CHAT = "/api/v1/chat"


@pytest.fixture(autouse=True)
def _brex(settings: Any) -> None:
    settings.AUXO_BREX = {**settings.AUXO_BREX, "API_TOKEN": "bxt_test", "WEBHOOK_SECRETS": [SECRET]}


def _rates(monkeypatch: pytest.MonkeyPatch, **rates: str) -> None:
    monkeypatch.setattr(SimpleRateThrottle, "THROTTLE_RATES", {**SimpleRateThrottle.THROTTLE_RATES, **rates})


@pytest.fixture
def dev(make_user, client_for):  # type: ignore[no-untyped-def]
    user = make_user(Role.DEVELOPER)
    return user, client_for(user)


# --- chat en vivo -------------------------------------------------------------------------------


def test_chat_changes_is_rate_limited_per_user(monkeypatch, dev, make_user, client_for) -> None:  # type: ignore[no-untyped-def]
    _rates(monkeypatch, chat_changes="2/min")
    _, api = dev
    assert [api.get(f"{CHAT}/changes?wait=0").status_code for _ in range(3)] == [200, 200, 429]
    other = client_for(make_user(Role.DEVELOPER))  # Otro usuario, misma IP: no se ve afectado.
    assert other.get(f"{CHAT}/changes?wait=0").status_code == 200


def test_chat_search_is_rate_limited(monkeypatch, dev) -> None:  # type: ignore[no-untyped-def]
    _rates(monkeypatch, chat_search="1/min")
    _, api = dev
    assert api.get(f"{CHAT}/search?q=hola").status_code == 200
    assert api.get(f"{CHAT}/search?q=hola").status_code == 429


def test_global_user_throttle_applies_to_other_endpoints(monkeypatch, dev) -> None:  # type: ignore[no-untyped-def]
    _rates(monkeypatch, user="2/min")
    _, api = dev
    assert [api.get(f"{CHAT}/sidebar").status_code for _ in range(3)] == [200, 200, 429]


def test_concurrent_long_polls_are_capped_and_released(monkeypatch, dev, settings) -> None:  # type: ignore[no-untyped-def]
    settings.AUXO_CHAT_MAX_CONCURRENT_POLLS = 2
    user, api = dev
    waits: list[int] = []
    monkeypatch.setattr(chat_services, "_wait_for_notify", lambda seconds, ready: waits.append(seconds))
    with (
        concurrency_slot("chat_changes", str(user.id), limit=2, ttl=60),
        concurrency_slot("chat_changes", str(user.id), limit=2, ttl=60),
    ):
        assert api.get(f"{CHAT}/changes?wait=25").status_code == 200  # Sin cupo: responde ya, sin esperar.
        assert waits == []
    assert api.get(f"{CHAT}/changes?wait=25").status_code == 200  # Cupos liberados: espera de nuevo.
    assert waits == [25]
    assert api.get(f"{CHAT}/changes?wait=25").status_code == 200
    assert waits == [25, 25]  # La petición anterior también liberó su cupo.


# --- webhook de Brex ----------------------------------------------------------------------------


def test_webhook_secret_refresh_has_global_cooldown(monkeypatch, anon_client, settings) -> None:  # type: ignore[no-untyped-def]
    settings.AUXO_BREX = {**settings.AUXO_BREX, "WEBHOOK_SECRETS": []}
    calls: list[bool] = []

    def fake_secrets(*, refresh: bool = False) -> list[str]:
        calls.append(refresh)
        return [SECRET]

    monkeypatch.setattr(brex, "webhook_secrets", fake_secrets)
    for n in range(3):  # Firma inválida cada vez.
        response = _post_webhook(anon_client, "{}", webhook_id=f"bad_{n}", secret=OTHER)
        assert response.status_code == 401
    assert calls.count(True) == 1


def test_brex_webhook_is_rate_limited_by_ip(monkeypatch, anon_client) -> None:  # type: ignore[no-untyped-def]
    _rates(monkeypatch, brex_webhook="2/min")
    codes = [_post_webhook(anon_client, "{}", webhook_id=f"m{n}", secret=OTHER).status_code for n in range(3)]
    assert codes == [401, 401, 429]


def test_brex_webhook_secret_required_in_staging_and_production() -> None:
    for env in ("staging", "production"):
        with pytest.raises(ImproperlyConfigured):
            require_brex_webhook_secret(environment=env, api_token="tok", webhook_secrets=[])
        require_brex_webhook_secret(environment=env, api_token="tok", webhook_secrets=[SECRET])
        require_brex_webhook_secret(environment=env, api_token="", webhook_secrets=[])  # Brex apagado
    require_brex_webhook_secret(environment="local", api_token="tok", webhook_secrets=[])


# --- inicio de sesión OIDC ---------------------------------------------------------------------


def test_api_oidc_start_is_rate_limited_by_ip(monkeypatch, anon_client) -> None:  # type: ignore[no-untyped-def]
    _rates(monkeypatch, oidc_start="2/min")
    codes = [anon_client.post("/api/v1/auth/oidc/start").status_code for _ in range(3)]
    assert codes == [200, 200, 429]
    assert LoginAttempt.objects.count() == 2


def test_admin_oidc_start_is_rate_limited_by_ip() -> None:
    client = HttpClient()
    for _ in range(20):
        assert "error=rate_limited" not in client.post("/admin/oidc/start")["Location"]
    blocked = client.post("/admin/oidc/start")
    assert "error=rate_limited" in blocked["Location"]
    assert LoginAttempt.objects.count() == 20


def test_purge_login_attempts_removes_old_expired_and_consumed() -> None:
    now = timezone.now()

    def make(n: int, **kw: Any) -> LoginAttempt:
        return LoginAttempt.objects.create(
            state_hash=f"h{n}", nonce="n", code_verifier="v", expires_at=kw.pop("expires_at", now), **kw
        )

    old_expired = make(1, expires_at=now - timedelta(days=2))
    old_consumed = make(2, expires_at=now + timedelta(minutes=5), consumed_at=now - timedelta(days=2))
    recent_expired = make(3, expires_at=now - timedelta(hours=1))
    pending = make(4, expires_at=now + timedelta(minutes=5))
    call_command("purge_login_attempts")
    left = set(LoginAttempt.objects.values_list("id", flat=True))
    assert left == {recent_expired.id, pending.id}
    assert old_expired.id not in left
    assert old_consumed.id not in left

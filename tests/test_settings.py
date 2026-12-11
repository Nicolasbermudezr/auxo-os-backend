"""La configuración se niega a arrancar con valores ambiguos de entorno."""

import importlib
from collections.abc import Iterator

import pytest
from django.core.exceptions import ImproperlyConfigured

from auxo.config import settings as config_settings


@pytest.fixture
def reload_settings(monkeypatch: pytest.MonkeyPatch) -> Iterator[pytest.MonkeyPatch]:
    """Recarga el módulo con el entorno que fije la prueba y lo restaura al terminar."""
    monkeypatch.setenv("DJANGO_DEBUG", "false")
    monkeypatch.setenv("DB_SSLMODE", "verify-full")
    yield monkeypatch
    monkeypatch.undo()
    importlib.reload(config_settings)


@pytest.mark.parametrize("value", ["prod", "Production", "stage", "dev", "PRODUCTION", " production"])
def test_rejects_unknown_environment(reload_settings: pytest.MonkeyPatch, value: str) -> None:
    reload_settings.setenv("AUXO_ENV", value)
    with pytest.raises(ImproperlyConfigured, match="AUXO_ENV"):
        importlib.reload(config_settings)


@pytest.mark.parametrize("value", ["staging", "production"])
def test_deployed_environment_rejects_debug(reload_settings: pytest.MonkeyPatch, value: str) -> None:
    reload_settings.setenv("AUXO_ENV", value)
    reload_settings.setenv("DJANGO_DEBUG", "true")
    with pytest.raises(ImproperlyConfigured, match="DEBUG"):
        importlib.reload(config_settings)


@pytest.mark.parametrize("value", ["staging", "production"])
def test_deployed_environment_requires_verify_full(reload_settings: pytest.MonkeyPatch, value: str) -> None:
    reload_settings.setenv("AUXO_ENV", value)
    reload_settings.setenv("DB_SSLMODE", "disable")
    with pytest.raises(ImproperlyConfigured, match="verify-full"):
        importlib.reload(config_settings)


@pytest.mark.parametrize("value", ["ture", "si", "2", "enabled"])
def test_rejects_unrecognized_boolean(reload_settings: pytest.MonkeyPatch, value: str) -> None:
    reload_settings.setenv("AUXO_ENV", "test")
    reload_settings.setenv("DJANGO_DEBUG", value)
    with pytest.raises(ImproperlyConfigured, match="DJANGO_DEBUG"):
        importlib.reload(config_settings)


@pytest.mark.parametrize(("raw", "expected"), [("true", True), ("ON", True), ("1", True), ("no", False), ("", False)])
def test_env_bool_accepts_known_values(monkeypatch: pytest.MonkeyPatch, raw: str, expected: bool) -> None:
    monkeypatch.setenv("AUXO_TEST_FLAG", raw)
    assert config_settings.env_bool("AUXO_TEST_FLAG") is expected


def test_production_gets_secure_cookies(reload_settings: pytest.MonkeyPatch) -> None:
    reload_settings.setenv("AUXO_ENV", "production")
    reload_settings.setenv("AUXO_JWT_PRIVATE_KEY_PEM", config_settings._JWT_PRIVATE_KEY_PEM)
    reload_settings.setenv("AUXO_JWT_PUBLIC_KEY_PEM", config_settings._JWT_PUBLIC_KEY_PEM)
    reload_settings.setenv("AUXO_SERVICE_PUBLIC_KEY_PEM", "placeholder")
    importlib.reload(config_settings)
    assert config_settings.IS_DEPLOYED is True
    assert config_settings.SESSION_COOKIE_SECURE is True
    assert config_settings.CSRF_COOKIE_SECURE is True

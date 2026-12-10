"""Validaciones de configuración que se ejecutan al importar los settings (sin módulos de negocio)."""

from __future__ import annotations

from django.core.exceptions import ImproperlyConfigured


def require_brex_webhook_secret(*, environment: str, api_token: str, webhook_secrets: list[str]) -> None:
    """En staging/producción, con Brex activo, el secreto del webhook es obligatorio: sin él cada firma inválida
    dispararía una consulta saliente a Brex."""
    if environment in {"staging", "production"} and api_token and not webhook_secrets:
        raise ImproperlyConfigured("BREX_WEBHOOK_SECRET es obligatorio en staging y producción cuando Brex está activo")

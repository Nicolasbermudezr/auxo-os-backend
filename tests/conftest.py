from __future__ import annotations

import time
from collections.abc import Callable
from datetime import timedelta
from typing import Any

import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from django.utils import timezone
from rest_framework.test import APIClient

from auxo.access.models import RoleAssignment
from auxo.access.roles import Role, ScopeType
from auxo.identity import tokens
from auxo.identity.models import User
from auxo.organization.models import Company

_SERVICE_KEY = ec.generate_private_key(ec.SECP256R1())
_SERVICE_PUBLIC_PEM = (
    _SERVICE_KEY.public_key()
    .public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
    .decode()
)


def service_assertion(**overrides: Any) -> str:
    now = int(time.time())
    claims = {"iss": "auxo-web", "aud": "auxo-api", "iat": now, "exp": now + 300, **overrides}
    return jwt.encode(claims, _SERVICE_KEY, algorithm="ES256")


@pytest.fixture(autouse=True)
def _service_key(settings: Any) -> None:
    settings.AUXO_SERVICE_ASSERTION = {**settings.AUXO_SERVICE_ASSERTION, "PUBLIC_KEY_PEM": _SERVICE_PUBLIC_PEM}


@pytest.fixture
def anon_client() -> APIClient:
    """Cliente que representa a `web` sin sesión de usuario."""
    client = APIClient()
    client.credentials(HTTP_X_AUXO_SERVICE_ASSERTION=service_assertion())
    return client


@pytest.fixture
def companies(db: None) -> dict[str, Company]:
    llc = Company.objects.create(
        legal_name="AUXO Consulting LLC",
        short_name="AUXO LLC",
        country="US",
        default_currency="USD",
        timezone="America/New_York",
    )
    sas = Company.objects.create(
        legal_name="AUXO SAS", short_name="AUXO SAS", country="CO", default_currency="COP", timezone="America/Bogota"
    )
    return {"llc": llc, "sas": sas}


@pytest.fixture
def make_user(db: None) -> Callable[..., User]:
    counter = {"n": 0}

    def _make(
        *roles: tuple[Role, ScopeType, Any] | Role, status: str = User.Status.ACTIVE, email: str | None = None
    ) -> User:
        counter["n"] += 1
        user = User.objects.create_user(
            email=email or f"user{counter['n']}@auxo.co", full_name=f"Usuario {counter['n']}"
        )
        user.status = status
        user.save()
        for spec in roles:
            role, scope_type, scope_id = (spec, ScopeType.GLOBAL, None) if isinstance(spec, Role) else spec
            RoleAssignment.objects.create(
                user=user, role=role, scope_type=scope_type, scope_id=scope_id, granted_by=None
            )
        return user

    return _make


@pytest.fixture
def client_for() -> Callable[..., APIClient]:
    """Cliente autenticado como `user` (access JWT real emitido por el servicio de tokens)."""

    def _client(user: User, *, auth_age: timedelta = timedelta(0)) -> APIClient:
        pair = tokens.issue_for_login(user, auth_time=timezone.now() - auth_age)
        client = APIClient()
        client.credentials(
            HTTP_X_AUXO_SERVICE_ASSERTION=service_assertion(), HTTP_AUTHORIZATION=f"Bearer {pair.access}"
        )
        return client

    return _client


@pytest.fixture(autouse=True)
def _clear_cache() -> None:
    """Los contadores de límites de uso viven en la caché: cada prueba empieza de cero."""
    from django.core.cache import cache

    cache.clear()

"""Código corto de cliente: reconocible, con algo de azar y único por sociedad."""

from __future__ import annotations

import random

import pytest

from auxo.access.roles import Role
from auxo.delivery import client_codes
from auxo.delivery.models import Client


def _variants(name: str, n: int = 300) -> set[str]:
    rng = random.Random(7)  # noqa: S311  -- semilla fija para que la prueba sea reproducible
    return {client_codes.candidate(name, rng) for _ in range(n)}


def test_examples_from_direccion() -> None:
    assert "AUX" in _variants("AUXO")
    assert "MDCA" in _variants("Mandioca")


@pytest.mark.parametrize("name", ["AUXO", "Mandioca", "Acme Corp S.A.S.", "Banco de Occidente", "Ñandú", "X"])
def test_codes_are_short_uppercase_and_start_with_the_name(name: str) -> None:
    for code in _variants(name, 50):
        assert 3 <= len(code) <= 4
        assert code.isalnum()
        assert code == code.upper()
    first = client_codes._words(name)[0][0]
    assert all(code.startswith(first) for code in _variants(name, 50))


def test_there_is_some_randomness() -> None:
    assert len(_variants("Mandioca")) > 1


def test_company_suffixes_are_ignored() -> None:
    assert _variants("Acme Corp S.A.S.") == _variants("ACME")


def test_multiword_uses_initials() -> None:
    assert all(code.startswith("BO") for code in _variants("Banco de Occidente"))


def test_generate_avoids_taken_codes() -> None:
    taken = {"AUX", "AXO", "AUO"}  # Todas las variantes de AUXO ocupadas: se añade un dígito.
    code = client_codes.generate("AUXO", taken)
    assert code not in taken
    assert code[:3] in taken
    assert code[3:].isdigit()


@pytest.mark.django_db
def test_service_assigns_unique_code_per_company(make_user, client_for, companies) -> None:  # type: ignore[no-untyped-def]
    api = client_for(make_user(Role.CEO))
    sas = companies["sas"].id
    codes = set()
    for name in ["Mandioca", "Mandioca Foods", "Mandioca Labs"]:
        response = api.post("/api/v1/clients", {"company_id": str(sas), "name": name}, format="json")
        assert response.status_code == 201
        codes.add(response.json()["code"])
    assert len(codes) == 3
    assert set(Client.objects.filter(company_id=sas).values_list("code", flat=True)) == codes


@pytest.mark.django_db
def test_code_is_not_writable(make_user, client_for, companies) -> None:  # type: ignore[no-untyped-def]
    api = client_for(make_user(Role.CEO))
    response = api.post(
        "/api/v1/clients", {"company_id": str(companies["sas"].id), "name": "AUXO", "code": "HACK"}, format="json"
    )
    assert response.status_code == 400  # Campo desconocido: el código no se elige.

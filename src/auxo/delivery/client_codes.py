"""Código corto de cliente (3 a 4 letras), reconocible a partir del nombre y con algo de azar.

Ejemplos: «AUXO» → AUX / AXO / AUO · «Mandioca» → MDCA / MNDC / MNCA · «Banco de Occidente» → BOC / BOD…
- Una palabra: primera letra + letras posteriores al azar (en su orden), prefiriendo consonantes y la última letra.
- Varias palabras: iniciales de las palabras significativas (se ignoran S.A.S., LTDA, de, la, group…),
  completadas con letras de la primera palabra.
- Único por sociedad: se prueban variantes al azar; si se agotan, se añade un dígito.
"""

from __future__ import annotations

import random
import re
import unicodedata
from collections.abc import Callable, Iterable

_VOWELS = frozenset("AEIOU")
_IGNORED = frozenset(
    {
        "SAS", "SA", "S", "A", "LTDA", "LLC", "INC", "CORP", "CO", "CIA", "SRL", "BIC",
        "DE", "DEL", "LA", "LAS", "EL", "LOS", "Y", "E", "THE", "OF", "AND",
        "GROUP", "GRUPO", "COMPANY", "COMPANIA", "HOLDING", "HOLDINGS",
    }
)  # fmt: skip
_MAX_ATTEMPTS = 30
_rng = random.SystemRandom()


def _words(name: str) -> list[str]:
    plain = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode().upper()
    words = [w for w in re.split(r"[^A-Z0-9]+", plain) if w]
    significant = [w for w in words if w not in _IGNORED]
    return significant or words or ["CLI"]


def _ordered_sample(pool: list[tuple[int, str]], k: int, rng: random.Random) -> str:
    chosen = sorted(rng.sample(pool, k))
    return "".join(letter for _, letter in chosen)


def candidate(name: str, rng: random.Random = _rng) -> str:
    """Una variante al azar del código para `name`."""
    words = _words(name)
    if len(words) >= 2:
        initials = "".join(w[0] for w in words[:4])
        if len(initials) >= 3:
            return initials
        rest = [(i, ch) for i, ch in enumerate(words[0][1:])]
        return initials + (_ordered_sample(rest, 1, rng) if rest else "X")

    word = words[0]
    if len(word) <= 3:
        return word.ljust(3, "X")
    size = 3 if len(word) <= 5 else 4
    need = size - 1
    rest = list(enumerate(word[1:]))
    consonants = [(i, ch) for i, ch in rest if ch not in _VOWELS]
    last = rest[-1]
    pool = consonants + ([last] if last not in consonants else [])
    if len(pool) <= need:  # Muy pocas consonantes: se admiten también las vocales para que haya variedad.
        pool = rest
    return word[0] + _ordered_sample(pool, need, rng)


def generate(name: str, taken: Iterable[str], rng: random.Random = _rng) -> str:
    """Código libre para `name` dentro de la sociedad (`taken` = códigos ya usados en ella)."""
    used = {code.upper() for code in taken}
    for _ in range(_MAX_ATTEMPTS):
        code = candidate(name, rng)
        if code not in used:
            return code
    base = candidate(name, rng)[:4]
    for n in range(2, 100):
        code = f"{base}{n}"
        if code not in used:
            return code
    raise RuntimeError("No hay códigos de cliente disponibles para este nombre")


def generator_for(taken: Iterable[str]) -> Callable[[str], str]:
    """Para migraciones: genera códigos recordando los ya asignados en la misma sociedad."""
    used = set(taken)

    def _next(name: str) -> str:
        code = generate(name, used)
        used.add(code)
        return code

    return _next

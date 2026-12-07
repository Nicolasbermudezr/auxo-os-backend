"""Festivos de Colombia (Ley 51 de 1983, «Ley Emiliani», y festivos religiosos ligados a la Pascua).

- Fijos: se celebran el día exacto.
- Trasladables: si no caen en lunes, pasan al lunes siguiente.
- Ligados a la Pascua: Jueves y Viernes Santo (fijos respecto a la Pascua); Ascensión, Corpus Christi y
  Sagrado Corazón se trasladan al lunes (Pascua + 43, + 64 y + 71 días).

Sin dependencias externas: el cálculo es determinista y está cubierto por pruebas con los calendarios oficiales.
"""

from __future__ import annotations

from datetime import date, timedelta
from functools import cache

_FIXED: tuple[tuple[int, int, str], ...] = (
    (1, 1, "Año Nuevo"),
    (5, 1, "Día del Trabajo"),
    (7, 20, "Día de la Independencia"),
    (8, 7, "Batalla de Boyacá"),
    (12, 8, "Inmaculada Concepción"),
    (12, 25, "Navidad"),
)

_MOVABLE_TO_MONDAY: tuple[tuple[int, int, str], ...] = (
    (1, 6, "Reyes Magos"),
    (3, 19, "San José"),
    (6, 29, "San Pedro y San Pablo"),
    (8, 15, "Asunción de la Virgen"),
    (10, 12, "Día de la Raza"),
    (11, 1, "Todos los Santos"),
    (11, 11, "Independencia de Cartagena"),
)


def easter_sunday(year: int) -> date:
    """Domingo de Pascua (algoritmo gregoriano anónimo, Meeus/Jones/Butcher)."""
    a = year % 19
    b, c = divmod(year, 100)
    d, e = divmod(b, 4)
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i, k = divmod(c, 4)
    l_ = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l_) // 451
    month, day = divmod(h + l_ - 7 * m + 114, 31)
    return date(year, month, day + 1)


def _next_monday(d: date) -> date:
    return d + timedelta(days=(7 - d.weekday()) % 7)


@cache
def holidays(year: int) -> dict[date, str]:
    out: dict[date, str] = {}

    def add(d: date, name: str) -> None:
        # Dos festivos pueden coincidir (p. ej. 2025-06-30: San Pedro y San Pablo + Sagrado Corazón).
        out[d] = f"{out[d]} y {name}" if d in out else name

    for month, day, name in _FIXED:
        add(date(year, month, day), name)
    for month, day, name in _MOVABLE_TO_MONDAY:
        add(_next_monday(date(year, month, day)), name)
    easter = easter_sunday(year)
    add(easter - timedelta(days=3), "Jueves Santo")
    add(easter - timedelta(days=2), "Viernes Santo")
    add(easter + timedelta(days=43), "Ascensión del Señor")
    add(easter + timedelta(days=64), "Corpus Christi")
    add(easter + timedelta(days=71), "Sagrado Corazón")
    return out


def holiday_name(d: date) -> str | None:
    return holidays(d.year).get(d)


def is_business_day(d: date) -> bool:
    """Lunes a viernes que no es festivo en Colombia."""
    return d.weekday() < 5 and d not in holidays(d.year)

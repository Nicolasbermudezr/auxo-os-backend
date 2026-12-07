"""Festivos de Colombia: comparados con los calendarios oficiales publicados."""

from __future__ import annotations

from datetime import date

import pytest

from auxo.core import holidays_co

OFFICIAL = {
    2025: [
        "01-01",
        "01-06",
        "03-24",
        "04-17",
        "04-18",
        "05-01",
        "06-02",
        "06-23",
        "06-30",
        "07-20",
        "08-07",
        "08-18",
        "10-13",
        "11-03",
        "11-17",
        "12-08",
        "12-25",
    ],
    2026: [
        "01-01",
        "01-12",
        "03-23",
        "04-02",
        "04-03",
        "05-01",
        "05-18",
        "06-08",
        "06-15",
        "06-29",
        "07-20",
        "08-07",
        "08-17",
        "10-12",
        "11-02",
        "11-16",
        "12-08",
        "12-25",
    ],
}


@pytest.mark.parametrize("year", sorted(OFFICIAL))
def test_matches_official_calendar(year: int) -> None:
    assert sorted(d.strftime("%m-%d") for d in holidays_co.holidays(year)) == OFFICIAL[year]


@pytest.mark.parametrize(
    ("year", "easter"), [(2024, date(2024, 3, 31)), (2025, date(2025, 4, 20)), (2026, date(2026, 4, 5))]
)
def test_easter(year: int, easter: date) -> None:
    assert holidays_co.easter_sunday(year) == easter


def test_coinciding_holidays_keep_both_names() -> None:
    assert holidays_co.holiday_name(date(2025, 6, 30)) == "San Pedro y San Pablo y Sagrado Corazón"


def test_business_days() -> None:
    assert holidays_co.is_business_day(date(2026, 11, 13))  # Viernes
    assert not holidays_co.is_business_day(date(2026, 11, 14))  # Sábado
    assert not holidays_co.is_business_day(date(2026, 11, 16))  # Lunes festivo (Independencia de Cartagena)

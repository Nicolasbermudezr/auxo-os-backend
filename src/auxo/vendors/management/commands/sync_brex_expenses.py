"""Trae de Brex los gastos de proveedores. Pensado para correr programado (p. ej. cada día) desde la
infraestructura: `python manage.py sync_brex_expenses` (o `--since AAAA-MM-DD` para traer desde una fecha)."""

from __future__ import annotations

from datetime import date
from typing import Any

from django.core.management.base import BaseCommand, CommandError, CommandParser

from auxo.vendors import services


class Command(BaseCommand):
    help = "Sincroniza con Brex los gastos de proveedores."

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("--since", type=date.fromisoformat, default=None, help="Desde esta fecha (AAAA-MM-DD).")

    def handle(self, *args: Any, **options: Any) -> None:
        run = services.sync(actor=None, since=options["since"])
        if not run.ok:
            raise CommandError(f"Brex: {run.detail}")
        self.stdout.write(f"Gastos leídos: {run.fetched}; nuevos: {run.created}; actualizados: {run.updated}.")

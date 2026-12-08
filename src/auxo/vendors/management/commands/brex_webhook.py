"""Registra o lista el webhook de AUXO en Brex (evento EXPENSE_PAYMENT_UPDATED).

    python manage.py brex_webhook --list
    python manage.py brex_webhook --register https://os.auxo.co/webhooks/brex

Brex admite una sola URL por cliente y exige HTTPS. El token debe ser de un usuario con rol de administrador de
tarjetas (CARD_ADMIN) para recibir los gastos.
"""

from __future__ import annotations

from typing import Any

from django.core.management.base import BaseCommand, CommandError, CommandParser

from auxo.core.errors import ProblemError
from auxo.vendors import brex


class Command(BaseCommand):
    help = "Registra (--register URL) o lista (--list) el webhook de Brex."

    def add_arguments(self, parser: CommandParser) -> None:
        group = parser.add_mutually_exclusive_group(required=True)
        group.add_argument("--register", metavar="URL")
        group.add_argument("--list", action="store_true")

    def handle(self, *args: Any, **options: Any) -> None:
        try:
            if options["register"]:
                url = str(options["register"])
                if not url.startswith("https://"):
                    raise CommandError("Brex solo acepta URLs HTTPS.")
                hook = brex.register_webhook(url)
                self.stdout.write(f"Registrado: {hook.get('id')} · {hook.get('status')} · {hook.get('url')}")
                return
            hooks = brex.list_webhooks()
            if not hooks:
                self.stdout.write("No hay webhooks registrados en Brex.")
            for hook in hooks:
                events = ", ".join(hook.get("event_types") or [])
                self.stdout.write(f"{hook.get('id')} · {hook.get('status')} · {hook.get('url')} · {events}")
        except ProblemError as exc:
            raise CommandError(str(exc.detail)) from exc

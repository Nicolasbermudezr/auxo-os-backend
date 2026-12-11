"""Borra los LoginAttempt vencidos o ya consumidos hace más de N días (por defecto 1).

    python manage.py purge_login_attempts [--days 1]

Cada inicio de sesión OIDC inserta una fila; sin limpieza la tabla crece sin límite. Pensado para un cron diario.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

from django.core.management.base import BaseCommand, CommandParser
from django.db.models import Q
from django.utils import timezone

from auxo.identity.models import LoginAttempt


class Command(BaseCommand):
    help = "Borra los intentos de inicio de sesión OIDC vencidos o consumidos hace más de --days días."

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument("--days", type=int, default=1)

    def handle(self, *args: Any, **options: Any) -> None:
        cutoff = timezone.now() - timedelta(days=options["days"])
        deleted, _ = LoginAttempt.objects.filter(Q(expires_at__lt=cutoff) | Q(consumed_at__lt=cutoff)).delete()
        self.stdout.write(f"Intentos de inicio de sesión borrados: {deleted}")

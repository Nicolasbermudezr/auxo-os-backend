"""SOLO DESARROLLO LOCAL: enlace de un solo uso para entrar al admin sin credenciales de Google.

    python manage.py admin_dev_link --email ceo@auxo.co

Se niega a funcionar fuera de AUXO_ENV=local con DEBUG activo. El enlace vale 5 minutos, se usa una
sola vez (se guarda solo su hash) y sigue exigiendo un usuario activo con rol CEO o CTO global.
"""

from __future__ import annotations

import hashlib
import secrets
from datetime import timedelta
from typing import Any

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from auxo.access import policy
from auxo.audit import services as audit
from auxo.audit.models import AuditEvent
from auxo.backoffice.auth import can_use_admin
from auxo.identity.models import LoginAttempt, User

TTL = timedelta(minutes=5)


class Command(BaseCommand):
    help = "SOLO LOCAL: genera un enlace de un solo uso (5 min) para entrar al admin sin Google."

    def add_arguments(self, parser: Any) -> None:
        parser.add_argument("--email", required=True)
        parser.add_argument("--port", type=int, default=8000)

    def handle(self, *args: Any, **options: Any) -> None:
        if settings.ENVIRONMENT != "local" or not settings.DEBUG:
            raise CommandError("Este comando solo está disponible en desarrollo local (AUXO_ENV=local y DEBUG).")
        user = User.objects.filter(email__iexact=options["email"].strip()).first()
        if user is None or user.status != User.Status.ACTIVE:
            raise CommandError("El usuario no existe o no está activo.")
        if not can_use_admin(policy.active_grants(user.id)):
            raise CommandError("Solo el CEO o el CTO con alcance global pueden entrar al admin.")

        token = secrets.token_urlsafe(32)
        LoginAttempt.objects.create(
            purpose=LoginAttempt.Purpose.ADMIN_DEV,
            state_hash=hashlib.sha256(token.encode()).hexdigest(),
            nonce="-",
            code_verifier=str(user.id),
            expires_at=timezone.now() + TTL,
        )
        audit.record(
            "identity.admin_dev_link.issued",
            actor_id=None,
            actor_type=AuditEvent.ActorType.SERVICE,
            entity_type="user",
            entity_id=user.id,
        )
        self.stdout.write(f"http://localhost:{options['port']}/admin/dev-login?token={token}")
        self.stdout.write("Válido 5 minutos y un solo uso.")

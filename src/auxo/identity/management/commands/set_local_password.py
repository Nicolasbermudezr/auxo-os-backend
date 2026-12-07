"""TEMPORAL — SOLO LOCAL (ADR-014): asigna o quita la contraseña de un usuario.

    docker compose exec api python manage.py set_local_password --email tu.correo@auxo.co
    docker compose exec api python manage.py set_local_password --email tu.correo@auxo.co --clear

La contraseña se pide por teclado (no como argumento, para que no quede en el historial de la terminal)
y solo se guarda su hash. Se niega a funcionar si AUXO_PASSWORD_LOGIN está apagado o fuera de local.
"""

from __future__ import annotations

from getpass import getpass
from typing import Any

from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.core.management.base import BaseCommand, CommandError

from auxo.audit import services as audit
from auxo.audit.models import AuditEvent
from auxo.identity import password_login
from auxo.identity.models import User


class Command(BaseCommand):
    help = "SOLO LOCAL: asigna (o quita con --clear) la contraseña temporal de un usuario."

    def add_arguments(self, parser: Any) -> None:
        parser.add_argument("--email", required=True)
        parser.add_argument("--clear", action="store_true", help="Quita la contraseña (vuelve a solo Google).")

    def handle(self, *args: Any, **options: Any) -> None:
        if not password_login.enabled():
            raise CommandError("El login con contraseña está apagado (AUXO_PASSWORD_LOGIN) o no es entorno local.")
        user = User.objects.filter(email__iexact=options["email"].strip()).first()
        if user is None:
            raise CommandError("El usuario no existe. Invítalo primero desde la plataforma o el admin.")

        if options["clear"]:
            user.set_unusable_password()
            event = "identity.local_password.cleared"
        else:
            password = getpass("Nueva contraseña (mín. 12 caracteres): ")
            if password != getpass("Repítela: "):
                raise CommandError("Las contraseñas no coinciden.")
            try:
                validate_password(password, user)
            except ValidationError as exc:
                raise CommandError(" ".join(exc.messages)) from exc
            user.set_password(password)
            event = "identity.local_password.set"
        user.save(update_fields=["password", "updated_at"])
        audit.record(
            event, actor_id=None, actor_type=AuditEvent.ActorType.SERVICE, entity_type="user", entity_id=user.id
        )
        self.stdout.write(self.style.SUCCESS("Listo." if options["clear"] else "Contraseña asignada."))
        if user.status != User.Status.ACTIVE:
            self.stdout.write(self.style.WARNING(f"Ojo: el usuario está {user.get_status_display()}; no podrá entrar."))

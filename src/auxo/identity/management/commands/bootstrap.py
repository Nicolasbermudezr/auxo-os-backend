"""Arranque inicial de la plataforma: sociedades y primer CEO.

Uso (en AWS, mediante una tarea ECS de ejecución única; localmente con manage.py):
    python manage.py bootstrap --ceo-email ceo@auxo.co --ceo-name "Nombre"

Es idempotente para las sociedades y se niega a crear un CEO si ya existe uno activo.
"""

from __future__ import annotations

from typing import Any

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction

from auxo.access.models import RoleAssignment
from auxo.access.roles import Role, ScopeType
from auxo.audit import services as audit
from auxo.audit.models import AuditEvent
from auxo.identity.models import User
from auxo.organization.models import Company

COMPANIES = [
    {
        "legal_name": "AUXO Consulting LLC",
        "short_name": "AUXO LLC",
        "country": "US",
        "default_currency": "USD",
        "timezone": "America/New_York",
    },
    {
        "legal_name": "AUXO SAS",
        "short_name": "AUXO SAS",
        "country": "CO",
        "default_currency": "COP",
        "timezone": "America/Bogota",
    },
]


class Command(BaseCommand):
    help = "Crea las sociedades y la invitación del primer CEO."

    def add_arguments(self, parser: Any) -> None:
        parser.add_argument("--ceo-email", required=True)
        parser.add_argument("--ceo-name", default="")

    @transaction.atomic
    def handle(self, *args: Any, **options: Any) -> None:
        for data in COMPANIES:
            company, created = Company.objects.get_or_create(legal_name=data["legal_name"], defaults=data)
            if created:
                audit.record(
                    "organization.company.created",
                    actor_id=None,
                    actor_type=AuditEvent.ActorType.SERVICE,
                    entity_type="company",
                    entity_id=company.id,
                    changes={"legal_name": company.legal_name},
                )
                self.stdout.write(f"Sociedad creada: {company.short_name}")

        if RoleAssignment.objects.filter(role=Role.CEO, revoked_at__isnull=True).exists():
            raise CommandError("Ya existe un CEO activo. Use la plataforma para gestionar roles.")

        email = options["ceo_email"].strip().lower()
        allowed_domains: list[str] = settings.AUXO_OIDC["ALLOWED_DOMAINS"]
        if email.rsplit("@", 1)[-1] not in allowed_domains:
            raise CommandError("El correo del CEO debe pertenecer al dominio corporativo.")

        user = User.objects.filter(email__iexact=email).first() or User.objects.create_user(
            email=email, full_name=options["ceo_name"]
        )
        RoleAssignment.objects.create(user=user, role=Role.CEO, scope_type=ScopeType.GLOBAL, granted_by=None)
        audit.record(
            "access.role.granted",
            actor_id=None,
            actor_type=AuditEvent.ActorType.SERVICE,
            entity_type="user",
            entity_id=user.id,
            changes={"role": Role.CEO.value, "scope_type": "GLOBAL"},
            justification="bootstrap",
        )
        self.stdout.write(self.style.SUCCESS(f"CEO invitado: {email}. Iniciará sesión con Google Workspace."))

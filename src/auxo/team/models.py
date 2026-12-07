"""Equipo: costo por hora de cada persona y su asignación a proyectos (horas al mes).

Solo C-level (CEO y CTO, permiso `people.team.manage`) ve y cambia esta información; para el resto del
equipo no existe (el api responde 403 y nunca incluye costos en otras respuestas).

- `CostRate`: costo por hora de la persona con fecha de vigencia (historial; rige la última vigente).
- `Allocation`: persona → proyecto con rol, horas al mes, fechas y, opcionalmente, un costo por hora propio
  que reemplaza al de la persona en esa asignación. Al crearla se otorga el rol con alcance al proyecto si la
  persona aún no tiene acceso (vence con la fecha de fin); al terminarla se revoca ese rol.
"""

from __future__ import annotations

from django.conf import settings
from django.db import models
from django.db.models.functions import Lower

from auxo.access.models import RoleAssignment
from auxo.access.roles import Role
from auxo.core.models import TimestampedModel, VersionedModel
from auxo.delivery.models import Client, Project

# Roles que se pueden dar al asignar a alguien a un proyecto (los de alcance proyecto).
ALLOCATION_ROLES = (Role.PROJECT, Role.DEVELOPER, Role.QA, Role.DESIGN, Role.DEVOPS)
MAX_MONTHLY_HOURS = 300


class Currency(models.TextChoices):
    USD = "USD", "USD"
    COP = "COP", "COP"


class CostRate(TimestampedModel):
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="cost_rates")
    hourly_cost = models.DecimalField(max_digits=12, decimal_places=2)
    currency = models.CharField(max_length=3, choices=Currency.choices)
    valid_from = models.DateField()
    note = models.TextField(max_length=500, blank=True, default="")
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["user", "valid_from"], name="cost_rate_one_per_day"),
            models.CheckConstraint(condition=models.Q(hourly_cost__gt=0), name="cost_rate_positive"),
        ]

    def __str__(self) -> str:
        return f"{self.hourly_cost} {self.currency}/h desde {self.valid_from}"


class EmployeeProfile(VersionedModel):
    """Ficha básica del empleado (Administración). La editan solo C-level; la foto la ve toda la plataforma.

    Datos personales mínimos (Ley 1581): solo los que la dirección decidió registrar. La auditoría guarda
    qué campos cambiaron, no sus valores.
    """

    class Contract(models.TextChoices):
        EMPLOYMENT = "EMPLOYMENT", "Laboral"
        SERVICES = "SERVICES", "Prestación de servicios"
        OTHER = "OTHER", "Otro"

    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="employee_profile")
    position = models.CharField(max_length=120, blank=True, default="")
    area = models.CharField(max_length=80, blank=True, default="")
    phone = models.CharField(max_length=30, blank=True, default="")
    city = models.CharField(max_length=80, blank=True, default="")
    start_date = models.DateField(null=True, blank=True)
    contract_type = models.CharField(max_length=12, choices=Contract.choices, blank=True, default="")
    # Foto en almacenamiento privado (clave interna, nunca expuesta).
    photo_key = models.CharField(max_length=200, blank=True, default="")
    photo_content_type = models.CharField(max_length=50, blank=True, default="")
    photo_sha256 = models.CharField(max_length=64, blank=True, default="")
    updated_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )

    def __str__(self) -> str:
        return f"Ficha de {self.user}"


class Allocation(VersionedModel):
    class Status(models.TextChoices):
        ACTIVE = "ACTIVE", "Activa"
        ENDED = "ENDED", "Terminada"

    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="allocations")
    project = models.ForeignKey(Project, on_delete=models.PROTECT, related_name="+")
    role = models.CharField(max_length=20, choices=[(r.value, r.value) for r in ALLOCATION_ROLES])
    monthly_hours = models.DecimalField(max_digits=6, decimal_places=2)
    start_date = models.DateField()
    end_date = models.DateField(null=True, blank=True)
    hourly_cost_override = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    override_currency = models.CharField(max_length=3, choices=Currency.choices, blank=True, default="")
    # Tarifa de venta propia en este proyecto (reemplaza la de la persona y la de su rol). Solo para márgenes.
    bill_rate_override = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    bill_override_currency = models.CharField(max_length=3, choices=Currency.choices, blank=True, default="")
    notes = models.TextField(max_length=500, blank=True, default="")
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.ACTIVE)
    # Rol otorgado por esta asignación (nulo si la persona ya tenía acceso al proyecto por otro rol).
    role_assignment = models.ForeignKey(
        RoleAssignment, on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    ended_at = models.DateTimeField(null=True, blank=True)
    ended_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["user", "project"],
                condition=models.Q(status="ACTIVE"),
                name="allocation_one_active_per_project",
            ),
            models.CheckConstraint(
                condition=models.Q(monthly_hours__gt=0) & models.Q(monthly_hours__lte=MAX_MONTHLY_HOURS),
                name="allocation_monthly_hours_range",
            ),
            models.CheckConstraint(
                condition=models.Q(end_date__isnull=True) | models.Q(end_date__gte=models.F("start_date")),
                name="allocation_dates_order",
            ),
            models.CheckConstraint(
                condition=(models.Q(hourly_cost_override__isnull=True) & models.Q(override_currency=""))
                | (models.Q(hourly_cost_override__gt=0) & ~models.Q(override_currency="")),
                name="allocation_override_consistent",
            ),
            models.CheckConstraint(
                condition=(models.Q(bill_rate_override__isnull=True) & models.Q(bill_override_currency=""))
                | (models.Q(bill_rate_override__gt=0) & ~models.Q(bill_override_currency="")),
                name="allocation_bill_override_consistent",
            ),
        ]
        indexes = [models.Index(fields=["project", "status"], name="allocation_project_idx")]

    def __str__(self) -> str:
        return f"{self.user} → {self.project} · {self.monthly_hours} h/mes"


# --- Finanzas del equipo: roles, tarifa de venta por hora y tasa USD/COP -----------------------------


class TeamRole(VersionedModel):
    """Rol del equipo para finanzas (p. ej. «Desarrollador Senior»): lo que AUXO factura por hora a quien lo
    ocupa y un costo de referencia. Distinto de los roles de acceso (access.roles). Solo C-level."""

    name = models.CharField(max_length=80)
    description = models.CharField(max_length=300, blank=True, default="")
    bill_rate = models.DecimalField(max_digits=12, decimal_places=2)
    bill_currency = models.CharField(max_length=3, choices=Currency.choices, default=Currency.USD)
    reference_cost = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    reference_cost_currency = models.CharField(max_length=3, choices=Currency.choices, blank=True, default="")
    is_active = models.BooleanField(default=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")

    class Meta:
        constraints = [
            models.UniqueConstraint(Lower("name"), name="team_role_name_unique"),
            models.CheckConstraint(condition=models.Q(bill_rate__gt=0), name="team_role_bill_positive"),
            models.CheckConstraint(
                condition=(models.Q(reference_cost__isnull=True) & models.Q(reference_cost_currency=""))
                | (models.Q(reference_cost__gt=0) & ~models.Q(reference_cost_currency="")),
                name="team_role_reference_consistent",
            ),
        ]

    def __str__(self) -> str:
        return self.name


class MemberFinance(VersionedModel):
    """Rol del equipo de la persona y, opcionalmente, su tarifa de venta propia (reemplaza la del rol)."""

    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    team_role = models.ForeignKey(TeamRole, null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    bill_rate_override = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    bill_override_currency = models.CharField(max_length=3, choices=Currency.choices, blank=True, default="")
    updated_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=(models.Q(bill_rate_override__isnull=True) & models.Q(bill_override_currency=""))
                | (models.Q(bill_rate_override__gt=0) & ~models.Q(bill_override_currency="")),
                name="member_finance_bill_consistent",
            ),
        ]


class FxReferenceRate(TimestampedModel):
    """Tasa USD/COP de referencia de un mes (pesos por dólar). Se usa para los márgenes de quienes cobran en
    pesos mientras su pago del mes no se ha cerrado con su propia tasa (Honorarios → «Marcar como pagada»)."""

    month = models.DateField(unique=True)  # Primer día del mes.
    usd_cop = models.DecimalField(max_digits=10, decimal_places=2)
    note = models.CharField(max_length=300, blank=True, default="")
    set_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")

    class Meta:
        constraints = [
            models.CheckConstraint(condition=models.Q(usd_cop__gt=0), name="fx_reference_positive"),
            models.CheckConstraint(condition=models.Q(month__day=1), name="fx_reference_first_day"),
        ]


class ClientRoleRate(VersionedModel):
    """Tarifario del cliente: lo que se le factura por una hora de cada rol del equipo (p. ej. ACME paga 55 USD
    por un Desarrollador Senior). En los márgenes reemplaza la tarifa general del rol y la propia de la persona
    en los proyectos de ese cliente; solo la tarifa propia de la asignación la reemplaza. Solo el CEO."""

    client = models.ForeignKey(Client, on_delete=models.PROTECT, related_name="+")
    team_role = models.ForeignKey(TeamRole, on_delete=models.PROTECT, related_name="+")
    bill_rate = models.DecimalField(max_digits=12, decimal_places=2)
    bill_currency = models.CharField(max_length=3, choices=Currency.choices, default=Currency.USD)
    note = models.CharField(max_length=300, blank=True, default="")
    updated_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["client", "team_role"], name="client_role_rate_unique"),
            models.CheckConstraint(condition=models.Q(bill_rate__gt=0), name="client_role_rate_positive"),
        ]

    def __str__(self) -> str:
        return f"{self.bill_rate} {self.bill_currency}/h"

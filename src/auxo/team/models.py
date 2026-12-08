"""Equipo: costo por hora de cada persona y su asignación a proyectos (horas al mes).

C-level (CEO y CTO, permiso `people.team.manage`) gestiona las asignaciones; los costos, márgenes y la venta
por hora solo los ve y cambia el CEO (`pricing.cost.view`). Para el resto del equipo no existe (el api responde
403 y nunca incluye costos en otras respuestas).

- `CostRate`: costo por hora de la persona con fecha de vigencia (historial; rige la última vigente).
- `Allocation`: persona → proyecto con rol, horas al mes, fechas y, opcionalmente, un costo por hora propio
  que reemplaza al de la persona en esa asignación. Al crearla se otorga el rol con alcance al proyecto si la
  persona aún no tiene acceso (vence con la fecha de fin); al terminarla se revoca ese rol.
"""

from __future__ import annotations

from decimal import Decimal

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
    # Ingreso y retiro de la empresa (distintas de las fechas de inicio y fin en cada proyecto).
    start_date = models.DateField(null=True, blank=True)
    end_date = models.DateField(null=True, blank=True)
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
    # Rol global con que está en el equipo del proyecto (p. ej. «Dev Backend»). Las asignaciones anteriores a la
    # alineación de roles pueden no tenerlo.
    team_role = models.ForeignKey("TeamRole", on_delete=models.PROTECT, null=True, blank=True, related_name="+")
    # Permiso de acceso en el proyecto: el `project_access` del rol global al asignar.
    role = models.CharField(max_length=20, choices=[(r.value, r.value) for r in ALLOCATION_ROLES])
    monthly_hours = models.DecimalField(max_digits=6, decimal_places=2)
    start_date = models.DateField()
    end_date = models.DateField(null=True, blank=True)
    hourly_cost_override = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    override_currency = models.CharField(max_length=3, choices=Currency.choices, blank=True, default="")
    # Tarifa de venta propia en este proyecto (reemplaza la del cliente y la calculada con costo + margen). Solo para
    # márgenes.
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


# --- Finanzas del equipo: roles con margen, venta por hora y tasa USD/COP ----------------------------


class TeamRole(VersionedModel):
    """Rol del equipo para finanzas (p. ej. «Dev Backend») con su margen objetivo en % sobre la venta (obligatorio).
    La venta por hora de quien lo ocupa sale de su propio costo: costo / (1 - margen); la persona puede tener un
    margen propio. Distinto de los roles de acceso (access.roles). Solo el CEO. Los roles por defecto los crea la
    migración 0005 (`created_by` vacío)."""

    name = models.CharField(max_length=80)
    description = models.CharField(max_length=300, blank=True, default="")
    # Margen propio del rol; vacío = sigue el margen por defecto (variable DEFAULT_ROLE_MARGIN_PCT, editable).
    target_margin_pct = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True)
    # Permiso que da en un proyecto a quien se asigna con este rol (p. ej. Dev Backend → DEVELOPER).
    project_access = models.CharField(max_length=20, choices=[(r.value, r.value) for r in ALLOCATION_ROLES])
    reference_cost = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    reference_cost_currency = models.CharField(max_length=3, choices=Currency.choices, blank=True, default="")
    is_active = models.BooleanField(default=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(Lower("name"), name="team_role_name_unique"),
            models.CheckConstraint(
                condition=models.Q(target_margin_pct__isnull=True)
                | (models.Q(target_margin_pct__gt=0) & models.Q(target_margin_pct__lt=100)),
                name="team_role_margin_range",
            ),
            models.CheckConstraint(
                condition=(models.Q(reference_cost__isnull=True) & models.Q(reference_cost_currency=""))
                | (models.Q(reference_cost__gt=0) & ~models.Q(reference_cost_currency="")),
                name="team_role_reference_consistent",
            ),
        ]

    def __str__(self) -> str:
        return self.name

    @property
    def follows_default_margin(self) -> bool:
        return self.target_margin_pct is None

    def effective_margin_pct(self, default: Decimal | None = None) -> Decimal:
        """Margen que rige: el propio del rol o el margen por defecto vigente (`default` si ya se leyó)."""
        if self.target_margin_pct is not None:
            return self.target_margin_pct
        return default if default is not None else default_role_margin()


def default_role_margin() -> Decimal:
    """Margen por defecto de los roles (variable editable en vivo; ver CONSTANCE_CONFIG)."""
    from constance import config  # Import diferido: constance lee la base al primer acceso.

    return Decimal(str(config.DEFAULT_ROLE_MARGIN_PCT))


class MemberFinance(VersionedModel):
    """Rol del equipo de la persona y, opcionalmente, su margen propio en % (reemplaza el de su rol). La venta por
    hora sale de su costo (`CostRate`, pactado con cada persona): costo / (1 - margen)."""

    user = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")
    # Rol principal: de él sale el margen. La persona puede tener además otros roles (para asignarla a proyectos).
    team_role = models.ForeignKey(TeamRole, null=True, blank=True, on_delete=models.PROTECT, related_name="+")
    extra_roles = models.ManyToManyField(TeamRole, blank=True, related_name="+")
    target_margin_pct = models.DecimalField(max_digits=5, decimal_places=2, null=True, blank=True)
    updated_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="+")

    class Meta:
        constraints = [
            models.CheckConstraint(
                condition=models.Q(target_margin_pct__isnull=True)
                | (models.Q(target_margin_pct__gt=0) & models.Q(target_margin_pct__lt=100)),
                name="member_finance_margin_range",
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
    por un Dev Backend). En los márgenes de los proyectos de ese cliente reemplaza la venta calculada con costo +
    margen; solo la tarifa propia de la asignación la reemplaza. Solo el CEO."""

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

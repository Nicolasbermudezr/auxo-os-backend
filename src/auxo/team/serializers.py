from __future__ import annotations

from decimal import Decimal

from rest_framework import serializers

from auxo.identity.serializers import StrictSerializer
from auxo.team.models import ALLOCATION_ROLES, MAX_MONTHLY_HOURS, Currency, EmployeeProfile

_MIN_COST = Decimal("0.01")
_MIN_HOURS = Decimal("0.5")
_MAX_MARGIN = Decimal("95")
_MAX_HOURS = Decimal(MAX_MONTHLY_HOURS)
_OVERRIDE_CURRENCY = [("", "Sin costo propio"), *Currency.choices]


class RateIn(StrictSerializer):
    hourly_cost = serializers.DecimalField(max_digits=12, decimal_places=2, min_value=_MIN_COST)
    currency = serializers.ChoiceField(choices=Currency.choices)
    valid_from = serializers.DateField()
    note = serializers.CharField(max_length=500, allow_blank=True, default="")


class AllocationIn(StrictSerializer):
    user_id = serializers.UUIDField()
    project_id = serializers.UUIDField()
    # Rol global; vacío = el rol de la persona.
    team_role_id = serializers.UUIDField(required=False, allow_null=True, default=None)
    monthly_hours = serializers.DecimalField(max_digits=6, decimal_places=2, min_value=_MIN_HOURS, max_value=_MAX_HOURS)
    start_date = serializers.DateField()
    end_date = serializers.DateField(required=False, allow_null=True, default=None)
    hourly_cost_override = serializers.DecimalField(
        max_digits=12, decimal_places=2, min_value=_MIN_COST, required=False, allow_null=True, default=None
    )
    override_currency = serializers.ChoiceField(choices=_OVERRIDE_CURRENCY, required=False, default="")
    bill_rate_override = serializers.DecimalField(
        max_digits=12, decimal_places=2, min_value=_MIN_COST, required=False, allow_null=True, default=None
    )
    bill_override_currency = serializers.ChoiceField(choices=_OVERRIDE_CURRENCY, required=False, default="")
    notes = serializers.CharField(max_length=500, allow_blank=True, default="")


class AllocationUpdateIn(StrictSerializer):
    """Reemplaza los campos editables (el formulario envía todos)."""

    monthly_hours = serializers.DecimalField(max_digits=6, decimal_places=2, min_value=_MIN_HOURS, max_value=_MAX_HOURS)
    end_date = serializers.DateField(allow_null=True)
    hourly_cost_override = serializers.DecimalField(
        max_digits=12, decimal_places=2, min_value=_MIN_COST, allow_null=True
    )
    override_currency = serializers.ChoiceField(choices=_OVERRIDE_CURRENCY, allow_blank=True)
    bill_rate_override = serializers.DecimalField(
        max_digits=12, decimal_places=2, min_value=_MIN_COST, required=False, allow_null=True, default=None
    )
    bill_override_currency = serializers.ChoiceField(
        choices=_OVERRIDE_CURRENCY, allow_blank=True, required=False, default=""
    )
    notes = serializers.CharField(max_length=500, allow_blank=True, default="")


class TeamRoleIn(StrictSerializer):
    name = serializers.CharField(max_length=80)
    description = serializers.CharField(max_length=300, allow_blank=True, default="")
    # Vacío = el rol sigue el margen por defecto (variable editable).
    target_margin_pct = serializers.DecimalField(
        max_digits=5,
        decimal_places=2,
        min_value=_MIN_COST,
        max_value=_MAX_MARGIN,
        required=False,
        allow_null=True,
        default=None,
    )
    project_access = serializers.ChoiceField(choices=[r.value for r in ALLOCATION_ROLES])
    reference_cost = serializers.DecimalField(
        max_digits=12, decimal_places=2, min_value=_MIN_COST, required=False, allow_null=True, default=None
    )
    reference_cost_currency = serializers.ChoiceField(choices=_OVERRIDE_CURRENCY, required=False, default="")
    is_active = serializers.BooleanField(required=False, default=True)


class MemberFinanceIn(StrictSerializer):
    """Rol principal obligatorio; otros roles y margen propio opcionales (vacío = el del rol principal)."""

    team_role_id = serializers.UUIDField()
    # None = no cambian; lista (aun vacía) = reemplaza los otros roles.
    extra_role_ids = serializers.ListField(
        child=serializers.UUIDField(), required=False, allow_null=True, default=None, max_length=20
    )
    target_margin_pct = serializers.DecimalField(
        max_digits=5,
        decimal_places=2,
        min_value=_MIN_COST,
        max_value=_MAX_MARGIN,
        required=False,
        allow_null=True,
        default=None,
    )


class DefaultMarginIn(StrictSerializer):
    default_margin_pct = serializers.DecimalField(
        max_digits=5, decimal_places=2, min_value=_MIN_COST, max_value=_MAX_MARGIN
    )


class ClientRateIn(StrictSerializer):
    bill_rate = serializers.DecimalField(max_digits=12, decimal_places=2, min_value=_MIN_COST)
    bill_currency = serializers.ChoiceField(choices=Currency.choices)
    note = serializers.CharField(max_length=300, allow_blank=True, default="")


class FxIn(StrictSerializer):
    usd_cop = serializers.DecimalField(max_digits=10, decimal_places=2, min_value=Decimal("1"))
    note = serializers.CharField(max_length=300, allow_blank=True, default="")


class ProfileIn(StrictSerializer):
    """Reemplaza la ficha completa (el formulario envía todos los campos)."""

    position = serializers.CharField(max_length=120, allow_blank=True)
    area = serializers.CharField(max_length=80, allow_blank=True)
    phone = serializers.RegexField(r"^[0-9+()\- ]{0,30}$", max_length=30, allow_blank=True)
    city = serializers.CharField(max_length=80, allow_blank=True)
    start_date = serializers.DateField(allow_null=True)
    end_date = serializers.DateField(required=False, allow_null=True, default=None)
    contract_type = serializers.ChoiceField(choices=[("", "Sin definir"), *EmployeeProfile.Contract.choices])


class PhotoIn(StrictSerializer):
    photo = serializers.FileField(allow_empty_file=False)


class AllocationEndIn(StrictSerializer):
    end_date = serializers.DateField(required=False, allow_null=True, default=None)

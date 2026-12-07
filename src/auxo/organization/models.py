from __future__ import annotations

from django.db import models
from django.db.models.functions import Lower

from auxo.core.models import TimestampedModel


class Company(TimestampedModel):
    """Sociedad legal (AUXO Consulting LLC, AUXO SAS)."""

    class Country(models.TextChoices):
        US = "US", "Estados Unidos"
        CO = "CO", "Colombia"

    legal_name = models.CharField(max_length=200)
    short_name = models.CharField(max_length=50)
    country = models.CharField(max_length=2, choices=Country.choices)
    default_currency = models.CharField(max_length=3)
    timezone = models.CharField(max_length=64)
    is_active = models.BooleanField(default=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(Lower("legal_name"), name="company_legal_name_uniq"),
            models.CheckConstraint(
                condition=models.Q(default_currency__regex=r"^[A-Z]{3}$"), name="company_currency_iso4217"
            ),
        ]

    def __str__(self) -> str:
        return self.short_name


class Department(TimestampedModel):
    company = models.ForeignKey(Company, on_delete=models.PROTECT, related_name="departments")
    name = models.CharField(max_length=120)
    parent = models.ForeignKey("self", on_delete=models.PROTECT, null=True, blank=True, related_name="children")

    class Meta:
        constraints = [models.UniqueConstraint("company", Lower("name"), name="department_name_uniq_per_company")]

    def __str__(self) -> str:
        return self.name

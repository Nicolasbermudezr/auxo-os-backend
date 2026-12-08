"""Margen objetivo en % por persona, tarifa del rol opcional y roles del equipo por defecto."""

import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models

DEFAULT_ROLES = (
    "CEO",
    "CTO",
    "Project Manager",
    "Product Owner (PO)",
    "QA",
    "Dev Frontend",
    "Dev Backend",
    "Dev Fullstack",
    "Designer",
    "DevOps",
    "IT Analyst",
)


def create_default_roles(apps, schema_editor):  # type: ignore[no-untyped-def]
    """Crea los roles que falten (sin tarifa: se fija por persona, con tarifa propia o margen)."""
    team_role = apps.get_model("team", "TeamRole")
    existing = {name.lower() for name in team_role.objects.values_list("name", flat=True)}
    for name in DEFAULT_ROLES:
        if name.lower() not in existing:
            team_role.objects.create(name=name)


class Migration(migrations.Migration):

    dependencies = [
        ("team", "0004_clientrolerate"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.RemoveConstraint(model_name="teamrole", name="team_role_bill_positive"),
        migrations.AlterField(
            model_name="teamrole",
            name="bill_rate",
            field=models.DecimalField(blank=True, decimal_places=2, max_digits=12, null=True),
        ),
        migrations.AlterField(
            model_name="teamrole",
            name="bill_currency",
            field=models.CharField(blank=True, choices=[("USD", "USD"), ("COP", "COP")], default="", max_length=3),
        ),
        migrations.AlterField(
            model_name="teamrole",
            name="created_by",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="+",
                to=settings.AUTH_USER_MODEL,
            ),
        ),
        migrations.AddConstraint(
            model_name="teamrole",
            constraint=models.CheckConstraint(
                condition=(models.Q(("bill_rate__isnull", True), ("bill_currency", "")))
                | (models.Q(("bill_rate__gt", 0)) & ~models.Q(("bill_currency", ""))),
                name="team_role_bill_consistent",
            ),
        ),
        migrations.AddField(
            model_name="memberfinance",
            name="target_margin_pct",
            field=models.DecimalField(blank=True, decimal_places=2, max_digits=5, null=True),
        ),
        migrations.AddConstraint(
            model_name="memberfinance",
            constraint=models.CheckConstraint(
                condition=models.Q(("target_margin_pct__isnull", True))
                | models.Q(("target_margin_pct__gt", 0), ("target_margin_pct__lt", 100)),
                name="member_finance_margin_range",
            ),
        ),
        migrations.AddConstraint(
            model_name="memberfinance",
            constraint=models.CheckConstraint(
                condition=models.Q(("bill_rate_override__isnull", True)) | models.Q(("target_margin_pct__isnull", True)),
                name="member_finance_one_price",
            ),
        ),
        migrations.RunPython(create_default_roles, migrations.RunPython.noop),
    ]

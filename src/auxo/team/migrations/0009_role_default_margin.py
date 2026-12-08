"""El margen del rol pasa a ser opcional: vacío = sigue el margen por defecto (variable DEFAULT_ROLE_MARGIN_PCT de
django-constance, editable por el CEO). Los roles por defecto que siguen en 40 % pasan a seguir esa variable."""

from decimal import Decimal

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


def follow_default(apps, schema_editor):  # type: ignore[no-untyped-def]
    team_role = apps.get_model("team", "TeamRole")
    team_role.objects.filter(name__in=DEFAULT_ROLES, created_by__isnull=True, target_margin_pct=Decimal("40")).update(
        target_margin_pct=None
    )


def back_to_forty(apps, schema_editor):  # type: ignore[no-untyped-def]
    apps.get_model("team", "TeamRole").objects.filter(target_margin_pct__isnull=True).update(
        target_margin_pct=Decimal("40")
    )


class Migration(migrations.Migration):
    dependencies = [
        ("team", "0008_member_roles_retirement"),
    ]

    operations = [
        migrations.RemoveConstraint(model_name="teamrole", name="team_role_margin_range"),
        migrations.AlterField(
            model_name="teamrole",
            name="target_margin_pct",
            field=models.DecimalField(blank=True, decimal_places=2, max_digits=5, null=True),
        ),
        migrations.AddConstraint(
            model_name="teamrole",
            constraint=models.CheckConstraint(
                condition=models.Q(target_margin_pct__isnull=True)
                | (models.Q(target_margin_pct__gt=0) & models.Q(target_margin_pct__lt=100)),
                name="team_role_margin_range",
            ),
        ),
        migrations.RunPython(follow_default, back_to_forty),
    ]

"""Alinea los roles de los proyectos con los roles globales: cada rol global define el permiso que da en un proyecto
y la asignación guarda el rol global. Los roles existentes reciben el permiso según su nombre (editable)."""

import django.db.models.deletion
from django.db import migrations, models

ACCESS = [("PROJECT", "PROJECT"), ("DEVELOPER", "DEVELOPER"), ("QA", "QA"), ("DESIGN", "DESIGN"), ("DEVOPS", "DEVOPS")]

# Nombre del rol (en minúsculas) → permiso en el proyecto. Lo que no esté aquí queda como DEVELOPER.
BY_NAME = {
    "ceo": "PROJECT",
    "cto": "PROJECT",
    "project manager": "PROJECT",
    "product owner (po)": "PROJECT",
    "qa": "QA",
    "designer": "DESIGN",
    "devops": "DEVOPS",
}


def set_project_access(apps, schema_editor):  # type: ignore[no-untyped-def]
    team_role = apps.get_model("team", "TeamRole")
    for role in team_role.objects.all():
        role.project_access = BY_NAME.get(role.name.lower(), "DEVELOPER")
        role.save(update_fields=["project_access"])


class Migration(migrations.Migration):

    dependencies = [
        ("team", "0006_role_margin_required"),
    ]

    operations = [
        migrations.AddField(
            model_name="teamrole",
            name="project_access",
            field=models.CharField(choices=ACCESS, default="DEVELOPER", max_length=20),
            preserve_default=False,
        ),
        migrations.RunPython(set_project_access, migrations.RunPython.noop),
        migrations.AddField(
            model_name="allocation",
            name="team_role",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.PROTECT,
                related_name="+",
                to="team.teamrole",
            ),
        ),
    ]

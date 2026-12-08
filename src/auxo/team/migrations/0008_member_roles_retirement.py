"""Varios roles globales por persona (además del principal) y fecha de retiro de la empresa en la ficha."""

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("team", "0007_align_project_roles"),
    ]

    operations = [
        migrations.AddField(
            model_name="memberfinance",
            name="extra_roles",
            field=models.ManyToManyField(blank=True, related_name="+", to="team.teamrole"),
        ),
        migrations.AddField(
            model_name="employeeprofile",
            name="end_date",
            field=models.DateField(blank=True, null=True),
        ),
    ]

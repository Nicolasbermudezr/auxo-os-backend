"""El rol pasa a definir un margen obligatorio (venta = costo de la persona / (1 - margen)); se quitan la tarifa de
venta del rol y la tarifa de venta propia de la persona. Los roles existentes arrancan con 40 % (editable)."""

from decimal import Decimal

from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("team", "0005_member_margin_default_roles"),
    ]

    operations = [
        migrations.RemoveConstraint(model_name="teamrole", name="team_role_bill_consistent"),
        migrations.RemoveField(model_name="teamrole", name="bill_rate"),
        migrations.RemoveField(model_name="teamrole", name="bill_currency"),
        migrations.AddField(
            model_name="teamrole",
            name="target_margin_pct",
            field=models.DecimalField(decimal_places=2, default=Decimal("40"), max_digits=5),
            preserve_default=False,
        ),
        migrations.AddConstraint(
            model_name="teamrole",
            constraint=models.CheckConstraint(
                condition=models.Q(("target_margin_pct__gt", 0), ("target_margin_pct__lt", 100)),
                name="team_role_margin_range",
            ),
        ),
        migrations.RemoveConstraint(model_name="memberfinance", name="member_finance_bill_consistent"),
        migrations.RemoveConstraint(model_name="memberfinance", name="member_finance_one_price"),
        migrations.RemoveField(model_name="memberfinance", name="bill_rate_override"),
        migrations.RemoveField(model_name="memberfinance", name="bill_override_currency"),
    ]

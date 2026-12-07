# Código corto de cliente (3 a 4 letras) generado del nombre, único por sociedad.
# Los clientes existentes reciben su código aquí, con la misma regla que las altas nuevas.

from collections import defaultdict
from typing import Any

from django.db import migrations, models


def assign_codes(apps: Any, schema_editor: Any) -> None:
    from auxo.delivery.client_codes import generator_for

    Client = apps.get_model("delivery", "Client")
    generators: dict[Any, Any] = defaultdict(lambda: generator_for(()))
    for client in Client.objects.filter(code__isnull=True).order_by("created_at"):
        client.code = generators[client.company_id](client.name)
        client.save(update_fields=["code"])


class Migration(migrations.Migration):

    dependencies = [
        ('delivery', '0002_task_board'),
    ]

    operations = [
        migrations.AddField(
            model_name='client',
            name='code',
            field=models.CharField(max_length=6, null=True),
        ),
        migrations.RunPython(assign_codes, migrations.RunPython.noop),
        migrations.AlterField(
            model_name='client',
            name='code',
            field=models.CharField(max_length=6),
        ),
        migrations.AddConstraint(
            model_name='client',
            constraint=models.UniqueConstraint(fields=('company', 'code'), name='client_code_uniq_per_company'),
        ),
    ]

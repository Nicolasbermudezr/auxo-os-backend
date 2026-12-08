"""Proveedores: gastos de Brex, eventos de su webhook y sincronizaciones."""

import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models

import auxo.core.ids


class Migration(migrations.Migration):
    initial = True

    dependencies = [
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="Vendor",
            fields=[
                ("id", models.UUIDField(default=auxo.core.ids.uuid7, editable=False, primary_key=True, serialize=False)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("version", models.PositiveIntegerField(default=1)),
                ("name", models.CharField(max_length=200)),
                ("key", models.CharField(max_length=200, unique=True)),
                ("is_project_cost", models.BooleanField(default=False)),
                (
                    "updated_by",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
            ],
            options={"ordering": ["name"]},
        ),
        migrations.CreateModel(
            name="VendorExpense",
            fields=[
                ("id", models.UUIDField(default=auxo.core.ids.uuid7, editable=False, primary_key=True, serialize=False)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("brex_id", models.CharField(max_length=100, unique=True)),
                ("memo", models.CharField(blank=True, default="", max_length=300)),
                ("amount", models.DecimalField(decimal_places=2, max_digits=14)),
                ("currency", models.CharField(max_length=3)),
                ("original_amount", models.DecimalField(blank=True, decimal_places=2, max_digits=14, null=True)),
                ("original_currency", models.CharField(blank=True, default="", max_length=3)),
                ("purchased_at", models.DateTimeField()),
                ("brex_status", models.CharField(blank=True, default="", max_length=30)),
                ("counts", models.BooleanField(default=True)),
                (
                    "source",
                    models.CharField(choices=[("SYNC", "Sincronización"), ("WEBHOOK", "Webhook")], max_length=10),
                ),
                (
                    "vendor",
                    models.ForeignKey(
                        on_delete=django.db.models.deletion.PROTECT, related_name="expenses", to="vendors.vendor"
                    ),
                ),
            ],
            options={
                "ordering": ["-purchased_at"],
                "indexes": [models.Index(fields=["purchased_at"], name="vendor_expense_purchased")],
            },
        ),
        migrations.CreateModel(
            name="BrexWebhookEvent",
            fields=[
                ("id", models.UUIDField(default=auxo.core.ids.uuid7, editable=False, primary_key=True, serialize=False)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("webhook_id", models.CharField(max_length=100, unique=True)),
                ("event_type", models.CharField(max_length=60)),
                ("sent_at", models.DateTimeField()),
                (
                    "result",
                    models.CharField(
                        choices=[("PROCESSED", "Procesado"), ("IGNORED", "Ignorado"), ("FAILED", "Falló")],
                        max_length=10,
                    ),
                ),
                ("detail", models.CharField(blank=True, default="", max_length=300)),
                ("expense_brex_id", models.CharField(blank=True, default="", max_length=100)),
                ("payload", models.JSONField()),
            ],
            options={
                "ordering": ["-created_at"],
                "verbose_name": "evento del webhook de Brex",
                "verbose_name_plural": "eventos del webhook de Brex",
            },
        ),
        migrations.CreateModel(
            name="BrexSyncRun",
            fields=[
                ("id", models.UUIDField(default=auxo.core.ids.uuid7, editable=False, primary_key=True, serialize=False)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("since", models.DateTimeField()),
                ("fetched", models.PositiveIntegerField(default=0)),
                ("created", models.PositiveIntegerField(default=0)),
                ("updated", models.PositiveIntegerField(default=0)),
                ("ok", models.BooleanField(default=False)),
                ("detail", models.CharField(blank=True, default="", max_length=300)),
                (
                    "started_by",
                    models.ForeignKey(
                        blank=True,
                        null=True,
                        on_delete=django.db.models.deletion.PROTECT,
                        related_name="+",
                        to=settings.AUTH_USER_MODEL,
                    ),
                ),
            ],
            options={"ordering": ["-created_at"]},
        ),
    ]

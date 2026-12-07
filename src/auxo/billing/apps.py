from django.apps import AppConfig


class BillingConfig(AppConfig):
    name = "auxo.billing"
    label = "billing"
    verbose_name = "Facturación"
    default_auto_field = "django.db.models.BigAutoField"

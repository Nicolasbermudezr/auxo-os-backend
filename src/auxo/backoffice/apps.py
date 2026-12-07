from django.apps import AppConfig


class BackofficeConfig(AppConfig):
    """Admin de Django para CEO y CTO. Todas las escrituras pasan por los servicios de cada módulo."""

    name = "auxo.backoffice"
    label = "backoffice"
    verbose_name = "Administración"
    default_auto_field = "django.db.models.BigAutoField"

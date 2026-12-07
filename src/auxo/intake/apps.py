from django.apps import AppConfig


class IntakeConfig(AppConfig):
    name = "auxo.intake"
    label = "intake"
    verbose_name = "Peticiones de clientes"
    default_auto_field = "django.db.models.BigAutoField"

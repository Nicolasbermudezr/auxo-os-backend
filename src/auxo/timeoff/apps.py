from django.apps import AppConfig


class TimeOffConfig(AppConfig):
    name = "auxo.timeoff"
    label = "timeoff"
    verbose_name = "Permisos fuera del trabajo"
    default_auto_field = "django.db.models.BigAutoField"

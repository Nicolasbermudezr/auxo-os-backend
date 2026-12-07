from django.apps import AppConfig


class TeamConfig(AppConfig):
    name = "auxo.team"
    label = "team"
    verbose_name = "Equipo"
    default_auto_field = "django.db.models.BigAutoField"

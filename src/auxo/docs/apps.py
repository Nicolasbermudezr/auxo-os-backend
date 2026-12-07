from django.apps import AppConfig


class DocsConfig(AppConfig):
    name = "auxo.docs"
    label = "docs"
    verbose_name = "Documentación de proyectos"
    default_auto_field = "django.db.models.BigAutoField"

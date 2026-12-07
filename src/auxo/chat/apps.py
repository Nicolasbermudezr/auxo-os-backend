from django.apps import AppConfig


class ChatConfig(AppConfig):
    name = "auxo.chat"
    label = "chat"
    verbose_name = "Chat de proyectos"
    default_auto_field = "django.db.models.BigAutoField"

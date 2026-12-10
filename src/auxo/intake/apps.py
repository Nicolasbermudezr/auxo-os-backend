from django.apps import AppConfig


class IntakeConfig(AppConfig):
    name = "auxo.intake"
    label = "intake"
    verbose_name = "Peticiones de clientes"
    default_auto_field = "django.db.models.BigAutoField"

    def ready(self) -> None:
        # Congela tipo y horas de las tareas de peticiones estimadas o aprobadas (delivery no importa intake).
        from auxo.delivery import services as delivery
        from auxo.intake import services

        delivery.register_billable_freeze_guard(services.frozen_estimate_reason)

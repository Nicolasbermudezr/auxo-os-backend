from __future__ import annotations

from typing import Any

from django.conf import settings
from django.contrib.auth import logout as auth_logout
from django.http import HttpRequest, HttpResponse, HttpResponseNotAllowed, HttpResponseRedirect
from django.shortcuts import render
from django.urls import reverse
from unfold.sites import UnfoldAdminSite

from auxo.audit import services as audit
from auxo.backoffice.auth import admin_grants, can_use_admin, client_ip
from auxo.identity import password_login

LOGIN_ERRORS = {
    "denied": "Tu cuenta no tiene acceso al admin. Solo el CEO y el CTO (alcance global) pueden entrar.",
    "failed": "No fue posible iniciar sesión. Verifica que tu cuenta esté habilitada en AUXO OS.",
    "not_configured": "El inicio de sesión con Google aún no está configurado (faltan las credenciales OAuth).",
    "locked": "Demasiados intentos fallidos. Espera unos minutos antes de volver a intentarlo.",
}


def environment_callback(request: HttpRequest) -> list[str]:
    return {
        "local": ["Local", "info"],
        "test": ["Pruebas", "info"],
        "staging": ["Staging", "warning"],
    }.get(settings.ENVIRONMENT, ["Producción", "danger"])


class AuxoAdminSite(UnfoldAdminSite):
    site_header = "AUXO OS"
    site_title = "AUXO OS · Admin"
    index_title = "Administración"

    def has_permission(self, request: HttpRequest) -> bool:
        user = request.user
        return bool(user.is_authenticated and user.is_active and can_use_admin(admin_grants(request)))

    def login(self, request: HttpRequest, extra_context: dict[str, Any] | None = None) -> HttpResponse:
        """Sin formulario de contraseña: solo «Entrar con Google»."""
        error = request.GET.get("error", "")
        if request.user.is_authenticated:
            if self.has_permission(request):
                return HttpResponseRedirect(reverse("admin:index"))
            auth_logout(request)  # Perdió el rol o la cuenta dejó de estar activa.
            error = "denied"
        return render(
            request,
            "backoffice/login.html",
            {
                "error": LOGIN_ERRORS.get(error, ""),
                "environment": environment_callback(request)[0],
                "dev_login": settings.ENVIRONMENT == "local",
                "password_login": password_login.enabled(),
            },
        )

    def logout(self, request: HttpRequest, extra_context: dict[str, Any] | None = None) -> HttpResponse:
        if request.method != "POST":
            return HttpResponseNotAllowed(["POST"])
        if request.user.is_authenticated:
            audit.record(
                "identity.admin_logout",
                actor_id=request.user.pk,
                entity_type="user",
                entity_id=request.user.pk,
                ip=client_ip(request),
            )
        auth_logout(request)
        return HttpResponseRedirect(reverse("admin:login"))


site = AuxoAdminSite(name="admin")

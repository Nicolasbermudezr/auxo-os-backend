from django.conf import settings
from django.urls import URLPattern, URLResolver, include, path

from auxo.backoffice import admin as _registrations  # noqa: F401  (registra los paneles en el sitio)
from auxo.backoffice import views as backoffice_views
from auxo.backoffice.sites import site as admin_site
from auxo.core.views import healthz

api_v1 = [
    path("", include("auxo.identity.urls")),
    path("", include("auxo.access.urls")),
    path("", include("auxo.organization.urls")),
    path("", include("auxo.delivery.urls")),
    path("", include("auxo.timeoff.urls")),
    path("", include("auxo.fees.urls")),
    path("", include("auxo.team.urls")),
    path("", include("auxo.billing.urls")),
    path("", include("auxo.chat.urls")),
    path("", include("auxo.docs.urls")),
    path("", include("auxo.intake.urls")),
    path("", include("auxo.vendors.urls")),
]

# Admin para CEO y CTO (login con Google; ver ADR-013). Las rutas de login van antes de las del admin.
admin_urls: list[URLPattern | URLResolver] = [
    path("admin/oidc/start", backoffice_views.oidc_start, name="backoffice-oidc-start"),
    path("admin/oidc/callback", backoffice_views.oidc_callback, name="backoffice-oidc-callback"),
    # TEMPORAL, solo local (ADR-014); la vista responde 404 si AUXO_PASSWORD_LOGIN está apagado.
    path("admin/password-login", backoffice_views.password_login_view, name="backoffice-password-login"),
]
if settings.ENVIRONMENT == "local" and settings.DEBUG:
    admin_urls.append(path("admin/dev-login", backoffice_views.dev_login, name="backoffice-dev-login"))
admin_urls.append(path("admin/", admin_site.urls))

urlpatterns: list[URLPattern | URLResolver] = [
    path("healthz", healthz),
    path("api/v1/", include(api_v1)),
    *admin_urls,
]

if settings.DEBUG:
    from drf_spectacular.views import SpectacularAPIView

    urlpatterns.append(path("api/v1/schema", SpectacularAPIView.as_view(permission_classes=[]), name="schema"))

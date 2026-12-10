"""Inicio de sesión del admin con Google Workspace (y enlace de desarrollo solo en local)."""

from __future__ import annotations

from django.conf import settings
from django.contrib.auth import login as auth_login
from django.http import Http404, HttpRequest, HttpResponse, HttpResponseRedirect
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST

from auxo.access import policy
from auxo.audit import services as audit
from auxo.backoffice.auth import AUTH_TIME_KEY, can_use_admin, client_ip
from auxo.core.errors import ProblemError
from auxo.core.throttling import allow_hit
from auxo.identity import oidc, password_login
from auxo.identity.models import LoginAttempt, User

BINDING_COOKIE = "auxo_admin_oidc_binding"
BINDING_COOKIE_PATH = "/admin/"
BINDING_MAX_AGE = 600


def _to_login(error: str) -> HttpResponseRedirect:
    response = HttpResponseRedirect(f"{reverse('admin:login')}?error={error}")
    response.delete_cookie(BINDING_COOKIE, path=BINDING_COOKIE_PATH, samesite="Lax")
    return response


def _finish_login(request: HttpRequest, user: User, method: str) -> HttpResponse:
    if not can_use_admin(policy.active_grants(user.id)):
        audit.record(
            "identity.admin_login.denied",
            actor_id=user.id,
            entity_type="user",
            entity_id=user.id,
            changes={"method": method},
            ip=client_ip(request),
        )
        return _to_login("denied")
    auth_login(request, user)  # Rota el identificador de sesión (evita fijación de sesión).
    request.session[AUTH_TIME_KEY] = timezone.now().isoformat()
    audit.record(
        "identity.admin_login.succeeded",
        actor_id=user.id,
        entity_type="user",
        entity_id=user.id,
        changes={"method": method},
        ip=client_ip(request),
    )
    return HttpResponseRedirect(reverse("admin:index"))


@require_POST  # Protegido por CSRF: nadie puede iniciar el flujo desde otro sitio.
def oidc_start(request: HttpRequest) -> HttpResponse:
    if not allow_hit("admin_oidc_start", client_ip(request) or "?", limit=20, window=60):
        return _to_login("rate_limited")  # Cada inicio inserta un LoginAttempt: se limita por IP.
    try:
        started = oidc.start_login(LoginAttempt.Purpose.ADMIN)
    except ProblemError:
        return _to_login("not_configured")
    response = HttpResponseRedirect(started.authorization_url)
    # Vincula el intento a este navegador: el callback exige esta cookie (evita login CSRF).
    response.set_cookie(
        BINDING_COOKIE,
        started.binding,
        max_age=BINDING_MAX_AGE,
        path=BINDING_COOKIE_PATH,
        secure=settings.SESSION_COOKIE_SECURE,
        httponly=True,
        samesite="Lax",
    )
    return response


@require_GET
def oidc_callback(request: HttpRequest) -> HttpResponse:
    code = request.GET.get("code", "")
    state = request.GET.get("state", "")
    if not code or not state or len(code) > 2048 or len(state) > 256:
        return _to_login("failed")
    binding = request.COOKIES.get(BINDING_COOKIE)
    try:
        user = oidc.complete_admin_login(code=code, state=state, binding=binding, ip=client_ip(request))
    except ProblemError:
        return _to_login("failed")
    response = _finish_login(request, user, "google")
    response.delete_cookie(BINDING_COOKIE, path=BINDING_COOKIE_PATH, samesite="Lax")
    return response


@require_POST  # Protegido por CSRF.
def password_login_view(request: HttpRequest) -> HttpResponse:
    """TEMPORAL (solo local, ADR-014): correo y contraseña. 404 si AUXO_PASSWORD_LOGIN está apagado."""
    password_login.require_enabled()
    email = str(request.POST.get("email", ""))[:254]
    password = str(request.POST.get("password", ""))[:256]
    if not email or not password:
        return _to_login("failed")
    try:
        user = password_login.authenticate(email=email, password=password, ip=client_ip(request), purpose="admin")
    except password_login.TooManyAttempts:
        return _to_login("locked")
    except ProblemError:
        return _to_login("failed")
    return _finish_login(request, user, "password")


@require_GET
def dev_login(request: HttpRequest) -> HttpResponse:
    """SOLO LOCAL. Enlace de un solo uso (5 min) emitido por `manage.py admin_dev_link`.

    La ruta ni siquiera se registra fuera de AUXO_ENV=local; esta comprobación es una segunda barrera.
    """
    if settings.ENVIRONMENT != "local" or not settings.DEBUG:
        raise Http404()
    token = request.GET.get("token", "")
    if not token or len(token) > 256:
        return _to_login("failed")
    try:
        attempt = oidc.consume_attempt(token, LoginAttempt.Purpose.ADMIN_DEV)
    except oidc.LoginFailed as failure:
        audit.record("identity.admin_login.failed", actor_id=None, changes={"reason": failure.reason})
        return _to_login("failed")
    user = User.objects.filter(id=attempt.code_verifier, status=User.Status.ACTIVE).first()
    if user is None:
        return _to_login("failed")
    return _finish_login(request, user, "local_dev_link")

"""Configuración de AUXO OS (backend).

Toda la configuración sensible llega por variables de entorno, inyectadas en producción
desde AWS Secrets Manager. Los valores por defecto son seguros: DEBUG desactivado y
ninguna credencial embebida.
"""

from __future__ import annotations

import os
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any

from django.core.exceptions import ImproperlyConfigured

from auxo.core.config_checks import require_brex_webhook_secret

BASE_DIR = Path(__file__).resolve().parent.parent


def env(name: str, default: str | None = None, *, required: bool = False) -> str:
    value = os.environ.get(name, default)
    if required and not value:
        raise ImproperlyConfigured(f"Falta la variable de entorno obligatoria {name}")
    return value or ""


_TRUE = {"1", "true", "yes", "on"}
_FALSE = {"0", "false", "no", "off"}


def env_bool(name: str, default: bool = False) -> bool:
    """Booleano estricto: un valor no reconocido (p. ej. "ture") detiene el arranque en lugar de leerse como False."""
    raw = os.environ.get(name)
    if raw is None or not raw.strip():
        return default
    value = raw.strip().lower()
    if value in _TRUE:
        return True
    if value in _FALSE:
        return False
    raise ImproperlyConfigured(f"{name} debe ser uno de {sorted(_TRUE | _FALSE)}; se recibió {raw!r}")


def env_list(name: str, default: str = "") -> list[str]:
    return [item.strip() for item in os.environ.get(name, default).split(",") if item.strip()]


# Conjunto cerrado: un valor mal escrito ("prod", "Production", "stage") detiene el arranque. Antes se aceptaba
# cualquier texto y las guardas de staging/producción, escritas como lista negra, quedaban desactivadas.
ENVIRONMENTS = frozenset({"local", "test", "staging", "production"})
ENVIRONMENT = env("AUXO_ENV", "production")
if ENVIRONMENT not in ENVIRONMENTS:
    raise ImproperlyConfigured(f"AUXO_ENV debe ser uno de {sorted(ENVIRONMENTS)}; se recibió {ENVIRONMENT!r}")
# Lista blanca: todo lo que no sea desarrollo local o pruebas recibe las protecciones de un despliegue real.
IS_DEPLOYED = ENVIRONMENT not in {"local", "test"}
DEBUG = env_bool("DJANGO_DEBUG", False)
if DEBUG and IS_DEPLOYED:
    raise ImproperlyConfigured("DEBUG no puede activarse en staging ni en producción")

SECRET_KEY = env("DJANGO_SECRET_KEY", required=True)
ALLOWED_HOSTS = env_list("DJANGO_ALLOWED_HOSTS", "localhost,127.0.0.1")

INSTALLED_APPS = [
    "unfold",  # Tema del admin; debe ir antes de django.contrib.admin
    "django.contrib.admin.apps.SimpleAdminConfig",  # Sin autodiscover: solo se registra lo de auxo.backoffice
    "django.contrib.contenttypes",
    "django.contrib.auth",
    "django.contrib.sessions",  # Solo para el admin (la plataforma usa sus propias sesiones)
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "rest_framework",
    "rest_framework_simplejwt.token_blacklist",  # Registro de refresh emitidos/rotados (ADR-016)
    "drf_spectacular",
    "constance",  # Variables editables en vivo (ver CONSTANCE_CONFIG)
    "auxo.core",
    "auxo.organization",
    "auxo.identity",
    "auxo.access",
    "auxo.audit",
    "auxo.events",
    "auxo.delivery",
    "auxo.timeoff",
    "auxo.fees",
    "auxo.team",
    "auxo.billing",
    "auxo.chat",
    "auxo.docs",
    "auxo.intake",
    "auxo.vendors",
    "auxo.backoffice",
]

MIDDLEWARE = [
    "auxo.core.middleware.RequestIdMiddleware",
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    # Las vistas DRF están exentas de CSRF (no usan cookies); el admin sí lo necesita.
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "auxo.config.urls"
WSGI_APPLICATION = "auxo.config.wsgi.application"
AUTH_USER_MODEL = "identity.User"
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"

# Sin autenticación por contraseña en ninguna parte: el admin entra solo con Google Workspace.
AUTHENTICATION_BACKENDS = ["auxo.backoffice.auth.AuxoAdminBackend"]

TEMPLATES: list[dict[str, Any]] = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
            ]
        },
    }
]

# --- Admin (backoffice): sesión propia, limitada a /admin/, 8 h máximo y cerrada al cerrar el navegador.
_SECURE_COOKIES = IS_DEPLOYED
SESSION_COOKIE_NAME = "auxo_admin_session"
SESSION_COOKIE_PATH = "/admin/"
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SECURE = _SECURE_COOKIES
SESSION_COOKIE_SAMESITE = "Lax"
SESSION_COOKIE_AGE = 8 * 60 * 60
SESSION_EXPIRE_AT_BROWSER_CLOSE = True
CSRF_COOKIE_NAME = "auxo_admin_csrf"
CSRF_COOKIE_PATH = "/admin/"
CSRF_COOKIE_HTTPONLY = True
CSRF_COOKIE_SECURE = _SECURE_COOKIES
CSRF_COOKIE_SAMESITE = "Lax"
CSRF_TRUSTED_ORIGINS = env_list("DJANGO_CSRF_TRUSTED_ORIGINS")
MESSAGE_STORAGE = "django.contrib.messages.storage.session.SessionStorage"
LOGIN_URL = "/admin/login/"

STATIC_URL = "/admin-static/"
STATIC_ROOT = BASE_DIR.parent.parent / "staticfiles"
STORAGES: dict[str, dict[str, Any]] = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    "staticfiles": {"BACKEND": "whitenoise.storage.CompressedManifestStaticFilesStorage"},
}

UNFOLD: dict[str, Any] = {
    "SITE_TITLE": "AUXO OS · Admin",
    "SITE_HEADER": "AUXO OS",
    "SITE_SUBHEADER": "Administración (CEO y CTO)",
    "SITE_SYMBOL": "hub",
    "SHOW_HISTORY": True,
    "SHOW_VIEW_ON_SITE": False,
    "ENVIRONMENT": "auxo.backoffice.sites.environment_callback",
}

DATABASES: dict[str, dict[str, Any]] = {
    "default": {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": env("DB_NAME", "auxo"),
        "USER": env("DB_USER", "auxo_app"),
        "PASSWORD": env("DB_PASSWORD", required=True),
        "HOST": env("DB_HOST", "localhost"),
        "PORT": env("DB_PORT", "5432"),
        "CONN_MAX_AGE": 60,
        "CONN_HEALTH_CHECKS": True,
        "ATOMIC_REQUESTS": False,  # Las transacciones se declaran explícitamente en los servicios.
        "OPTIONS": {
            "sslmode": env("DB_SSLMODE", "verify-full"),
            **({"sslrootcert": env("DB_SSLROOTCERT")} if env("DB_SSLROOTCERT") else {}),
        },
    }
}

if IS_DEPLOYED and DATABASES["default"]["OPTIONS"]["sslmode"] != "verify-full":
    raise ImproperlyConfigured("En staging y producción la conexión a PostgreSQL exige sslmode=verify-full")

LANGUAGE_CODE = "es"
TIME_ZONE = "UTC"
USE_I18N = True
USE_TZ = True

# --- Seguridad HTTP (el api es interno, pero se aplican igualmente: defensa en profundidad)
SECURE_CONTENT_TYPE_NOSNIFF = True
# "same-origin" y no "no-referrer": con no-referrer el navegador envía `Origin: null` en los POST
# y la verificación CSRF de Django rechaza el login del admin. Hacia otros orígenes no se envía nada.
SECURE_REFERRER_POLICY = "same-origin"
X_FRAME_OPTIONS = "DENY"
SECURE_PROXY_SSL_HEADER = None
DATA_UPLOAD_MAX_MEMORY_SIZE = 1024 * 1024  # 1 MB

# --- DRF: denegar por defecto
REST_FRAMEWORK = {
    "DEFAULT_AUTHENTICATION_CLASSES": ["auxo.identity.authentication.BffJwtAuthentication"],
    "DEFAULT_PERMISSION_CLASSES": ["auxo.access.permissions.DenyAll"],
    "DEFAULT_RENDERER_CLASSES": ["rest_framework.renderers.JSONRenderer"],
    "DEFAULT_PARSER_CLASSES": ["rest_framework.parsers.JSONParser"],
    "DEFAULT_SCHEMA_CLASS": "drf_spectacular.openapi.AutoSchema",
    "EXCEPTION_HANDLER": "auxo.core.errors.problem_exception_handler",
    "UNAUTHENTICATED_USER": None,
    "DEFAULT_PAGINATION_CLASS": "auxo.core.pagination.DefaultCursorPagination",
    "PAGE_SIZE": 50,
    # Límites por usuario autenticado (la API solo ve la IP del BFF). Las vistas sin sesión y las del chat en vivo
    # declaran sus propias clases. Los contadores viven en `CACHES`: en producción debe ser una caché compartida.
    "DEFAULT_THROTTLE_CLASSES": ["auxo.core.throttling.UserThrottle"],
    "DEFAULT_THROTTLE_RATES": {
        "user": "1200/min",
        "chat_changes": "40/min",
        "chat_search": "30/min",
        "oidc_start": "20/min",
        "brex_webhook": "120/min",
    },
}
# Long-polls del chat simultáneos por usuario: cada uno ocupa una conexión PostgreSQL hasta 25 s.
AUXO_CHAT_MAX_CONCURRENT_POLLS = 3

SPECTACULAR_SETTINGS = {
    "TITLE": "AUXO OS API",
    "VERSION": "0.1.0",
    "SERVE_INCLUDE_SCHEMA": False,
}

# --- TEMPORAL: login con correo y contraseña (solo local mientras no hay credenciales de Google; ADR-014).
# Desactivado por defecto. La api se niega a arrancar si se activa fuera de local/test.
AUXO_PASSWORD_LOGIN = env_bool("AUXO_PASSWORD_LOGIN", False)
if AUXO_PASSWORD_LOGIN and IS_DEPLOYED:
    raise ImproperlyConfigured("AUXO_PASSWORD_LOGIN solo puede activarse en desarrollo local")
AUXO_PASSWORD_LOCKOUT = {"MAX_FAILURES": 5, "WINDOW_SECONDS": 15 * 60}
AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator", "OPTIONS": {"min_length": 12}},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]

# --- Identidad (Google Workspace OIDC)
AUXO_OIDC: dict[str, Any] = {
    "CLIENT_ID": env("GOOGLE_OIDC_CLIENT_ID"),
    "CLIENT_SECRET": env("GOOGLE_OIDC_CLIENT_SECRET"),
    "REDIRECT_URI": env("GOOGLE_OIDC_REDIRECT_URI"),
    # Callback del admin (otra URI registrada en la misma credencial OAuth de Google).
    "ADMIN_REDIRECT_URI": env("GOOGLE_OIDC_ADMIN_REDIRECT_URI"),
    "ALLOWED_DOMAINS": env_list("AUXO_ALLOWED_DOMAINS", "auxo.co"),
    "AUTHORIZATION_ENDPOINT": "https://accounts.google.com/o/oauth2/v2/auth",
    "TOKEN_ENDPOINT": "https://oauth2.googleapis.com/token",  # nosec B105  -- URL pública, no es un secreto
    "JWKS_URI": "https://www.googleapis.com/oauth2/v3/certs",
    "ISSUERS": ["https://accounts.google.com", "accounts.google.com"],
    "LOGIN_ATTEMPT_TTL": timedelta(minutes=10),
    "HTTP_TIMEOUT_SECONDS": 10,
}

# --- Tokens de usuario (ADR-016): access JWT corto + refresh rotativo, ambos en cookies HttpOnly del BFF.
AUXO_AUTH: dict[str, Any] = {
    "ACCESS_LIFETIME": timedelta(minutes=5),
    "IDLE_TIMEOUT": timedelta(hours=8),  # Vida de cada refresh; se renueva al rotarlo.
    "ABSOLUTE_TIMEOUT": timedelta(days=7),  # Tope de la sesión desde el login, aunque se siga rotando.
    "PRIVILEGED_ABSOLUTE_TIMEOUT": timedelta(hours=24),
    "REAUTH_MAX_AGE": timedelta(minutes=15),
    # Reutilizar un refresh ya rotado dentro de este margen se trata como peticiones simultáneas del
    # mismo navegador; fuera de él, como robo (se revocan todos los tokens del usuario).
    "REFRESH_REUSE_GRACE": timedelta(seconds=30),
}

_JWT_PRIVATE_KEY_PEM = env("AUXO_JWT_PRIVATE_KEY_PEM").replace("\\n", "\n")
_JWT_PUBLIC_KEY_PEM = env("AUXO_JWT_PUBLIC_KEY_PEM").replace("\\n", "\n")
# En "test" (pruebas y collectstatic del Dockerfile) no se exigen: settings_test genera un par efímero.
if not (_JWT_PRIVATE_KEY_PEM and _JWT_PUBLIC_KEY_PEM) and ENVIRONMENT != "test":
    raise ImproperlyConfigured("Faltan AUXO_JWT_PRIVATE_KEY_PEM / AUXO_JWT_PUBLIC_KEY_PEM (ver scripts/dev-setup.sh)")

SIMPLE_JWT: dict[str, Any] = {
    # Clave asimétrica propia (no la SECRET_KEY de Django ni la de la aserción de servicio).
    "ALGORITHM": "ES256",
    "SIGNING_KEY": _JWT_PRIVATE_KEY_PEM,
    "VERIFYING_KEY": _JWT_PUBLIC_KEY_PEM,
    "ISSUER": "auxo-api",
    "AUDIENCE": "auxo-web",
    "LEEWAY": 30,
    "ACCESS_TOKEN_LIFETIME": AUXO_AUTH["ACCESS_LIFETIME"],
    "REFRESH_TOKEN_LIFETIME": AUXO_AUTH["IDLE_TIMEOUT"],
    # La rotación y la detección de reutilización las hace auxo.identity.tokens, no las vistas de simplejwt.
    "ROTATE_REFRESH_TOKENS": True,
    "BLACKLIST_AFTER_ROTATION": True,
    "UPDATE_LAST_LOGIN": False,
    "AUTH_HEADER_TYPES": ("Bearer",),
    "USER_ID_FIELD": "id",
    "USER_ID_CLAIM": "sub",
    "CHECK_USER_IS_ACTIVE": True,  # Suspender o desactivar corta el acceso en la siguiente petición.
    "USER_AUTHENTICATION_RULE": "auxo.identity.tokens.user_can_authenticate",
}

# Aserción de servicio web → api (JWT ES256; en producción firmado por AWS KMS)
AUXO_SERVICE_ASSERTION: dict[str, Any] = {
    "HEADER": "HTTP_X_AUXO_SERVICE_ASSERTION",
    "PUBLIC_KEY_PEM": env("AUXO_SERVICE_PUBLIC_KEY_PEM").replace("\\n", "\n"),
    "ISSUER": "auxo-web",
    "AUDIENCE": "auxo-api",
    "ALGORITHMS": ["ES256"],
    "LEEWAY_SECONDS": 30,
}
if not AUXO_SERVICE_ASSERTION["PUBLIC_KEY_PEM"] and ENVIRONMENT != "test":
    raise ImproperlyConfigured("Falta AUXO_SERVICE_PUBLIC_KEY_PEM")

# --- Evidencias de reposición de horas (archivos privados; nunca se sirven por URL pública).
# Local/Docker: disco (volumen `evidence`). Antes de producción: bucket S3 privado con cifrado KMS (ADR-015).
AUXO_EVIDENCE_ROOT = env("AUXO_EVIDENCE_ROOT", str(BASE_DIR.parent.parent / "var" / "evidence"))
AUXO_EVIDENCE_MAX_BYTES = 5 * 1024 * 1024

# --- QuickBooks Online (facturación de AUXO LLC). Credenciales SOLO del backend:
# - Local: archivo .env.quickbooks (lo carga únicamente el contenedor `api`; la web no lo ve).
# - Producción: AWS Secrets Manager inyectado solo en la tarea del api.
# Sin QBO_CLIENT_ID / QBO_CLIENT_SECRET / QBO_REDIRECT_URI / QBO_TOKEN_ENCRYPTION_KEY la integración queda
# apagada (el api responde 503 «QuickBooks no configurado»); el resto de Facturación funciona igual.
_QBO_ENVIRONMENT = env("QBO_ENVIRONMENT", "sandbox")
if _QBO_ENVIRONMENT not in {"sandbox", "production"}:
    raise ImproperlyConfigured("QBO_ENVIRONMENT debe ser 'sandbox' o 'production'")
if _QBO_ENVIRONMENT == "sandbox" and ENVIRONMENT == "production" and env("QBO_CLIENT_ID"):
    raise ImproperlyConfigured("En producción QuickBooks debe usar QBO_ENVIRONMENT=production")
AUXO_QUICKBOOKS: dict[str, Any] = {
    "CLIENT_ID": env("QBO_CLIENT_ID"),
    "CLIENT_SECRET": env("QBO_CLIENT_SECRET"),
    # Debe coincidir exactamente con la registrada en Intuit (Keys & OAuth). Ruta de la web que reenvía al api.
    "REDIRECT_URI": env("QBO_REDIRECT_URI"),
    # 32 bytes en base64 que cifran los tokens guardados (ver .env.quickbooks.example para generarla).
    "TOKEN_ENCRYPTION_KEY": env("QBO_TOKEN_ENCRYPTION_KEY"),
    "ENVIRONMENT": _QBO_ENVIRONMENT,
    # Producto o servicio de QuickBooks con que se facturan las líneas (debe existir allí con este nombre).
    "SERVICE_ITEM_NAME": env("QBO_SERVICE_ITEM_NAME", "Services"),
    "AUTHORIZATION_ENDPOINT": "https://appcenter.intuit.com/connect/oauth2",
    "TOKEN_ENDPOINT": "https://oauth.platform.intuit.com/oauth2/v1/tokens/bearer",  # nosec B105  -- URL pública
    "REVOKE_ENDPOINT": "https://developer.api.intuit.com/v2/oauth2/tokens/revoke",
    "API_BASE": (
        "https://quickbooks.api.intuit.com/v3"
        if _QBO_ENVIRONMENT == "production"
        else "https://sandbox-quickbooks.api.intuit.com/v3"
    ),
    "SCOPE": "com.intuit.quickbooks.accounting",
    "MINOR_VERSION": "75",
    "AUTH_ATTEMPT_TTL": timedelta(minutes=10),
    "HTTP_TIMEOUT": (5, 20),  # (conexión, lectura) en segundos
}

# --- Variables editables en vivo (django-constance, guardadas en la base). Se cambian desde la web (solo el CEO);
# el valor de aquí es solo el inicial. Leer siempre con `constance.config.<NOMBRE>`.
CONSTANCE_BACKEND = "constance.backends.database.DatabaseBackend"
CONSTANCE_CONFIG: dict[str, tuple[Any, str, type]] = {
    "DEFAULT_ROLE_MARGIN_PCT": (
        Decimal("40"),
        "Margen por defecto (%) sobre la venta de los roles que no tienen uno propio. Mayor que 0 y hasta 95.",
        Decimal,
    ),
}

# --- Brex (gastos de proveedores). Credenciales SOLO del backend (.env.brex / gestor de secretos).
# Sin BREX_API_TOKEN la integración queda apagada (503 «Brex no configurado»). El secreto del webhook es obligatorio en
# staging/producción si Brex está activo; en local sin él se pide a Brex con el token (GET /v1/webhooks/secrets).
# Durante una rotación pueden ir dos, separados por espacio. Ver .env.brex.example.
AUXO_BREX: dict[str, Any] = {
    "API_TOKEN": env("BREX_API_TOKEN"),
    "WEBHOOK_SECRETS": [s for s in env("BREX_WEBHOOK_SECRET").replace(",", " ").split() if s],
    "API_BASE": env("BREX_API_BASE", "https://api.brex.com"),
    "HTTP_TIMEOUT": (5, 30),  # (conexión, lectura) en segundos
    # Antigüedad máxima del `Webhook-Timestamp` (evita reenvíos de un mensaje capturado).
    "WEBHOOK_TOLERANCE_SECONDS": 300,
    # Mínimo entre dos consultas a Brex de los secretos por firma inválida (evita salidas de red por spam).
    "SECRETS_REFRESH_COOLDOWN_SECONDS": 60,
}
require_brex_webhook_secret(
    environment=ENVIRONMENT, api_token=AUXO_BREX["API_TOKEN"], webhook_secrets=AUXO_BREX["WEBHOOK_SECRETS"]
)

# --- Google Drive (Documentación de proyectos). Credenciales SOLO del backend (.env.google / gestor de secretos).
# Cada persona autoriza su propia cuenta de Google Workspace con el permiso mínimo `drive.file`: AUXO solo ve
# los archivos que crea o que la persona elige con el selector de Google. Sin estas variables la integración
# queda apagada (503 «Google Drive no configurado»); las páginas de documentación funcionan igual.
AUXO_GOOGLE_DRIVE: dict[str, Any] = {
    # Puede ser la misma credencial OAuth del login con Google (otra URI de redirección registrada).
    "CLIENT_ID": env("GOOGLE_DRIVE_CLIENT_ID") or env("GOOGLE_OIDC_CLIENT_ID"),
    "CLIENT_SECRET": env("GOOGLE_DRIVE_CLIENT_SECRET") or env("GOOGLE_OIDC_CLIENT_SECRET"),
    # Ruta de la web que reenvía al api; debe estar registrada en Google Cloud.
    "REDIRECT_URI": env("GOOGLE_DRIVE_REDIRECT_URI"),
    # 32 bytes en base64 que cifran los tokens guardados (ver .env.google.example).
    "TOKEN_ENCRYPTION_KEY": env("GOOGLE_DRIVE_TOKEN_ENCRYPTION_KEY"),
    # Selector de archivos de Google (Picker): llave de navegador restringida por referer y número de proyecto.
    "PICKER_API_KEY": env("GOOGLE_PICKER_API_KEY"),
    "APP_ID": env("GOOGLE_CLOUD_PROJECT_NUMBER"),
    "ALLOWED_DOMAINS": env_list("AUXO_ALLOWED_DOMAINS", "auxo.co"),
    "SCOPES": ["https://www.googleapis.com/auth/drive.file", "openid", "email"],
    "AUTHORIZATION_ENDPOINT": "https://accounts.google.com/o/oauth2/v2/auth",
    "TOKEN_ENDPOINT": "https://oauth2.googleapis.com/token",  # nosec B105  -- URL pública
    "REVOKE_ENDPOINT": "https://oauth2.googleapis.com/revoke",
    "USERINFO_ENDPOINT": "https://openidconnect.googleapis.com/v1/userinfo",
    "DRIVE_API": "https://www.googleapis.com/drive/v3",
    "UPLOAD_API": "https://www.googleapis.com/upload/drive/v3",
    "AUTH_ATTEMPT_TTL": timedelta(minutes=10),
    "HTTP_TIMEOUT": (5, 20),
    "MAX_EXPORT_BYTES": 2 * 1024 * 1024,
}

# --- Registro estructurado (JSON); nunca registrar secretos ni datos personales
LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "filters": {"request_id": {"()": "auxo.core.logging.RequestIdFilter"}},
    "formatters": {"json": {"()": "auxo.core.logging.JsonFormatter"}},
    "handlers": {"stdout": {"class": "logging.StreamHandler", "formatter": "json", "filters": ["request_id"]}},
    "root": {"handlers": ["stdout"], "level": env("LOG_LEVEL", "INFO")},
    "loggers": {"django.request": {"level": "WARNING"}},
}

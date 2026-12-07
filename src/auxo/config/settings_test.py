"""Configuración de pruebas: sin secretos reales, valores deterministas y servicios externos simulados."""

import os

os.environ["AUXO_ENV"] = "test"
os.environ["DJANGO_DEBUG"] = "false"
os.environ.setdefault("DJANGO_SECRET_KEY", "test-only-not-secret")
os.environ.setdefault("DB_PASSWORD", os.environ.get("DB_PASSWORD", "test"))
os.environ.setdefault("DB_SSLMODE", "disable")
os.environ["AUXO_SERVICE_PUBLIC_KEY_PEM"] = ""  # Las pruebas generan su propio par de claves.
os.environ["GOOGLE_OIDC_CLIENT_ID"] = "test-client.apps.googleusercontent.com"
os.environ["GOOGLE_OIDC_CLIENT_SECRET"] = "test-secret"  # noqa: S105 (valor ficticio de pruebas)
os.environ["GOOGLE_OIDC_REDIRECT_URI"] = "http://localhost:3000/auth/callback"
os.environ["GOOGLE_OIDC_ADMIN_REDIRECT_URI"] = "http://localhost:8000/admin/oidc/callback"
os.environ["AUXO_ALLOWED_DOMAINS"] = "auxo.co"


def _test_jwt_keys() -> tuple[str, str]:
    """Par de claves EC P-256 efímero para firmar los JWT de usuario en las pruebas."""
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec

    key = ec.generate_private_key(ec.SECP256R1())
    private = key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    ).decode()
    public = (
        key.public_key()
        .public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
        .decode()
    )
    return private, public


os.environ["AUXO_JWT_PRIVATE_KEY_PEM"], os.environ["AUXO_JWT_PUBLIC_KEY_PEM"] = _test_jwt_keys()

from auxo.config.settings import *  # noqa: E402, F403

# Las pruebas no ejecutan collectstatic.
STORAGES["staticfiles"] = {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"}  # noqa: F405

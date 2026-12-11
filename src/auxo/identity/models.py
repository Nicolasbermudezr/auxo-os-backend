from __future__ import annotations

from typing import Any, ClassVar

from django.contrib.auth.base_user import AbstractBaseUser, BaseUserManager
from django.db import models
from django.db.models.functions import Lower

from auxo.core.models import TimestampedModel


class UserManager(BaseUserManager["User"]):
    def create_user(self, email: str, full_name: str = "", **extra: Any) -> User:
        user = self.model(email=self.normalize_email(email).lower(), full_name=full_name, **extra)
        user.set_unusable_password()  # Nunca hay contraseñas locales: solo Google Workspace.
        user.save(using=self._db)
        return user


class User(AbstractBaseUser, TimestampedModel):
    """Usuario de AUXO OS. Existe solo si fue dado de alta explícitamente (tener @auxo.co no basta)."""

    class Status(models.TextChoices):
        INVITED = "INVITED", "Invitado"
        ACTIVE = "ACTIVE", "Activo"
        SUSPENDED = "SUSPENDED", "Suspendido"
        DEACTIVATED = "DEACTIVATED", "Desactivado"

    email = models.EmailField(max_length=254, unique=True)  # Siempre en minúsculas; además índice único sin mayúsculas.
    full_name = models.CharField(max_length=200, blank=True)
    status = models.CharField(max_length=12, choices=Status.choices, default=Status.INVITED)
    invited_by = models.ForeignKey("self", on_delete=models.PROTECT, null=True, blank=True, related_name="+")

    objects: ClassVar[UserManager] = UserManager()

    USERNAME_FIELD = "email"
    EMAIL_FIELD = "email"
    REQUIRED_FIELDS: ClassVar[list[str]] = []

    class Meta:
        constraints = [models.UniqueConstraint(Lower("email"), name="user_email_uniq_ci")]

    @property
    def is_active(self) -> bool:  # type: ignore[override]
        return self.status == self.Status.ACTIVE

    @property
    def display_name(self) -> str:
        """Cómo se muestra a la persona en toda la plataforma: su nombre o, si aún no lo tiene, su correo."""
        return str(self.full_name or self.email)

    def __str__(self) -> str:
        return self.display_name

    # Usados por el admin para mostrar al usuario. Los permisos NO vienen de aquí sino de access.policy.
    def get_full_name(self) -> str:
        return self.display_name

    def get_short_name(self) -> str:
        return self.display_name.split(" ")[0]

    def has_perm(self, perm: str, obj: object = None) -> bool:
        return False  # Denegar por defecto; el admin decide con access.policy.

    def has_module_perms(self, app_label: str) -> bool:
        return False


class ExternalIdentity(TimestampedModel):
    """Vínculo estable con el proveedor de identidad: (proveedor, `sub`), no el correo."""

    user = models.ForeignKey(User, on_delete=models.PROTECT, related_name="identities")
    provider = models.CharField(max_length=32)
    subject = models.CharField(max_length=255)
    hosted_domain = models.CharField(max_length=255)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["provider", "subject"], name="identity_provider_subject_uniq"),
            models.UniqueConstraint(fields=["user", "provider"], name="identity_user_provider_uniq"),
        ]


class LoginAttempt(TimestampedModel):
    """Estado de un inicio de sesión OIDC en curso (state, nonce, PKCE). De un solo uso."""

    class Purpose(models.TextChoices):
        APP = "APP", "Plataforma"
        ADMIN = "ADMIN", "Admin"
        ADMIN_DEV = "ADMIN_DEV", "Admin (enlace local de desarrollo)"

    purpose = models.CharField(max_length=10, choices=Purpose.choices, default=Purpose.APP)
    state_hash = models.CharField(max_length=64, unique=True)
    nonce = models.CharField(max_length=128)
    code_verifier = models.CharField(max_length=128)
    # Hash del secreto que solo conoce el navegador que inició el login (vacío: enlace local de desarrollo).
    binding_hash = models.CharField(max_length=64, blank=True, default="")
    # Reautenticación: se exige `auth_time` real en el ID token.
    reauth = models.BooleanField(default=False)
    expires_at = models.DateTimeField()
    consumed_at = models.DateTimeField(null=True, blank=True)


class Session(TimestampedModel):
    """OBSOLETO (ADR-016): sesiones opacas anteriores a los tokens JWT. Ya no se crean ni se consultan.

    Se conserva la tabla como historial; se eliminará en una migración posterior.
    """

    user = models.ForeignKey(User, on_delete=models.PROTECT, related_name="sessions")
    token_hash = models.CharField(max_length=64, unique=True)
    auth_time = models.DateTimeField()
    last_seen_at = models.DateTimeField()
    idle_expires_at = models.DateTimeField()
    absolute_expires_at = models.DateTimeField()
    revoked_at = models.DateTimeField(null=True, blank=True)
    revoked_reason = models.CharField(max_length=32, blank=True)
    user_agent = models.CharField(max_length=256, blank=True)

    class Meta:
        indexes = [
            models.Index(fields=["user"], condition=models.Q(revoked_at__isnull=True), name="session_user_active_idx")
        ]

"""Paneles del admin para CEO y CTO.

Todo lo que se guarda aquí pasa por los servicios de cada módulo: mismas reglas, auditoría y eventos que la
plataforma. La auditoría y los eventos son solo de consulta (la base de datos impide modificar la auditoría).
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

from django import forms
from django.contrib import admin
from django.db.models import Count, Q, QuerySet
from django.http import HttpRequest
from django.utils import timezone
from unfold.admin import TabularInline
from unfold.widgets import UnfoldAdminSelectWidget, UnfoldAdminTextInputWidget

from auxo.access import services as access_services
from auxo.access.models import RoleAssignment
from auxo.access.roles import Perm, Role, ScopeType
from auxo.audit import services as audit
from auxo.audit.models import AuditEvent
from auxo.backoffice.auth import client_ip, require_recent_auth
from auxo.backoffice.base import (
    AuxoModelAdmin,
    ReadOnlyInline,
    VersionedForm,
    adopt,
    allowed,
    changes_from,
)
from auxo.backoffice.sites import site
from auxo.core.errors import ProblemError
from auxo.delivery import services as delivery
from auxo.delivery.models import Client, Feature, FeatureStatusChange, Project, Task
from auxo.events.models import OutboxEvent
from auxo.identity import services as identity_services
from auxo.identity.models import Session, User
from auxo.organization.models import Company, Department
from auxo.vendors.models import BrexSyncRun, BrexWebhookEvent


def _rule_error(detail: str) -> ProblemError:
    return ProblemError("validation-error", "Datos inválidos", 400, detail)


def _active_users() -> QuerySet[User]:
    return User.objects.filter(status=User.Status.ACTIVE).order_by("full_name", "email")


# =============================================================================================
# Organización
# =============================================================================================


class DepartmentInline(TabularInline):
    model = Department
    fk_name = "company"
    fields = ["name", "parent"]
    extra = 0
    can_delete = False

    def has_view_permission(self, request: HttpRequest, obj: Any = None) -> bool:
        return allowed(request, Perm.COMPANY_VIEW)

    def has_add_permission(self, request: HttpRequest, obj: Any = None) -> bool:
        return allowed(request, Perm.COMPANY_MANAGE)

    def has_change_permission(self, request: HttpRequest, obj: Any = None) -> bool:
        return allowed(request, Perm.COMPANY_MANAGE)

    def has_delete_permission(self, request: HttpRequest, obj: Any = None) -> bool:
        return False


class CompanyClientInline(ReadOnlyInline):
    model = Client
    view_perm = Perm.CLIENT_VIEW
    fields = ["name", "tax_id", "status"]
    readonly_fields = fields
    verbose_name_plural = "Clientes"


@admin.register(Company, site=site)
class CompanyAdmin(AuxoModelAdmin):
    view_perm = Perm.COMPANY_VIEW
    change_perm = Perm.COMPANY_MANAGE  # Solo CEO. Las sociedades se crean con `bootstrap`.
    list_display = ["short_name", "legal_name", "country", "default_currency", "timezone", "is_active"]
    fields = ["legal_name", "short_name", "country", "default_currency", "timezone", "is_active"]
    readonly_fields = ["country", "default_currency"]
    inlines = [DepartmentInline, CompanyClientInline]

    def save_model(self, request: HttpRequest, obj: Company, form: Any, change: bool) -> None:
        obj.save()
        audit.record(
            "organization.company.updated",
            actor_id=request.user.pk,
            entity_type="company",
            entity_id=obj.id,
            company_id=obj.id,
            changes=changes_from(form),
            ip=client_ip(request),
        )

    def save_formset(self, request: HttpRequest, form: Any, formset: Any, change: bool) -> None:
        instances = formset.save()
        for dept in instances:
            audit.record(
                "organization.department.saved",
                actor_id=request.user.pk,
                entity_type="department",
                entity_id=dept.id,
                company_id=dept.company_id,
                changes={"name": dept.name},
                ip=client_ip(request),
            )


# =============================================================================================
# Usuarios y roles
# =============================================================================================


class RoleAssignmentForm(forms.ModelForm):  # type: ignore[type-arg]
    scope_id = forms.TypedChoiceField(
        label="Sociedad o proyecto",
        required=False,
        coerce=UUID,
        empty_value=None,
        widget=UnfoldAdminSelectWidget,
        help_text="Vacío para alcance global.",
    )

    class Meta:
        model = RoleAssignment
        fields = ["role", "scope_type", "scope_id", "valid_until"]

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        companies = [(str(c.id), f"Sociedad · {c.short_name}") for c in Company.objects.order_by("short_name")]
        projects = [(str(p.id), f"Proyecto · {p.code} — {p.name}") for p in Project.objects.order_by("code")]
        scope_field = self.fields["scope_id"]
        if not isinstance(scope_field, forms.TypedChoiceField):
            raise TypeError("scope_id debe ser un TypedChoiceField")
        scope_field.choices = [("", "— Global —"), *companies, *projects]


class RoleAssignmentInline(TabularInline):
    """Agregar una fila = otorgar rol. Marcar «eliminar» = revocar. Ambos por access.services."""

    model = RoleAssignment
    form = RoleAssignmentForm
    fk_name = "user"
    fields = ["role", "scope_type", "scope_id", "valid_until", "granted_by", "created_at"]
    readonly_fields = ["granted_by", "created_at"]
    extra = 0
    verbose_name = "Rol"
    verbose_name_plural = "Roles activos (agregar = otorgar · eliminar = revocar; exige login reciente)"

    def get_queryset(self, request: HttpRequest) -> QuerySet[RoleAssignment]:
        qs: QuerySet[RoleAssignment] = super().get_queryset(request)
        return qs.filter(revoked_at__isnull=True).select_related("granted_by")

    def has_view_permission(self, request: HttpRequest, obj: Any = None) -> bool:
        return allowed(request, Perm.USER_VIEW)

    def has_add_permission(self, request: HttpRequest, obj: Any = None) -> bool:
        return allowed(request, Perm.ROLE_ASSIGN)

    def has_change_permission(self, request: HttpRequest, obj: Any = None) -> bool:
        return False  # Un rol no se edita: se revoca y se otorga de nuevo.

    def has_delete_permission(self, request: HttpRequest, obj: Any = None) -> bool:
        return allowed(request, Perm.ROLE_ASSIGN)


class ActiveSessionInline(ReadOnlyInline):
    model = Session
    view_perm = Perm.AUDIT_VIEW
    fields = ["created_at", "last_seen_at", "absolute_expires_at", "user_agent"]
    readonly_fields = fields
    show_change_link = False
    verbose_name_plural = "Sesiones activas en la plataforma"

    def get_queryset(self, request: HttpRequest) -> QuerySet[Session]:
        qs: QuerySet[Session] = super().get_queryset(request)
        return qs.filter(revoked_at__isnull=True, absolute_expires_at__gt=timezone.now())


class UserForm(forms.ModelForm):  # type: ignore[type-arg]
    status_reason = forms.CharField(
        label="Motivo del cambio de estado",
        required=False,
        max_length=500,
        widget=UnfoldAdminTextInputWidget,
        help_text="Obligatorio si cambias el estado. Queda en la auditoría.",
    )

    class Meta:
        model = User
        fields = ["email", "full_name", "status"]


@admin.register(User, site=site)
class UserAdmin(AuxoModelAdmin):
    form = UserForm
    view_perm = Perm.USER_VIEW
    add_perm = Perm.USER_MANAGE
    change_perm = Perm.USER_MANAGE
    list_display = ["full_name", "email", "status", "roles", "last_login", "created_at"]
    list_filter = ["status"]
    search_fields = ["email", "full_name"]
    ordering = ["full_name", "email"]
    inlines = [RoleAssignmentInline, ActiveSessionInline]

    @admin.display(description="Roles")
    def roles(self, obj: User) -> str:
        active = obj.role_assignments.filter(revoked_at__isnull=True)
        return ", ".join(sorted({a.role for a in active})) or "—"

    def get_fields(self, request: HttpRequest, obj: Any = None) -> list[str]:
        if obj is None:
            return ["email", "full_name"]
        return ["email", "full_name", "status", "status_reason", "invited_by", "last_login", "created_at"]

    def get_readonly_fields(self, request: HttpRequest, obj: Any = None) -> list[str]:
        return [] if obj is None else ["email", "invited_by", "last_login", "created_at"]

    def get_inlines(self, request: HttpRequest, obj: Any) -> list[Any]:
        return [] if obj is None else list(self.inlines)

    def save_model(self, request: HttpRequest, obj: User, form: Any, change: bool) -> None:
        actor = request.user
        ip = client_ip(request)
        if not change:
            created = identity_services.invite_user(
                actor=actor,  # type: ignore[arg-type]
                email=form.cleaned_data["email"],
                full_name=form.cleaned_data.get("full_name", ""),
                ip=ip,
            )
            adopt(obj, created)
            return
        if "status" in form.changed_data:
            reason = (form.cleaned_data.get("status_reason") or "").strip()
            if len(reason) < 3:
                raise _rule_error("Para cambiar el estado escribe el motivo (queda en la auditoría).")
            identity_services.change_status(
                actor=actor,  # type: ignore[arg-type]
                user_id=obj.id,
                new_status=form.cleaned_data["status"],
                reason=reason,
                ip=ip,
            )
        if "full_name" in form.changed_data:
            User.objects.filter(id=obj.id).update(full_name=form.cleaned_data["full_name"].strip())
            audit.record(
                "identity.user.updated",
                actor_id=actor.pk,
                entity_type="user",
                entity_id=obj.id,
                changes={"full_name": form.cleaned_data["full_name"]},
                ip=ip,
            )

    def save_formset(self, request: HttpRequest, form: Any, formset: Any, change: bool) -> None:
        # commit=False: no escribe nada, pero prepara new/changed/deleted_objects para la bitácora del admin.
        pending = formset.save(commit=False)
        if formset.model is not RoleAssignment:
            return  # Los demás inlines de usuario son de consulta.
        new_rows = [row for row in pending if row._state.adding]
        revoked = list(formset.deleted_objects)
        if not new_rows and not revoked:
            return
        require_recent_auth(request)
        actor = request.user
        for assignment in revoked:
            access_services.revoke_role(
                actor=actor,  # type: ignore[arg-type]
                assignment_id=assignment.id,
                ip=client_ip(request),
            )
        for row in new_rows:
            access_services.grant_role(
                actor=actor,  # type: ignore[arg-type]
                target_user_id=form.instance.id,
                role=Role(row.role),
                scope_type=ScopeType(row.scope_type),
                scope_id=row.scope_id,
                valid_until=row.valid_until,
                ip=client_ip(request),
            )


# =============================================================================================
# Clientes, proyectos y funcionalidades
# =============================================================================================


class ClientProjectInline(ReadOnlyInline):
    model = Project
    view_perm = Perm.PROJECT_VIEW
    fields = ["code", "name", "billing_model", "status", "leader"]
    readonly_fields = fields
    verbose_name_plural = "Proyectos"


class ClientForm(VersionedForm):
    class Meta:
        model = Client
        fields = ["company", "name", "tax_id", "status"]


@admin.register(Client, site=site)
class ClientAdmin(AuxoModelAdmin):
    form = ClientForm
    view_perm = Perm.CLIENT_VIEW
    add_perm = Perm.CLIENT_MANAGE
    change_perm = Perm.CLIENT_MANAGE
    list_display = ["name", "company", "tax_id", "status", "active_projects", "created_at"]
    list_filter = ["company", "status"]
    search_fields = ["name", "tax_id"]
    ordering = ["name"]
    inlines = [ClientProjectInline]

    def get_queryset(self, request: HttpRequest) -> QuerySet[Client]:
        qs: QuerySet[Client] = super().get_queryset(request)
        return qs.select_related("company").annotate(
            _active_projects=Count("projects", filter=Q(projects__status=Project.Status.ACTIVE))
        )

    @admin.display(description="Proyectos activos", ordering="_active_projects")
    def active_projects(self, obj: Any) -> int:
        return int(obj._active_projects)

    def get_fields(self, request: HttpRequest, obj: Any = None) -> list[str]:
        if obj is None:
            return ["company", "name", "tax_id"]
        return ["company", "name", "tax_id", "status", "expected_version"]

    def get_readonly_fields(self, request: HttpRequest, obj: Any = None) -> list[str]:
        return [] if obj is None else ["company"]

    def save_model(self, request: HttpRequest, obj: Client, form: Any, change: bool) -> None:
        data = form.cleaned_data
        if not change:
            created = delivery.create_client(
                actor=request.user,  # type: ignore[arg-type]
                company_id=data["company"].id,
                name=data["name"],
                tax_id=data.get("tax_id", ""),
                ip=client_ip(request),
            )
            adopt(obj, created)
            return
        updated = delivery.update_client(
            actor=request.user,  # type: ignore[arg-type]
            client_id=obj.id,
            expected_version=form.version(),
            changes=changes_from(form),
            ip=client_ip(request),
        )
        adopt(obj, updated)


class ProjectFeatureInline(ReadOnlyInline):
    model = Feature
    view_perm = Perm.PROJECT_VIEW
    fields = ["number", "title", "status", "priority", "due_date", "owner"]
    readonly_fields = fields
    ordering = ["number"]
    verbose_name_plural = "Funcionalidades"


class ProjectTaskInline(ReadOnlyInline):
    """Tablero Kanban en modo consulta; las tarjetas se mueven desde la plataforma."""

    model = Task
    view_perm = Perm.PROJECT_VIEW
    fields = ["number", "title", "status", "assignee", "priority", "due_date", "feature"]
    readonly_fields = fields
    ordering = ["status", "position"]
    show_change_link = False
    verbose_name_plural = "Tareas (tablero)"


class ProjectForm(VersionedForm):
    class Meta:
        model = Project
        fields = [
            "company",
            "client",
            "name",
            "code",
            "billing_model",
            "currency",
            "leader",
            "status",
            "start_date",
            "target_end_date",
        ]
        widgets = {"currency": UnfoldAdminSelectWidget(choices=[("USD", "USD"), ("COP", "COP")])}


@admin.register(Project, site=site)
class ProjectAdmin(AuxoModelAdmin):
    form = ProjectForm
    view_perm = Perm.PROJECT_VIEW
    add_perm = Perm.PROJECT_MANAGE
    change_perm = Perm.PROJECT_MANAGE
    list_display = ["code", "name", "client", "company", "billing_model", "leader", "status", "open_features"]
    list_filter = ["company", "status", "billing_model"]
    search_fields = ["code", "name", "client__name"]
    ordering = ["code"]
    inlines = [ProjectFeatureInline, ProjectTaskInline]

    def get_queryset(self, request: HttpRequest) -> QuerySet[Project]:
        qs: QuerySet[Project] = super().get_queryset(request)
        closed = [Feature.Status.CLOSED, Feature.Status.CANCELLED, Feature.Status.CLIENT_REJECTED]
        return qs.select_related("client", "company", "leader").annotate(
            _open_features=Count("features", filter=~Q(features__status__in=closed))
        )

    @admin.display(description="Funcionalidades abiertas", ordering="_open_features")
    def open_features(self, obj: Any) -> int:
        return int(obj._open_features)

    def formfield_for_foreignkey(self, db_field: Any, request: HttpRequest, **kwargs: Any) -> Any:
        if db_field.name == "leader":
            kwargs["queryset"] = _active_users()
        if db_field.name == "client":
            kwargs["queryset"] = Client.objects.filter(status=Client.Status.ACTIVE).order_by("name")
        return super().formfield_for_foreignkey(db_field, request, **kwargs)

    def get_fields(self, request: HttpRequest, obj: Any = None) -> list[str]:
        common = ["name", "billing_model", "leader", "start_date", "target_end_date"]
        if obj is None:
            return ["company", "client", "code", "currency", *common]
        return ["company", "client", "code", "currency", *common, "status", "expected_version"]

    def get_readonly_fields(self, request: HttpRequest, obj: Any = None) -> list[str]:
        return [] if obj is None else ["company", "client", "code", "currency"]

    def save_model(self, request: HttpRequest, obj: Project, form: Any, change: bool) -> None:
        data = form.cleaned_data
        if not change:
            created = delivery.create_project(
                actor=request.user,  # type: ignore[arg-type]
                company_id=data["company"].id,
                client_id=data["client"].id,
                name=data["name"],
                code=data["code"],
                billing_model=data["billing_model"],
                currency=data["currency"],
                leader_id=data["leader"].id if data.get("leader") else None,
                start_date=data.get("start_date"),
                target_end_date=data.get("target_end_date"),
                ip=client_ip(request),
            )
            adopt(obj, created)
            return
        updated = delivery.update_project(
            actor=request.user,  # type: ignore[arg-type]
            project_id=obj.id,
            expected_version=form.version(),
            changes=changes_from(form, {"leader": "leader_id"}),
            ip=client_ip(request),
        )
        adopt(obj, updated)


class StatusHistoryInline(ReadOnlyInline):
    model = FeatureStatusChange
    view_perm = Perm.PROJECT_VIEW
    fields = ["created_at", "from_status", "to_status", "actor", "note"]
    readonly_fields = fields
    ordering = ["created_at"]
    show_change_link = False
    verbose_name_plural = "Historial de estados"


class FeatureForm(VersionedForm):
    transition_note = forms.CharField(
        label="Nota del cambio de estado",
        required=False,
        max_length=1000,
        widget=UnfoldAdminTextInputWidget,
        help_text=(
            "Motivo o evidencia. Obligatoria para cancelar, aceptación/rechazo del cliente, pausa y devolución de QA."
        ),
    )

    class Meta:
        model = Feature
        fields = [
            "project",
            "title",
            "summary",
            "source_channel",
            "source_reference",
            "requested_at",
            "priority",
            "status",
            "due_date",
            "owner",
        ]


@admin.register(Feature, site=site)
class FeatureAdmin(AuxoModelAdmin):
    form = FeatureForm
    view_perm = Perm.PROJECT_VIEW
    add_perm = Perm.FEATURE_EDIT
    change_perm = Perm.FEATURE_EDIT
    list_display = ["key", "title", "project", "status", "priority", "source_channel", "due_date", "owner"]
    list_filter = ["status", "priority", "source_channel", "project__company", "project"]
    search_fields = ["title", "summary", "source_reference", "project__code"]
    ordering = ["-requested_at"]
    date_hierarchy = "requested_at"
    inlines = [StatusHistoryInline]

    def get_queryset(self, request: HttpRequest) -> QuerySet[Feature]:
        qs: QuerySet[Feature] = super().get_queryset(request)
        return qs.select_related("project", "owner")

    def get_changeform_initial_data(self, request: HttpRequest) -> dict[str, Any]:
        initial: dict[str, Any] = super().get_changeform_initial_data(request)
        initial.setdefault("requested_at", timezone.now())
        return initial

    @admin.display(description="Clave", ordering="number")
    def key(self, obj: Feature) -> str:
        return f"{obj.project.code}-{obj.number}"

    def formfield_for_foreignkey(self, db_field: Any, request: HttpRequest, **kwargs: Any) -> Any:
        if db_field.name == "owner":
            kwargs["queryset"] = _active_users()
        if db_field.name == "project":
            kwargs["queryset"] = Project.objects.filter(status=Project.Status.ACTIVE).order_by("code")
        return super().formfield_for_foreignkey(db_field, request, **kwargs)

    def get_fields(self, request: HttpRequest, obj: Any = None) -> list[str]:
        common = ["title", "summary", "source_reference", "priority", "due_date", "owner"]
        if obj is None:
            return ["project", "source_channel", "requested_at", *common]
        return [
            "project",
            "number",
            "source_channel",
            "requested_at",
            *common,
            "status",
            "transition_note",
            "created_by",
            "expected_version",
        ]

    def get_readonly_fields(self, request: HttpRequest, obj: Any = None) -> list[str]:
        return [] if obj is None else ["project", "number", "source_channel", "requested_at", "created_by"]

    def save_model(self, request: HttpRequest, obj: Feature, form: Any, change: bool) -> None:
        data = form.cleaned_data
        actor = request.user
        if not change:
            created = delivery.create_feature(
                actor=actor,  # type: ignore[arg-type]
                project_id=data["project"].id,
                title=data["title"],
                source_channel=data["source_channel"],
                summary=data.get("summary", ""),
                source_reference=data.get("source_reference", ""),
                requested_at=data.get("requested_at"),
                priority=data["priority"],
                due_date=data.get("due_date"),
                owner_id=data["owner"].id if data.get("owner") else None,
                ip=client_ip(request),
            )
            adopt(obj, created)
            return

        version = form.version()
        result: Feature | None = None
        if "status" in form.changed_data:
            # Mismas reglas que la plataforma: transición permitida, rol adecuado y nota cuando se exige.
            result = delivery.transition_feature(
                actor=actor,  # type: ignore[arg-type]
                feature_id=obj.id,
                expected_version=version,
                to_status=data["status"],
                note=data.get("transition_note", ""),
                ip=client_ip(request),
            )
            version = result.version
        changes = changes_from(form, {"owner": "owner_id"})
        changes.pop("status", None)
        changes.pop("transition_note", None)
        if changes:
            result = delivery.update_feature(
                actor=actor,  # type: ignore[arg-type]
                feature_id=obj.id,
                expected_version=version,
                changes=changes,
                ip=client_ip(request),
            )
        if result is not None:
            adopt(obj, result)


# =============================================================================================
# Auditoría y eventos (solo consulta)
# =============================================================================================


class ReadOnlyAdmin(AuxoModelAdmin):
    def get_readonly_fields(self, request: HttpRequest, obj: Any = None) -> list[str]:
        return [f.name for f in self.model._meta.fields]


@admin.register(AuditEvent, site=site)
class AuditEventAdmin(ReadOnlyAdmin):
    view_perm = Perm.AUDIT_VIEW
    list_display = ["occurred_at", "action", "actor", "entity_type", "entity_id", "justification"]
    list_filter = ["action", "entity_type", "actor_type"]
    search_fields = ["action", "entity_id", "justification", "request_id"]
    date_hierarchy = "occurred_at"
    ordering = ["-occurred_at"]

    @admin.display(description="Actor")
    def actor(self, obj: AuditEvent) -> str:
        if obj.actor_id is None:
            return obj.get_actor_type_display()
        user = User.objects.filter(id=obj.actor_id).only("full_name", "email").first()
        return str(user) if user else str(obj.actor_id)


@admin.register(OutboxEvent, site=site)
class OutboxEventAdmin(ReadOnlyAdmin):
    view_perm = Perm.AUDIT_VIEW
    list_display = ["occurred_at", "event_type", "aggregate_type", "aggregate_id", "dispatched_at", "dispatch_attempts"]
    list_filter = ["event_type", "aggregate_type"]
    search_fields = ["event_type", "aggregate_id"]
    ordering = ["-occurred_at"]


# --- Brex (gastos de proveedores): solo el CEO, que es quien ve costos. ---------------------------------------


@admin.register(BrexWebhookEvent, site=site)
class BrexWebhookEventAdmin(ReadOnlyAdmin):
    """Cada evento con firma válida que Brex envió al webhook, con lo que AUXO hizo con él."""

    view_perm = Perm.COST_VIEW
    list_display = ["created_at", "event_type", "result", "detail", "expense_brex_id", "webhook_id"]
    list_filter = ["result", "event_type"]
    search_fields = ["webhook_id", "expense_brex_id", "detail"]
    date_hierarchy = "created_at"
    ordering = ["-created_at"]


@admin.register(BrexSyncRun, site=site)
class BrexSyncRunAdmin(ReadOnlyAdmin):
    view_perm = Perm.COST_VIEW
    list_display = ["created_at", "started_by", "since", "fetched", "created", "updated", "ok", "detail"]
    list_filter = ["ok"]
    ordering = ["-created_at"]

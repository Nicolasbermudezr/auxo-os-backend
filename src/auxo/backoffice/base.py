"""Base de todos los paneles del admin.

Reglas:
- Los permisos salen de access.policy (los mismos roles que la plataforma), nunca de is_staff/has_perm.
- No se borra nada desde el admin: se desactiva, cancela o revoca (así se conserva la historia).
- Toda escritura llama a los servicios de cada módulo (reglas de negocio + auditoría + eventos).
  Si un servicio rechaza la operación, se revierte la transacción completa y se muestra el motivo.
- Los campos financieros se ocultan a quien no tiene el permiso correspondiente (p. ej. el CTO).
"""

from __future__ import annotations

from typing import Any, ClassVar

from django import forms
from django.contrib import messages
from django.db.models import Model
from django.http import HttpRequest, HttpResponse, HttpResponseRedirect
from unfold.admin import ModelAdmin, TabularInline

from auxo.access import policy
from auxo.access.roles import Perm
from auxo.backoffice.auth import admin_grants
from auxo.core.errors import ProblemError


def allowed(request: HttpRequest, perm: Perm | None) -> bool:
    return perm is not None and policy.authorize(admin_grants(request), perm)


def changes_from(form: forms.ModelForm[Any], rename: dict[str, str] | None = None) -> dict[str, Any]:
    """Campos modificados en el formulario, con claves de FK como `<campo>_id` para los servicios."""
    rename = rename or {}
    out: dict[str, Any] = {}
    for name in form.changed_data:
        if name == "expected_version" or name not in form.cleaned_data:
            continue
        value = form.cleaned_data[name]
        out[rename.get(name, name)] = value.pk if isinstance(value, Model) else value
    return out


def adopt(target: Model, source: Model) -> None:
    """Copia en la instancia del admin el objeto creado por un servicio (para inlines y bitácora)."""
    target.__dict__.update(source.__dict__)


class VersionedForm(forms.ModelForm):  # type: ignore[type-arg]
    """Concurrencia optimista: si otro cambió el registro mientras se editaba, el servicio responde 412."""

    expected_version = forms.IntegerField(widget=forms.HiddenInput, required=False)

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        if self.instance.pk and not self.instance._state.adding:
            self.fields["expected_version"].initial = getattr(self.instance, "version", None)

    def version(self) -> int:
        value = self.cleaned_data.get("expected_version")
        return int(value) if value is not None else int(getattr(self.instance, "version", 1))


class AuxoModelAdmin(ModelAdmin):
    view_perm: ClassVar[Perm | None] = None
    add_perm: ClassVar[Perm | None] = None
    change_perm: ClassVar[Perm | None] = None
    # campo -> permiso necesario para verlo (p. ej. costos y precios, que el CTO no ve)
    sensitive_fields: ClassVar[dict[str, Perm]] = {}

    list_per_page = 50
    show_full_result_count = False
    warn_unsaved_form = True

    # --- Permisos
    def has_module_permission(self, request: HttpRequest) -> bool:
        return allowed(request, self.view_perm)

    def has_view_permission(self, request: HttpRequest, obj: Any = None) -> bool:
        return allowed(request, self.view_perm)

    def has_add_permission(self, request: HttpRequest) -> bool:
        return allowed(request, self.add_perm)

    def has_change_permission(self, request: HttpRequest, obj: Any = None) -> bool:
        return allowed(request, self.change_perm)

    def has_delete_permission(self, request: HttpRequest, obj: Any = None) -> bool:
        return False

    def get_actions(self, request: HttpRequest) -> dict[str, Any]:
        actions: dict[str, Any] = super().get_actions(request)
        actions.pop("delete_selected", None)
        return actions

    # --- Campos sensibles
    def _hidden(self, request: HttpRequest) -> set[str]:
        return {name for name, perm in self.sensitive_fields.items() if not allowed(request, perm)}

    def get_list_display(self, request: HttpRequest) -> Any:
        hidden = self._hidden(request)
        return [f for f in super().get_list_display(request) if f not in hidden]

    def get_fields(self, request: HttpRequest, obj: Any = None) -> Any:
        hidden = self._hidden(request)
        return [f for f in super().get_fields(request, obj) if f not in hidden]

    def get_exclude(self, request: HttpRequest, obj: Any = None) -> Any:
        return [*(super().get_exclude(request, obj) or []), *self._hidden(request)]

    # --- Errores de reglas de negocio → mensaje, sin cambios a medias
    def changeform_view(
        self,
        request: HttpRequest,
        object_id: str | None = None,
        form_url: str = "",
        extra_context: dict[str, Any] | None = None,
    ) -> HttpResponse:
        try:
            response: HttpResponse = super().changeform_view(request, object_id, form_url, extra_context)
        except ProblemError as exc:  # La transacción del admin ya se revirtió.
            self.message_user(request, f"No se guardó: {exc.detail}", messages.ERROR)
            return HttpResponseRedirect(request.get_full_path())
        return response


class ReadOnlyInline(TabularInline):
    """Inline de consulta (con enlace al registro)."""

    view_perm: ClassVar[Perm | None] = None
    extra = 0
    show_change_link = True
    can_delete = False

    def has_view_permission(self, request: HttpRequest, obj: Any = None) -> bool:
        return allowed(request, self.view_perm)

    def has_add_permission(self, request: HttpRequest, obj: Any = None) -> bool:
        return False

    def has_change_permission(self, request: HttpRequest, obj: Any = None) -> bool:
        return False

    def has_delete_permission(self, request: HttpRequest, obj: Any = None) -> bool:
        return False

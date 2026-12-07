"""Roles y permisos de AUXO OS, definidos en código (versionados y revisados en cada cambio).

Ver docs/03-seguridad.md §3. Agregar un permiso a un rol es un cambio de seguridad:
requiere revisión de código de un segundo aprobador (CODEOWNERS).
"""

from __future__ import annotations

from enum import StrEnum


class Role(StrEnum):
    CEO = "CEO"
    CTO = "CTO"
    PROJECT = "PROJECT"
    DEVELOPER = "DEVELOPER"
    QA = "QA"
    DESIGN = "DESIGN"
    DEVOPS = "DEVOPS"
    PLATFORM_ADMIN = "PLATFORM_ADMIN"


class ScopeType(StrEnum):
    GLOBAL = "GLOBAL"
    COMPANY = "COMPANY"
    PROJECT = "PROJECT"


class Perm(StrEnum):
    # Acceso y usuarios
    USER_VIEW = "access.user.view"
    USER_MANAGE = "access.user.manage"
    ROLE_ASSIGN = "access.role.assign"
    # Organización
    COMPANY_VIEW = "organization.company.view"
    COMPANY_MANAGE = "organization.company.manage"
    # Auditoría
    AUDIT_VIEW = "audit.view"
    # Entrega
    CLIENT_VIEW = "delivery.client.view"
    CLIENT_MANAGE = "delivery.client.manage"
    PROJECT_VIEW = "delivery.project.view"
    PROJECT_MANAGE = "delivery.project.manage"
    FEATURE_EDIT = "delivery.feature.edit"
    FEATURE_WORK = "delivery.feature.work"
    FEATURE_QA = "delivery.feature.qa"
    ASSIGNMENT_MANAGE = "delivery.assignment.manage"
    # Peticiones de clientes (Operación): registrar, evidenciar, estimar con tareas y llevar su estado.
    # PM en sus proyectos; CEO y CTO en todos.
    REQUEST_MANAGE = "delivery.request.manage"
    ESTIMATE_DRAFT = "pricing.estimate.draft"
    ESTIMATE_SUBMIT = "pricing.estimate.submit"
    COST_VIEW = "pricing.cost.view"
    CLIENT_PRICE_VIEW = "pricing.client_price.view"
    PRICING_CONFIG = "pricing.config.manage"
    PRICE_APPROVE = "pricing.price.approve"
    CAPACITY_VIEW = "people.capacity.view"
    TIMEOFF_APPROVE = "people.timeoff.approve"
    TIMEOFF_REASON_VIEW = "people.timeoff.reason.view"
    TIMESHEET_OWN = "timesheets.own"
    TIMESHEET_VIEW_OTHERS = "timesheets.view_others"
    EXECUTIVE_DASHBOARD = "reporting.executive.view"
    # Honorarios (cuentas de cobro de los contratistas)
    FEES_SUBMIT = "fees.invoice.submit"
    FEES_REVIEW = "fees.invoice.review"
    # Equipo: costo por hora de cada persona y asignación a proyectos (horas al mes). Solo C-level.
    TEAM_MANAGE = "people.team.manage"
    # Facturación a clientes (Administración): tarifa del proyecto, auditoría estimado vs. real, desgloses y
    # facturas en QuickBooks. Solo C-level.
    BILLING_MANAGE = "billing.manage"
    # Conectar o desconectar la contabilidad de la sociedad (QuickBooks). Solo el CEO.
    BILLING_CONNECT = "billing.quickbooks.connect"
    # Chat interno (canales, canal de cada proyecto y mensajes directos). Todo el personal.
    CHAT_USE = "chat.use"


_TEAM = {
    Perm.FEATURE_WORK,
    Perm.PROJECT_VIEW,
    Perm.TIMESHEET_OWN,
    Perm.COMPANY_VIEW,
    Perm.FEES_SUBMIT,
    Perm.CHAT_USE,
}

ROLE_PERMISSIONS: dict[Role, frozenset[Perm]] = {
    Role.CEO: frozenset(set(Perm) - {Perm.TIMEOFF_REASON_VIEW}),
    Role.CTO: frozenset(
        {
            Perm.COMPANY_VIEW,
            Perm.USER_VIEW,
            Perm.CLIENT_VIEW,
            Perm.PROJECT_VIEW,
            Perm.PROJECT_MANAGE,
            Perm.FEATURE_EDIT,
            Perm.FEATURE_WORK,
            Perm.FEATURE_QA,
            Perm.ASSIGNMENT_MANAGE,
            Perm.ESTIMATE_DRAFT,
            Perm.ESTIMATE_SUBMIT,
            Perm.CAPACITY_VIEW,
            Perm.TIMEOFF_APPROVE,
            Perm.TIMESHEET_OWN,
            Perm.TIMESHEET_VIEW_OTHERS,
            Perm.EXECUTIVE_DASHBOARD,
            Perm.FEES_SUBMIT,
            # Decisión de Dirección (2026-11-13): CTO y CEO validan el monto de las cuentas de cobro.
            Perm.FEES_REVIEW,
            # Decisión de Dirección (2026-12-04): Equipo (costos y asignaciones) es de CEO y CTO.
            Perm.TEAM_MANAGE,
            # Decisión de Dirección (2026-12-05): en Administración el CTO invita, cambia el estado de las
            # cuentas y asigna roles. Los roles privilegiados (CEO, CTO, Admin. plataforma) siguen siendo
            # solo del CEO (PRIVILEGED_ROLES) y nadie se asigna roles a sí mismo.
            Perm.USER_MANAGE,
            Perm.ROLE_ASSIGN,
            # Decisión de Dirección (2026-12-05): facturación a clientes en Administración (C-level).
            # Conectar QuickBooks (BILLING_CONNECT) queda solo para el CEO.
            Perm.BILLING_MANAGE,
            # Decisión de Dirección (2026-12-05): chat interno para todo el personal.
            Perm.CHAT_USE,
            # Decisión de Dirección (2026-12-06): peticiones de clientes (PM, CTO y CEO).
            Perm.REQUEST_MANAGE,
        }
    ),
    Role.PROJECT: frozenset(
        {
            Perm.COMPANY_VIEW,
            Perm.PROJECT_VIEW,
            Perm.FEATURE_EDIT,
            Perm.FEATURE_WORK,
            Perm.FEATURE_QA,
            Perm.ASSIGNMENT_MANAGE,
            # Decisión de Dirección (2026-12-06): peticiones de clientes de sus proyectos.
            Perm.REQUEST_MANAGE,
            Perm.ESTIMATE_DRAFT,
            Perm.CAPACITY_VIEW,
            Perm.TIMEOFF_APPROVE,
            Perm.TIMEOFF_REASON_VIEW,
            Perm.TIMESHEET_OWN,
            Perm.TIMESHEET_VIEW_OTHERS,
            Perm.FEES_SUBMIT,
            Perm.CHAT_USE,
        }
    ),
    Role.DEVELOPER: frozenset(_TEAM),
    Role.DESIGN: frozenset(_TEAM),
    Role.DEVOPS: frozenset(_TEAM),
    Role.QA: frozenset(_TEAM | {Perm.FEATURE_QA}),
    Role.PLATFORM_ADMIN: frozenset({Perm.USER_VIEW, Perm.USER_MANAGE, Perm.ROLE_ASSIGN, Perm.CHAT_USE}),
}

# Roles cuyo otorgamiento solo puede hacerlo el CEO (no el administrador de plataforma).
PRIVILEGED_ROLES: frozenset[Role] = frozenset({Role.CEO, Role.CTO, Role.PLATFORM_ADMIN})

# Alcances permitidos por rol.
ALLOWED_SCOPES: dict[Role, frozenset[ScopeType]] = {
    Role.CEO: frozenset({ScopeType.GLOBAL}),
    Role.CTO: frozenset({ScopeType.GLOBAL, ScopeType.COMPANY}),
    Role.PLATFORM_ADMIN: frozenset({ScopeType.GLOBAL}),
    Role.PROJECT: frozenset({ScopeType.PROJECT}),
    Role.DEVELOPER: frozenset({ScopeType.PROJECT, ScopeType.COMPANY}),
    Role.QA: frozenset({ScopeType.PROJECT, ScopeType.COMPANY}),
    Role.DESIGN: frozenset({ScopeType.PROJECT, ScopeType.COMPANY}),
    Role.DEVOPS: frozenset({ScopeType.PROJECT, ScopeType.COMPANY}),
}

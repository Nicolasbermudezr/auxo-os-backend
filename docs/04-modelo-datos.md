# 04 — Modelo de datos (fundaciones + MVP)

**Estado:** Borrador · **Fecha:** 2026-11-13

Convenciones comunes a todas las tablas de negocio: `id UUID (v7) PK`, `company_id UUID NOT NULL FK`, `created_at`, `updated_at`, `created_by`, `version INT` (concurrencia optimista en agregados editables). Montos con `NUMERIC(14,2)` + `currency CHAR(3)`; nunca `float`. Horas con `NUMERIC(6,2)`.

---

## 1. Diagrama entidad-relación

```mermaid
erDiagram
  COMPANY ||--o{ DEPARTMENT : tiene
  COMPANY ||--o{ CLIENT : atiende
  USER ||--o{ EXTERNAL_IDENTITY : "se autentica con"
  USER ||--o{ SESSION : abre
  USER ||--o{ ROLE_ASSIGNMENT : recibe
  USER ||--o| TEAM_MEMBER : "es (si es del equipo)"
  TEAM_MEMBER ||--o{ WORK_SCHEDULE : sigue
  TEAM_MEMBER ||--o{ TIME_OFF : registra
  TEAM_MEMBER ||--o{ TIME_ENTRY : registra
  TEAM_MEMBER ||--o{ ASSIGNMENT : recibe
  CLIENT ||--o{ PROJECT : contrata
  PROJECT ||--o{ FEATURE : contiene
  FEATURE ||--o{ ESTIMATE : "se estima en"
  ESTIMATE ||--|{ ESTIMATE_LINE : detalla
  ESTIMATE ||--o| APPROVAL_REQUEST : "puede requerir"
  FEATURE ||--o{ ASSIGNMENT : "se asigna en"
  PROJECT ||--o{ TASK : "tablero"
  FEATURE ||--o{ TASK : "se descompone en"
  FEATURE ||--o{ TIME_ENTRY : "consume"
  COMPANY ||--o{ RATE_CARD : define
  COMPANY ||--o{ PRICING_POLICY : define
  FEATURE ||--o{ ALERT : genera
```

## 2. Fundaciones

| Tabla | Campos clave | Restricciones |
|---|---|---|
| `company` | `legal_name`, `country` (US/CO), `default_currency` (USD/COP), `timezone` | `UNIQUE(legal_name)` |
| `department` | `company_id`, `name`, `parent_id`, `leader_user_id` | `UNIQUE(company_id, name)` |
| `user` | `email`, `full_name`, `status` (INVITED/ACTIVE/SUSPENDED/DEACTIVATED), `invited_by` | `UNIQUE(lower(email))` |
| `external_identity` | `user_id`, `provider` ('google'), `subject` (`sub`), `hosted_domain` | `UNIQUE(provider, subject)` |
| `session` | `user_id`, `token_hash`, `created_at`, `last_seen_at`, `idle_expires_at`, `absolute_expires_at`, `revoked_at`, `auth_time`, `user_agent` | `UNIQUE(token_hash)`; índice `(user_id) WHERE revoked_at IS NULL` |
| `role_assignment` | `user_id`, `role` (CEO/CTO/PROJECT/DEVELOPER/QA/DESIGN/DEVOPS/PLATFORM_ADMIN), `scope_type` (GLOBAL/COMPANY/PROJECT), `scope_id`, `granted_by`, `valid_until` | `UNIQUE(user_id, role, scope_type, scope_id)`; `CHECK(granted_by <> user_id)` |
| `audit_event` | ver [03-seguridad.md §7](03-seguridad.md) | Append-only: sin `UPDATE`/`DELETE` para el rol de la app; particionada por mes |
| `outbox_event` | `event_type`, `aggregate_type`, `aggregate_id`, `payload JSONB`, `occurred_at`, `dispatched_at` | Índice parcial `WHERE dispatched_at IS NULL` |
| `processed_event` | `event_id`, `handler`, `processed_at` | `PK(event_id, handler)` (idempotencia) |

## 3. Clientes y entrega

| Tabla | Campos clave | Restricciones |
|---|---|---|
| `client` | `company_id`, `name`, `tax_id`, `status` | `UNIQUE(company_id, lower(name))` |
| `project` | `company_id`, `client_id`, `name`, `code`, `billing_model` (FIXED_PRICE/HOURLY/MIXED), `currency`, `leader_user_id`, `status`, `start_date`, `target_end_date` | `UNIQUE(company_id, code)`; FK compuesta con `client` en la misma sociedad |
| `feature` | `company_id`, `project_id`, `title`, `summary`, `source_channel` (EMAIL/WHATSAPP/MEETING/SLACK/OTHER), `source_reference`, `requested_at`, `priority`, `status`, `due_date`, `current_estimate_id`, `owner_user_id` | `UNIQUE(project_id, number)` (numeración legible por proyecto) |
| `assignment` | `feature_id`, `team_member_id`, `discipline`, `planned_hours`, `start_date`, `end_date`, `status` | `CHECK(planned_hours > 0)`; `CHECK(end_date >= start_date)` |
| `task` (tablero Kanban) | `company_id`, `project_id`, `feature_id` (nullable, mismo proyecto), `number`, `title`, `description`, `status` (TODO/IN_PROGRESS/IN_REVIEW/DONE), `position`, `priority`, `due_date`, `assignee_id`, `created_by` | `UNIQUE(project_id, number)`; índice `(project_id, status, position)`; numeración con `project.next_task_number` bajo bloqueo del proyecto |

### Estados de `feature`

```mermaid
stateDiagram-v2
  [*] --> REGISTRADA
  REGISTRADA --> EN_ESTIMACION
  EN_ESTIMACION --> PRECIO_PENDIENTE: precio fuera de política
  EN_ESTIMACION --> PRECIO_APROBADO: precio dentro de política (automático)
  PRECIO_PENDIENTE --> PRECIO_APROBADO: Dirección aprueba
  PRECIO_PENDIENTE --> EN_ESTIMACION: Dirección devuelve
  PRECIO_APROBADO --> ACEPTADA_CLIENTE: se registra aceptación con evidencia
  ACEPTADA_CLIENTE --> EN_DESARROLLO
  EN_DESARROLLO --> EN_QA
  EN_QA --> EN_DESARROLLO: defectos
  EN_QA --> ENTREGADA
  ENTREGADA --> CERRADA
  REGISTRADA --> CANCELADA
  EN_ESTIMACION --> CANCELADA
  PRECIO_APROBADO --> RECHAZADA_CLIENTE
  EN_DESARROLLO --> EN_PAUSA
  EN_PAUSA --> EN_DESARROLLO
```

Las transiciones se ejecutan solo mediante `delivery.services.transition_feature()`, que valida permisos, precondiciones, bloquea la fila (`FOR UPDATE`), escribe auditoría y emite evento de outbox.

## 4. Precios y estimación

| Tabla | Campos clave | Restricciones |
|---|---|---|
| `rate_card` | `company_id`, `discipline` (DESIGN/FRONTEND/BACKEND/QA/DEVOPS/PM/CONSULTING), `cost_per_hour`, `currency`, `valid_from`, `valid_to` | Sin solapamiento de vigencias por (`company_id`, `discipline`) — `EXCLUDE USING gist` |
| `pricing_policy` | `company_id`, `target_margin_pct`, `contingency_pct`, `auto_approval_max_amount`, `currency`, `valid_from` | `CHECK(target_margin_pct BETWEEN 0 AND 95)` |
| `estimate` | `feature_id`, `revision`, `estimated_by`, `status` (DRAFT/SUBMITTED/APPROVED/SUPERSEDED/REJECTED), `total_hours`, `internal_cost`, `adjusted_cost`, `suggested_price`, `final_price`, `currency`, `rate_card_snapshot JSONB`, `policy_snapshot JSONB`, `justification` | `UNIQUE(feature_id, revision)`; inmutable desde SUBMITTED |
| `estimate_line` | `estimate_id`, `discipline`, `hours`, `cost_per_hour`, `line_cost`, `notes` | `UNIQUE(estimate_id, discipline)`; `CHECK(hours >= 0)` |
| `approval_request` | `company_id`, `subject_type`, `subject_id`, `requested_by`, `approver_role`, `approved_by`, `status`, `decision_at`, `justification`, `due_at` | `CHECK(approved_by IS NULL OR approved_by <> requested_by)` salvo rol Dirección (validado en servicio y auditado) |

Los *snapshots* de tarifas y política garantizan que una estimación aprobada no cambie si luego se actualizan las tarifas.

## 5. Personas, capacidad y tiempo

| Tabla | Campos clave | Restricciones |
|---|---|---|
| `team_member` | `company_id`, `user_id`, `primary_discipline`, `secondary_disciplines`, `engagement_type` (CONTRACTOR por defecto; EMPLOYEE), `country` (ISO 3166), `timezone` (IANA), `active_from`, `active_to` | `UNIQUE(user_id, company_id)` |
| `work_schedule` | `team_member_id`, `valid_from`, `weekly_pattern JSONB` (horas por día y franja, en la zona horaria de la persona), `weekly_hours` | Sin solapamiento de vigencias |
| `holiday` | `country`, `date`, `name` | `UNIQUE(country, date)` — festivos según el país de cada persona, no de la sociedad |
| `time_off` | `team_member_id`, `category` (VACATION/MEDICAL/PERSONAL/TRAINING/OTHER), `starts_at`, `ends_at` (UTC), `hours`, `reason_note` (Restringido), `status` (REQUESTED/APPROVED/REJECTED/CANCELLED), `approved_by` (líder de un proyecto afectado) | `CHECK(ends_at > starts_at)`; `CHECK(approved_by <> solicitante)`; sin solapamiento de ausencias aprobadas de la misma persona |
| `time_entry` | `team_member_id`, `work_date`, `hours`, `feature_id` (nullable), `non_project_category` (INTERNAL_MEETING/SUPPORT/TRAINING/ADMIN/OTHER, nullable), `description`, `period_locked` | `CHECK((feature_id IS NULL) <> (non_project_category IS NULL))`; `CHECK(hours > 0 AND hours <= 24)`; suma diaria ≤ 24 validada en servicio |
| `timeoff_entry` (horas off propias) | `user_id`, `date`, `hours`, `category` (PERSONAL/MEDICAL/ERRAND/FAMILY/STUDY/OTHER), `description`, `status` (ACTIVE/CANCELLED), `cancelled_at`, `version` | `CHECK(hours > 0 AND hours <= 24)`; índice `(user_id, status, date)` |
| `timeoff_makeup` (reposición) | `user_id`, `date`, `hours`, `description`, `evidence_key` (interna), `evidence_name`, `evidence_content_type`, `evidence_size`, `evidence_sha256`, `confirmed_at`, `status`, `cancelled_at`, `version` | `CHECK(hours > 0 AND hours <= 24)`; `CHECK(description <> '' OR evidence_key <> '')`; índice `(user_id, status, date)` |

Saldo de horas off por persona = Σ `timeoff_entry.hours` vigentes − Σ `timeoff_makeup.hours` vigentes (nunca negativo: lo garantizan los servicios bloqueando la fila del usuario). Es un registro **propio** del módulo `timeoff`, independiente de `time_off` (ausencias con aprobación del líder, aún no implementado).

**Capacidad** se calcula (vista materializada refrescada por evento, o consulta) a partir de `work_schedule`, `holiday`, `time_off` aprobadas y `assignment`.

### Honorarios (módulo `fees`)

| Tabla | Campos clave | Restricciones |
|---|---|---|
| `fee_invoice` (cuenta de cobro) | `user_id`, `period_start`, `period_end`, `total_hours`, `amount_requested`, `currency` (USD/COP), `notes`, `document_*` (clave interna, nombre, tipo, tamaño, SHA-256), foto de permisos (`timeoff_hours_off`, `timeoff_hours_made_up`, `timeoff_pending_total`), `status` (SUBMITTED/APPROVED/REJECTED/CANCELLED), `reviewed_by`, `reviewed_at`, `approved_amount`, `review_note`, `version` | `CHECK(period_end >= period_start)`; `CHECK(amount_requested > 0)`; `CHECK(reviewed_by <> user_id)`; sin cruces de períodos vigentes por persona (servicio, con bloqueo de la fila del usuario) |
| `fee_invoice_line` (calculada) | `invoice_id`, `date`, `scheduled_hours` (8 lun–vie no festivo CO), `off_hours`, `made_up_hours`, `hours` (= jornada − off + repuestas), `holiday` | `UNIQUE(invoice_id, date)`; `CHECK(hours BETWEEN 0 AND 24)`; partes ≥ 0 |

## 6. Flujo de trabajo y notificaciones

| Tabla | Campos clave |
|---|---|
| `alert` | `company_id`, `type` (BUDGET_80/BUDGET_100/OVERDUE/MISSING_TIMESHEET/TIMEOFF_CONFLICT/OVER_CAPACITY), `subject_type`, `subject_id`, `severity`, `assigned_to`, `escalation_level`, `escalate_at`, `status` (OPEN/ACKNOWLEDGED/RESOLVED), `dedup_key` |
| `notification` | `recipient_id`, `channel` (IN_APP/EMAIL), `template`, `payload`, `status`, `sent_at`, `idempotency_key` |

`UNIQUE(dedup_key) WHERE status <> 'RESOLVED'` en `alert` evita alertas duplicadas para la misma condición.

## 7. Índices principales previstos

- `feature(company_id, project_id, status)`
- `time_entry(team_member_id, work_date)`, `time_entry(feature_id)`
- `assignment(team_member_id, start_date, end_date)`
- `time_off(team_member_id, starts_at, ends_at) WHERE status = 'APPROVED'`
- `alert(assigned_to, status)`, `alert(escalate_at) WHERE status = 'OPEN'`
- `audit_event(entity_type, entity_id, occurred_at)`

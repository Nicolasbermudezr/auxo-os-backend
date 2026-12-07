# 05 — Contratos API (MVP)

**Estado:** Borrador · **Fecha:** 2026-11-13
La especificación formal se generará como OpenAPI 3.1 desde DRF (`drf-spectacular`) y será la fuente de verdad. Este documento fija convenciones y el inventario de endpoints.

---

## 1. Convenciones

| Tema | Regla |
|---|---|
| Base | `/api/v1/` (solo accesible desde `web`) |
| Formato | JSON, `snake_case`, fechas ISO 8601 con zona horaria, UUID como `string` |
| Dinero | `{ "amount": "12500.00", "currency": "USD" }` (cadena decimal, nunca número flotante) |
| Errores | RFC 9457 `application/problem+json` con `type`, `title`, `status`, `detail`, `request_id`, `errors[]` por campo. Sin trazas ni detalles internos |
| Paginación | Por cursor: `?cursor=…&page_size=…` (máx. 100) |
| Concurrencia | `ETag` en lecturas de agregados; `If-Match` obligatorio en `PATCH` y transiciones → `412` si cambió |
| Idempotencia | `Idempotency-Key` obligatorio en `POST` de creación y acciones; respuesta repetida durante 24 h |
| Autorización | `403` si no tiene permiso sobre un recurso visible; `404` si el recurso está fuera de su alcance (no revelar existencia) |
| Límites | Tamaño máximo de cuerpo 1 MB; rate limiting por usuario en `web` y por IP en AWS WAF |
| Validación | Serializers con campos explícitos; rechazo de campos desconocidos |

## 2. Autenticación y sesión (tokens JWT, ADR-016)

Toda petición lleva la aserción de servicio de `web` (`X-Auxo-Service-Assertion`). Las autenticadas llevan además `Authorization: Bearer <access>`; el BFF toma el access de su cookie HttpOnly y el navegador nunca lo ve.

| Método | Ruta | Descripción |
|---|---|---|
| POST | `/auth/oidc/start` | Inicia el flujo; devuelve URL de autorización |
| POST | `/auth/oidc/callback` | Intercambia código, valida ID token y devuelve el par de tokens |
| POST | `/auth/refresh` `{ "refresh": "…" }` | Rota el refresh (un solo uso) y devuelve un par nuevo. `401` si es inválido, está revocado, la sesión caducó o se detecta reutilización |
| POST | `/auth/logout` `{ "refresh": "…" }` | Invalida el refresh. Siempre `204` |
| GET | `/me` | Usuario, sociedades, roles con alcance y capacidades para la UI; `session.expires_at` y `session.recent_auth` |

Respuesta del login y del refresh: `{ "access", "refresh", "access_expires_at", "refresh_expires_at", "expires_at" }`, donde `expires_at` es la caducidad absoluta de la sesión.

## 3. Organización y acceso

| Método | Ruta | Permiso |
|---|---|---|
| GET | `/companies` | Autenticado (filtrado por alcance) |
| GET/POST | `/users` | `access.user.manage` |
| PATCH | `/users/{id}` (estado) | `access.user.manage` |
| GET/POST | `/users/{id}/role-assignments` | `access.role.assign` + reautenticación |
| DELETE | `/role-assignments/{id}` | `access.role.assign` + reautenticación |

## 4. Clientes, proyectos y funcionalidades

| Método | Ruta | Permiso |
|---|---|---|
| GET/POST | `/clients` | `clients.view` / `clients.manage` |
| GET/POST | `/projects` | `delivery.project.view` / `delivery.project.manage` |
| GET/PATCH | `/projects/{id}` | ídem |
| GET/POST | `/projects/{id}/features` | `delivery.feature.view` / `delivery.feature.create` |
| GET/PATCH | `/features/{id}` | `delivery.feature.view` / `delivery.feature.edit` |
| POST | `/features/{id}/transitions` `{ "to": "EN_DESARROLLO", "note": "…" }` | Según transición |
| GET | `/features/{id}/history` | `delivery.feature.view` |
| GET | `/projects/{id}/board/features` → funcionalidades con `available_transitions` del usuario | `delivery.project.view` |

### 4.1 Tablero Kanban de tareas por proyecto

Tareas internas del equipo, opcionalmente ligadas a una funcionalidad **del mismo proyecto**. Flujo libre entre columnas `TODO` → `IN_PROGRESS` → `IN_REVIEW` → `DONE` (sin reglas de negocio, a diferencia de las funcionalidades). Solo se modifica en proyectos `ACTIVE`; las tareas no se borran. Cada cambio queda en auditoría y emite evento (`delivery.task_created`, `delivery.task_updated`, `delivery.task_status_changed`).

| Método | Ruta | Permiso |
|---|---|---|
| GET | `/projects/{id}/tasks` → `{ tasks, members, can_edit }` (`members` = asignables; vacío si no puede editar) | `delivery.project.view` |
| POST | `/projects/{id}/tasks` `{ title, description, priority, due_date, assignee_id, feature_id }` → se crea al final de «Por hacer» | `delivery.feature.work` |
| PATCH | `/tasks/{id}` (mismos campos, parciales) + `If-Match` | `delivery.feature.work` |
| POST | `/tasks/{id}/move` `{ "status": "IN_PROGRESS", "position": 0 }` + `If-Match` → inserta en esa posición de la columna (fuera de rango = al final) y renumera | `delivery.feature.work` |
| POST | `/projects/{id}/tasks/import` `{ text, assignees?, commit? }` → carga desde Excel / Google Sheets. `text` = CSV (`,` o `;`, admite BOM y línea `sep=`) o celdas pegadas (tabulador), con encabezados Título\*, Descripción, Responsable (correo o nombre de alguien del equipo), Prioridad, Fecha límite (DD/MM/AAAA o AAAA-MM-DD), Estado, Funcionalidad (número). Máx. 200 filas. Sin `commit` → 200 `{ rows[{line, …, assignee_error, errors, warnings}], error_count, members }`. `assignees` (uno por fila, `null` = sin responsable) reemplaza la columna Responsable. Con `commit` → 201 `{ created: [números] }`, todas o ninguna (422 si hay filas con error); cada tarea al final de su columna, auditada con `source: "import"` más un `delivery.task.imported` | `delivery.feature.work` |

Reglas: el responsable debe ser un usuario activo con `delivery.feature.work` sobre el proyecto; máximo 2000 tareas por proyecto; numeración `T{n}` por proyecto.

### 4.2 Permisos fuera del trabajo (horas off) y reposición

Cada persona registra **sus** horas off y sus reposiciones; lo ajeno responde 404. Horas en múltiplos de 0,25 (15 min) entre 0,25 y 24. Saldo pendiente = horas off vigentes − horas repuestas vigentes. Nada se borra: se anula (con `If-Match`), y todo queda en auditoría.

| Método | Ruta | Permiso |
|---|---|---|
| GET | `/time-off/me` → `{ summary: { hours_off, hours_made_up, pending }, entries, makeups }` | `timesheets.own` |
| POST | `/time-off/entries` `{ date, end_date?, skip_weekends?, hours, category, description }` → `{ entries: [...] }`. Con `end_date` registra `hours` en **cada** día del rango (máx. 31 días; `skip_weekends` por defecto `true`); fechas dentro de ±12 meses; un día no supera 24 h off | `timesheets.own` |
| GET | `/time-off/daily?month=AAAA-MM` → `{ month, days: [{ date, hours_off, hours_made_up }] }` (todos los días del mes, también en cero) | `timesheets.own` |
| POST | `/time-off/entries/{id}/cancel` + `If-Match` (rechazado si quedarían más horas repuestas que off) | Dueño |
| POST | `/time-off/makeups` multipart `{ date, hours, description, evidence?, confirmed: true }` | `timesheets.own` |
| POST | `/time-off/makeups/{id}/cancel` + `If-Match` | Dueño |
| GET | `/time-off/makeups/{id}/evidence` → archivo como adjunto (`nosniff`, `no-store`) | Dueño |
| GET | `/time-off/team` → totales por persona, sin motivos ni documentos | `timesheets.view_others` (global: todos; proyecto: miembros de sus proyectos) |

Reglas de la reposición: `confirmed` debe ser `true` (la UI lo pide en un segundo paso, tras mostrar el resumen); fecha no futura y de los últimos 12 meses; no supera el saldo pendiente; exige descripción **o** documento. Documento: PDF, PNG o JPG detectado por firma, máx. 5 MB (ADR-015). Error de negocio: `422 timeoff-rule-violation`.

### 4.3 Honorarios (cuentas de cobro)

Cada contratista sube su cuenta de cobro a AUXO por un período (máx. 31 días, no futuro) con el monto y el documento. **Las horas trabajadas por día no se digitan: las calcula el api** = jornada (8 h de lunes a viernes que no sean festivos en Colombia; ver `core/holidays_co.py`) − horas off + horas repuestas registradas ese día en «Mis permisos» (entre 0 y 24). Se guarda el desglose por día. Al enviarla se guarda una foto de sus permisos (horas off y repuestas del período, saldo pendiente total). CEO y CTO validan el monto a pagar.

| Método | Ruta | Permiso |
|---|---|---|
| GET | `/fees/invoices` → mis cuentas de cobro | `fees.invoice.submit` |
| POST | `/fees/invoices` multipart `{ period_start, period_end, currency (USD/COP), amount_requested, notes, document }` (enviar `lines` → 400) | `fees.invoice.submit` |
| GET | `/fees/preview?start=&end=` → `{ timeoff: { hours_off, hours_made_up, pending_total }, days: [{ date, scheduled_hours, off_hours, made_up_hours, hours, holiday }], total_hours, business_days }` | `fees.invoice.submit` |
| GET | `/fees/invoices/{id}` → detalle con `lines`, `timeoff_now` (situación actual) y `can_review` | Dueño o revisor |
| GET | `/fees/invoices/{id}/document` → adjunto (`nosniff`, `no-store`) | Dueño o revisor |
| POST | `/fees/invoices/{id}/cancel` + `If-Match` (solo «Enviada») | Dueño |
| GET | `/fees/review?status=SUBMITTED\|APPROVED\|REJECTED\|CANCELLED\|ALL` | `fees.invoice.review` (global) |
| POST | `/fees/invoices/{id}/review` `{ decision: APPROVE\|REJECT, approved_amount?, note }` + `If-Match` | `fees.invoice.review`; nunca la propia |

Reglas: sin cuentas vigentes (enviadas o aprobadas) con períodos que se crucen; el período debe tener horas trabajadas (> 0); rechazar exige motivo; aprobar un monto distinto al cobrado exige nota (va a `justification` de auditoría). Error de negocio: `422 fee-rule-violation`.

## 5. Estimación y precios

| Método | Ruta | Permiso |
|---|---|---|
| GET/POST | `/features/{id}/estimates` | `pricing.estimate.view` / `pricing.estimate.create` |
| PATCH | `/estimates/{id}` (solo DRAFT) | `pricing.estimate.create` |
| POST | `/estimates/{id}/submit` → calcula costo y precio, aplica política | `pricing.estimate.create` |
| GET | `/approvals?status=PENDING` | Aprobador |
| POST | `/approvals/{id}/decision` `{ "decision": "APPROVE", "justification": "…" }` | `pricing.price.approve` + reautenticación si supera umbral |
| GET/POST | `/rate-cards` | `pricing.config.view` / `pricing.config.manage` |
| GET/POST | `/pricing-policies` | ídem |

Los campos de costo interno y margen se **omiten de la respuesta** si el actor no tiene `pricing.cost.view` (filtrado en servidor, no en UI).

## 6. Personas, capacidad y tiempo

| Método | Ruta | Permiso |
|---|---|---|
| GET/POST | `/team-members` | `people.member.view` / `people.member.manage` |
| GET/POST | `/team-members/{id}/schedules` | ídem |
| GET | `/capacity?from=&to=&discipline=` | `people.capacity.view` |
| GET/POST | `/assignments` | `delivery.assignment.view` / `delivery.assignment.manage` |
| GET/POST | `/time-off` (propias por defecto) | Autenticado; otras según alcance |
| POST | `/time-off/{id}/decision` | `people.timeoff.approve` |
| GET/POST | `/time-entries` (propias por defecto) | Autenticado; otras según alcance |
| PATCH/DELETE | `/time-entries/{id}` | Propietario y periodo abierto |
| POST | `/time-periods/{id}/close` | `timesheets.period.close` |

## 7. Supervisión

| Método | Ruta | Permiso |
|---|---|---|
| GET | `/alerts?status=OPEN` | Según asignación y alcance |
| POST | `/alerts/{id}/acknowledge` · `/resolve` | Asignado |
| GET | `/dashboard/executive` | `reporting.executive.view` |
| GET | `/notifications` · POST `/notifications/{id}/read` | Propias |
| GET | `/audit-events?entity_type=&entity_id=` | `audit.view` |

## 8. Mensajes internos (SQS → worker)

No hay endpoints HTTP internos. El `worker` consume mensajes de SQS con este contrato:

```json
{ "kind": "outbox_event | job", "id": "uuid", "name": "feature.price_approved | outbox_sweep | evaluate_alerts | daily_digest", "occurred_at": "ISO 8601" }
```

| Mensaje | Origen | Frecuencia |
|---|---|---|
| `outbox_event` | `api` tras el commit | Por evento |
| `job: outbox_sweep` | EventBridge Scheduler | Cada 5 min |
| `job: evaluate_alerts` | EventBridge Scheduler | Cada hora |
| `job: daily_digest` | EventBridge Scheduler | Diario laborable 7:00 Bogotá |

Se valida el esquema del mensaje; mensajes inválidos van a la DLQ sin procesarse.

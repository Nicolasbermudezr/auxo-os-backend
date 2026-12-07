# 03 — Modelo de seguridad

**Estado:** Borrador para revisión · **Fecha:** 2026-11-13
**Objetivo de verificación:** OWASP ASVS 5.0 nivel 2 · Controles alineados con ISO/IEC 27001:2022 Anexo A.

---

## 1. Principios aplicados

| Principio | Cómo se materializa |
|---|---|
| Zero Trust | Cada petición se autentica y autoriza; `api` valida identidad de servicio **y** sesión de usuario; la red privada no implica confianza. |
| Menor privilegio | Cuenta de servicio por componente; roles con alcance (sociedad/departamento/proyecto); OAuth con alcances mínimos. |
| Defense in Depth | AWS WAF → BFF → red privada + aserción de servicio firmada con KMS → sesión → política de autorización → restricciones en BD → auditoría. |
| Secure by Default | DRF con `DenyAll` por defecto; cada vista declara su permiso explícitamente; un usuario nuevo no tiene roles. |
| Separación de funciones | Quien estima no aprueba su propio precio fuera de política; quien asigna roles no puede asignarse roles a sí mismo. |

## 2. Autenticación

### 2.1 Flujo de inicio de sesión

```mermaid
sequenceDiagram
  participant B as Navegador
  participant W as web (BFF)
  participant A as api (Django)
  participant G as Google OIDC
  B->>W: GET /login
  W->>A: POST /auth/oidc/start
  A-->>W: URL de autorización (state, nonce, PKCE guardados en servidor)
  W-->>B: 302 → Google (hd=auxo.co)
  B->>G: Autenticación + MFA (política de Workspace)
  G-->>B: 302 → /auth/callback?code&state
  B->>W: GET /auth/callback
  W->>A: POST /auth/oidc/callback {code, state}
  A->>G: Intercambio de código (client secret desde AWS Secrets Manager)
  G-->>A: ID token
  A->>A: Validar firma (JWKS), iss, aud, exp, iat, nonce, hd = auxo.co, email_verified
  A->>A: Resolver usuario por sub · verificar estado ACTIVO en AUXO OS
  A->>A: Emitir access JWT ES256 (5 min) + refresh de un solo uso (se guarda solo su jti)
  A-->>W: par de tokens
  W-->>B: Set-Cookie __Host-auxo_access y __Host-auxo_refresh (HttpOnly, Secure, SameSite=Lax)
```

### 2.2 Reglas

1. Identidad estable = `sub` de Google, no el correo. El correo se guarda como atributo actualizable.
2. **Tener cuenta `@auxo.co` no da acceso.** El usuario debe estar dado de alta en AUXO OS por un Superadministrador o Administrador (invitación por correo). En el primer inicio de sesión se vincula el `sub` a la invitación; después se ignoran cambios de correo para identificar.
3. Se valida el claim `hd` en el servidor (el parámetro `hd` de la URL solo es una pista de UX).
4. MFA obligatorio vía política de Google Workspace (verificación en 2 pasos forzada para la unidad organizativa). 🔶 Validar con el administrador de Workspace.
5. Los tokens de Google **no se conservan** después del login (no se necesitan para el MVP).

### 2.3 Sesiones (tokens JWT, ADR-016)

| Parámetro | Valor |
|---|---|
| Access | JWT ES256 de 5 min (`iss`, `aud`, `sub`, `jti`, `auth_time`, `sx`, `sid`). Sin roles ni datos personales. Clave EC propia (`AUXO_JWT_*`) |
| Refresh | JWT de un solo uso; en PostgreSQL (`token_blacklist_*`) se guarda solo su `jti`, nunca el token |
| Expiración por inactividad | 8 horas (vida de cada refresh; se renueva al rotar) |
| Expiración absoluta | 7 días (roles privilegiados: 24 h) 🔶; renovar no la extiende |
| Rotación | Cada uso del refresh emite un par nuevo. Reutilizar uno ya rotado tras 30 s = robo: se revocan todos los del usuario y se audita |
| Revocación | Suspender o desactivar: inmediata (el api exige usuario activo en cada petición) y borra todos los refresh. Quitar un rol: inmediata (`authorize()` relee los roles). Cierre de sesión: invalida el refresh; el access dura hasta 5 min más |
| Reautenticación | Requerida (máx. 15 min desde `auth_time`) para cambiar roles y para aprobaciones financieras por encima del umbral 🔶 |
| Atributos | `user_agent` y rango IP registrados en auditoría; no se ata la sesión a IP (usuarios móviles) |

### 2.4 Autenticación servicio-a-servicio

- `web` → `api`: tráfico privado por ECS Service Connect; el grupo de seguridad de `api` solo admite a `web`. Además, `web` adjunta una aserción JWT de 5 min firmada con una clave asimétrica de KMS (la clave privada nunca sale de KMS); `api` verifica firma, `iss`, `aud` y `exp`.
- El access del usuario viaja como `Authorization: Bearer` solo en la llamada interna; el navegador solo tiene cookies HttpOnly. `api` rechaza peticiones con token pero sin identidad de servicio válida.
- Trabajos asíncronos y programados: llegan por SQS al `worker`, que no expone puertos. Solo los roles IAM de `api` y EventBridge Scheduler pueden publicar en la cola.

## 3. Autorización

### 3.1 Modelo

Dos conceptos separados, porque responden a preguntas distintas:

| Concepto | Pregunta que responde | Uso |
|---|---|---|
| **Rol** | ¿Qué puede hacer y ver esta persona? | Permisos y alcance |
| **Disciplina** | ¿Qué tipo de trabajo hace? | Estimación, tarifas y capacidad |

```
Usuario ──< AsignaciónDeRol >── Rol ──> Permisos (definidos en código)
                 │
                 └── Alcance: GLOBAL | SOCIEDAD(id) | PROYECTO(id)

MiembroDelEquipo ──> Disciplina principal (+ secundarias)
```

Una persona puede tener varios roles (por ejemplo, el CTO también puede ser Desarrollador en un proyecto).

#### Roles definidos por Dirección ✅

| Rol | Alcance típico | Disciplina asociada | Resumen |
|---|---|---|---|
| **CEO** | Global | — | Todo el negocio, incluidos costos, precios y configuración. Aprueba precios fuera de política |
| **CTO** | Global | (puede tener) | Toda la operación técnica: estima, asigna, ve horas y capacidad. **No ve costos ni márgenes** |
| **Project** (líder de proyecto) | Proyecto(s) | PM | Gestiona sus proyectos: funcionalidades, asignaciones, seguimiento, aprueba ausencias de su equipo |
| **Desarrollador** | Proyecto(s) asignado(s) | FRONTEND / BACKEND | Ve su trabajo asignado, registra horas y ausencias |
| **QA** | Proyecto(s) asignado(s) | QA | Igual que Desarrollador + aprueba o devuelve funcionalidades en QA |
| **Diseño** | Proyecto(s) asignado(s) | DESIGN | Igual que Desarrollador |
| **DevOps** | Proyecto(s) asignado(s) | DEVOPS | Igual que Desarrollador. El acceso a la infraestructura AWS se gestiona **fuera** de AUXO OS (IAM Identity Center) |
| **Administrador de plataforma** (técnico) | Global | — | Da de alta usuarios y asigna roles. **No ve datos de negocio.** 🔶 Lo asume inicialmente el CEO |

Roles del prompt maestro **diferidos** hasta que exista la función en la empresa: RR. HH., Finanzas, Auditor. El modelo permite agregarlos sin cambios estructurales.

- **Permisos definidos en código** (no editables desde la UI en el MVP), versionados y revisados. Ejemplo: `pricing.price.approve`, `people.timeoff.approve`.
- **Alcance:** un rol solo aplica dentro de su alcance. "Project" en el proyecto X no ve el proyecto Y.
- **Propiedad del recurso:** cada persona edita *sus* horas y *sus* ausencias; no las de otros.
- **Punto único de decisión:** `access.policy.authorize(actor, accion, recurso)` y `selectors.visible_para(actor)` que filtran consultas. Ninguna vista consulta datos sin pasar por un selector con alcance (prevención de IDOR / BOLA).
- Toda asignación de rol queda auditada y notificada al CEO.

### 3.2 Matriz de permisos del MVP

Leyenda: ✔ permitido · ◐ solo en sus proyectos o recursos propios · — denegado. *Equipo* = Desarrollador, Diseño, DevOps.

| Acción | CEO | CTO | Project | Equipo | QA | Admin. plataforma |
|---|---|---|---|---|---|---|
| Dar de alta usuarios y asignar roles | ✔ | — | — | — | — | ✔ |
| Ver clientes y proyectos | ✔ | ✔ | ◐ | ◐ asignados | ◐ asignados | — |
| Crear proyectos y clientes | ✔ | ✔ | — | — | — | — |
| Registrar/editar funcionalidades | ✔ | ✔ | ◐ | — | — | — |
| Estimar horas (enviar estimación) | ✔ | ✔ | ◐ borrador 🔶 | — | — | — |
| Ver costos internos, tarifas y márgenes | ✔ | — | — | — | — | — |
| Ver precio al cliente | ✔ | 🔶 | 🔶 | — | — | — |
| Configurar tarifas, margen y umbral | ✔ | — | — | — | — | — |
| Aprobar precio fuera de política | ✔ | — | — | — | — | — |
| Registrar aceptación o rechazo del cliente (con evidencia) | ✔ | — | — | — | — | — |
| Asignar trabajo | ✔ | ✔ | ◐ | — | — | — |
| Ver capacidad del equipo | ✔ | ✔ | ◐ su equipo | — | — | — |
| Cambiar estado de su trabajo (en desarrollo → en QA) | ✔ | ✔ | ◐ | ◐ asignado | ◐ asignado | — |
| Aprobar o devolver en QA (en QA → entregada / en desarrollo) | ✔ | ✔ | ◐ | — | ◐ asignado | — |
| Cerrar funcionalidad entregada | ✔ | ✔ | ◐ | — | — | — |
| Registrar horas propias | ✔ | ✔ | ✔ | ✔ | ✔ | — |
| Ver horas de otros | ✔ | ✔ | ◐ su proyecto | — | — | — |
| Registrar ausencia propia | ✔ | ✔ | ✔ | ✔ | ✔ | ✔ |
| Registrar y reponer horas off propias (con evidencia) | ✔ | ✔ | ✔ | ✔ | ✔ | — |
| Ver totales de horas off del equipo (sin motivos ni documentos) | ✔ | ✔ | ◐ su proyecto | — | — | — |
| Enviar cuenta de cobro propia (honorarios) | ✔ | ✔ | ✔ | ✔ | ✔ | — |
| Ver cuentas de cobro del equipo y validar el monto a pagar (nunca la propia) | ✔ | ✔ 🔶 | — | — | — | — |
| Aprobar ausencias | ✔ | ✔ (escalamiento) | ◐ su equipo | — | — | — |
| Ver motivo detallado de ausencia | — | — | ◐ su equipo | ◐ propio | ◐ propio | — |
| Recibir alertas | ✔ escaladas | ✔ | ◐ su proyecto | ◐ propias | ◐ propias | — |
| Ver resumen ejecutivo | ✔ completo | ✔ sin costos | — | — | — | — |
| Ver auditoría | ✔ | ◐ técnica | — | — | — | ◐ accesos |

### 3.3 Segregación de funciones (reglas de negocio con control)

1. Un precio que incumple la política solo lo aprueba el CEO, con justificación obligatoria y auditada.
2. Nadie aprueba su propia ausencia; si el aprobador es el solicitante, escala al CTO y luego al CEO.
3. Nadie modifica sus propios roles.
4. Las horas registradas se bloquean al cerrar el periodo (semanal); su corrección posterior requiere aprobación del líder y queda auditada.
5. Estimaciones aprobadas son inmutables; un cambio crea una nueva versión.

## 4. Multiempresa (AUXO LLC / AUXO SAS)

- Toda entidad de negocio tiene `company_id` NOT NULL con clave foránea.
- Los selectores filtran siempre por las sociedades del alcance del actor; las pruebas de autorización recorren la matriz rol × sociedad.
- Restricción en BD: entidades hijas deben pertenecer a la misma sociedad que su padre (FK compuesta `(company_id, id)`).
- 🔶 Fase 2: evaluar Row-Level Security de PostgreSQL como segunda barrera.

## 5. Clasificación y protección de datos

| Clase | Ejemplos | Controles |
|---|---|---|
| **Restringida** | Costos por hora, márgenes, tarifas, motivos de ausencia, datos de contratos laborales | Acceso por permiso explícito; excluida de exportaciones por defecto; auditoría de lectura |
| **Confidencial** | Clientes, precios, estimaciones, horas | Acceso por alcance; auditoría de cambios |
| **Interna** | Nombres de proyectos, estados, asignaciones | Usuarios autenticados con alcance |

- **Datos personales (multijurisdicción):** el equipo son contratistas en distintos países, por lo que pueden aplicar varias leyes (Ley 1581 de 2012 en Colombia, GDPR si hay residentes en la UE, entre otras). Principio de minimización: la ausencia usa **categoría** (vacaciones, cita médica, personal, capacitación, otro) y un **motivo opcional** visible solo para el propio colaborador, el líder del proyecto y RR. HH. La interfaz advertirá no registrar diagnósticos médicos. 🔶 Validar con asesoría legal el aviso de privacidad, la transferencia internacional y la redacción del flujo para contratistas (Q11).
- Cifrado en reposo: EBS de la base de datos, S3 (archivos y respaldos), SQS y Secrets Manager cifrados con claves KMS administradas por AUXO.
- Cifrado en tránsito: TLS 1.2+ en todo el recorrido, incluida la conexión a PostgreSQL (`sslmode=verify-full`).
- Retención: auditoría 5 años 🔶; refresh caducados se purgan con `manage.py flushexpiredtokens`.

## 6. Modelo de amenazas (STRIDE) — alcance MVP

| # | Amenaza | Categoría | Mitigación | Riesgo residual |
|---|---|---|---|---|
| T1 | Robo de cuenta Google de un usuario | Spoofing | MFA de Workspace, sesiones cortas, revocación al desactivar, alertas de inicio de sesión inusual | Medio |
| T2 | Robo de cookie de sesión (XSS) | Spoofing | Cookie `HttpOnly`, CSP con nonce, escape por defecto de React, sin `dangerouslySetInnerHTML` (regla de lint) | Bajo |
| T3 | CSRF en mutaciones | Tampering | `SameSite=Lax`, verificación de `Origin`, token CSRF de doble envío | Bajo |
| T4 | Acceso a datos de otra sociedad o proyecto (IDOR/BOLA) | Info. disclosure | Selectores con alcance obligatorios, UUID, pruebas de autorización matriciales | Bajo |
| T5 | Escalamiento de privilegios vía asignación de roles | Elevation | Solo Superadmin, prohibido autoasignarse, reautenticación, notificación a Dirección, auditoría | Bajo |
| T6 | Manipulación de precio o estimación aprobada | Tampering | Inmutabilidad por versión, concurrencia optimista, auditoría con antes/después | Bajo |
| T7 | Aprobación sin autoridad o autoaprobación | Elevation | Reglas de segregación en servicio + restricción en BD (`approver_id <> requester_id`) | Bajo |
| T8 | Llamada directa a `api` desde Internet | Spoofing | Ingress interno + IAM invoker + verificación del invocador | Muy bajo |
| T9 | Fuga de secretos (repositorio, CI, logs) | Info. disclosure | Secrets Manager, OIDC de GitHub hacia AWS sin llaves, gitleaks, filtros de logs | Bajo |
| T10 | Duplicación de notificaciones o acciones por reintentos | Tampering | Idempotencia por evento y manejador | Bajo |
| T11 | Borrado o alteración de auditoría | Repudiation | Tabla append-only: el rol de BD de la app solo tiene `INSERT`/`SELECT`; pgaudit; respaldos en S3 con Object Lock | Bajo |
| T12 | Exceso de consumo / denegación de servicio y costo | DoS | AWS WAF rate limiting, límite de tareas en ECS, límites de tamaño de petición, alertas de presupuesto | Bajo |
| T13 | Dependencia comprometida (cadena de suministro) | Tampering | Versiones fijadas con hash, pip-audit / osv-scanner, revisión de nuevas dependencias, imágenes base mínimas | Medio |
| T14 | Exposición de motivos de ausencia (dato sensible) | Info. disclosure | Clase Restringida, permiso específico, advertencia en UI | Bajo |
| T16 | Compromiso o pérdida del servidor de base de datos autogestionado | Tampering / DoS | Sin IP pública ni SSH, acceso solo por SSM, IMDSv2, parches semanales, pgaudit, GuardDuty, PITR con WAL continuo, respaldos inmutables (Object Lock), restauración probada mensualmente | Medio |
| T15 | Inyección SQL / entradas maliciosas | Tampering | ORM con parámetros, serializers estrictos (campos explícitos, sin `__all__`), límites de longitud | Muy bajo |

Toda nueva capacidad (especialmente lectura de correo, WhatsApp, Slack, Jira) requiere actualizar esta tabla **antes** de desarrollarse.

## 7. Auditoría

Se audita: inicio y cierre de sesión, accesos denegados, cambios de usuarios y roles, creación/cambio de estado de funcionalidades, estimaciones, precios, aprobaciones, asignaciones, horas (corrección tras cierre), ausencias, cambios de tarifas y políticas, lectura de datos Restringidos, exportaciones.

Campos: `id`, `occurred_at`, `actor_id`, `actor_type` (usuario/servicio), `company_id`, `action`, `entity_type`, `entity_id`, `changes` (antes/después, sin secretos), `request_id`, `ip_hash`, `justification`.

## 8. Correspondencia de controles

| Área | ASVS 5.0 | ISO/IEC 27001:2022 Anexo A |
|---|---|---|
| Autenticación OIDC y MFA | V6, V10 | A.5.17, A.8.5 |
| Sesiones | V7 | A.8.5 |
| Autorización y alcance | V8 | A.5.15, A.5.18, A.8.3 |
| Usuarios privilegiados | V8 | A.8.2 |
| Segregación de funciones | V2 (lógica de negocio) | A.5.3 |
| Validación de entradas | V1, V2 | A.8.28 |
| Seguridad del frontend (CSP, cookies) | V3 | A.8.28 |
| API | V4 | A.8.26 |
| Criptografía y TLS | V11, V12 | A.8.24 |
| Configuración y secretos | V13 | A.8.9 |
| Protección de datos personales | V14 | A.5.34, A.8.12 |
| Registro y errores | V16 | A.8.15, A.8.16 |
| Desarrollo seguro y CI/CD | V15 | A.8.25, A.8.28, A.8.8, A.8.32 |
| Separación de entornos | V13 | A.8.31 |
| Respaldos | — | A.8.13 |

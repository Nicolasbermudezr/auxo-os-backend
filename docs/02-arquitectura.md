 # 02 — Arquitectura base (AWS)

**Estado:** Borrador para revisión de Dirección y CTO · **Fecha:** 2026-11-13
Decisiones justificadas en [06-decisiones-arquitectura.md](06-decisiones-arquitectura.md). Plataforma de nube: **AWS** (ADR-012). Google Workspace se mantiene como proveedor de identidad y de APIs de productividad.

---

## 1. Vista de contexto

```mermaid
flowchart LR
  subgraph Usuarios["Usuarios @auxo.co"]
    CEO[Dirección]
    CTO[CTO / Líderes]
    DEV[Equipo]
  end
  GW[Google Workspace<br/>OIDC · MFA]
  OS[AUXO OS<br/>en AWS]
  GM[Gmail API<br/>buzón de notificaciones]
  FUT[Fase 2+: Slack · Jira · Calendar · Directory · Drive]

  Usuarios -->|HTTPS| OS
  OS -->|OIDC| GW
  OS -->|gmail.send| GM
  OS -.-> FUT
```

## 2. Vista de despliegue (AWS, región `us-east-1`)

```mermaid
flowchart TB
  B[Navegador] -->|HTTPS 443| WAF[AWS WAF<br/>reglas administradas + rate limit]
  WAF --> ALB[Application Load Balancer<br/>subred pública]

  subgraph VPC["VPC · subredes privadas"]
    WEB[ECS Fargate: web<br/>Next.js BFF]
    API[ECS Fargate: api<br/>Django + DRF]
    WRK[ECS Fargate: worker<br/>misma imagen que api]
    MIG[ECS task: migraciones]
    subgraph DBH["EC2 dedicada · sin IP pública"]
      PG[(Docker: PostgreSQL 18<br/>+ pgBackRest + pgaudit)]
    end
  end

  ALB --> WEB
  WEB -->|Service Connect · aserción firmada con KMS| API
  API -->|TLS verify-full · 5432| PG
  WRK -->|TLS| PG
  MIG -->|TLS · rol propietario| PG
  API -->|outbox| SQS[SQS + DLQ]
  EB[EventBridge Scheduler] --> SQS
  SQS --> WRK
  PG -->|WAL continuo + completos| S3B[(S3 respaldos<br/>SSE-KMS · versionado · Object Lock)]
  API --> SM[Secrets Manager / KMS]
  API --> S3F[(S3 archivos · privado)]
  API --> NAT[NAT Gateway] --> EXT[Google APIs]
  WEB --> CW[CloudWatch Logs / Metrics]
  API --> CW
```

**Puntos clave**

- El navegador **solo** llega al ALB → `web`. `api`, `worker` y la base de datos viven en subredes privadas sin IP pública.
- `web` actúa como **BFF**: guarda una cookie de sesión opaca; nunca tokens de Google ni credenciales.
- Toda autorización y regla de negocio vive en `api`. `web` no toma decisiones de seguridad.
- La base de datos solo acepta conexiones TLS desde los grupos de seguridad de `api`, `worker` y migraciones.
- Rol IAM independiente por servicio (task role) con permisos mínimos.
- Acceso humano a servidores solo por **SSM Session Manager** (sin SSH, sin bastión, sesiones registradas).

## 3. Componentes

### 3.1 Frontend `web` (Next.js, App Router, TypeScript estricto)

| Aspecto | Decisión |
|---|---|
| Renderizado | Server Components por defecto; Client Components solo para interactividad |
| Acceso a datos | Llamadas servidor-a-servidor a `api` desde el BFF; el navegador consume `/bff/*` de su propio origen |
| Estado | TanStack Query para estado de servidor; estado local con React; sin store global salvo necesidad demostrada |
| Formularios | React Hook Form + Zod (solo UX; la validación autoritativa es del backend) |
| UI | Tailwind CSS + componentes accesibles (Radix UI / shadcn), WCAG 2.2 AA como objetivo |
| Seguridad | CSP con nonce, cookie `__Host-` `HttpOnly; Secure; SameSite=Lax`, verificación de `Origin` + token CSRF en mutaciones, HSTS, `X-Content-Type-Options`, `Referrer-Policy`, `Permissions-Policy`, `frame-ancestors 'none'` |
| Navegación | Menú construido a partir de las capacidades que devuelve `api` (`/me`); es conveniencia de UI, no control de acceso |

### 3.2 Backend `api` y `worker` (Django + DRF, monolito modular)

Una sola imagen Docker con dos modos de arranque: `api` (servidor HTTP con Gunicorn/Uvicorn) y `worker` (consumidor de SQS).

| Módulo | Responsabilidad | MVP |
|---|---|---|
| `core` | Tipos base (UUID, timestamps, dinero), errores, paginación, request-id | ✅ |
| `identity` | Usuarios, identidades externas (`sub`), sesiones, login OIDC | ✅ |
| `access` | Roles, asignaciones de rol con alcance, políticas de autorización | ✅ |
| `organization` | Sociedades, departamentos, membresías | ✅ |
| `audit` | Registro de auditoría append-only | ✅ |
| `clients` | Clientes y contactos | ✅ |
| `delivery` | Proyectos, funcionalidades, asignaciones | ✅ |
| `pricing` | Tarifas por disciplina, políticas de precio, estimaciones versionadas, aprobación de precio | ✅ |
| `people` | Miembros del equipo, país, zona horaria, horario, tiempo no disponible, festivos, capacidad | ✅ |
| `timesheets` | Registro de horas | ✅ |
| `workflow` | Solicitudes de aprobación, alertas, reglas de escalamiento, SLA | ✅ |
| `notifications` | Notificaciones en la aplicación y por correo | ✅ |
| `events` | Outbox transaccional, despacho y consumo idempotente | ✅ |
| `reporting` | Resumen ejecutivo, indicadores | ✅ (básico) |
| `integrations` | Adaptadores Slack, Jira, Workspace | Fase 2 |

**Reglas de frontera**

1. Cada módulo expone `services.py` (comandos) y `selectors.py` (consultas). Otros módulos usan esas funciones; **no escriben** en modelos ajenos.
2. Vistas DRF delgadas: validan entrada, invocan un servicio y serializan salida.
3. Efectos secundarios entre módulos se publican como **eventos de dominio** vía outbox.
4. Dependencias entre módulos verificadas en CI con `import-linter`.
5. Sin abstracciones especulativas: *ports/adapters* solo para integraciones externas.

### 3.3 Base de datos: PostgreSQL autogestionado en Docker sobre EC2

Elegido por Dirección (ADR-012, opción C). Al ser autogestionado, AUXO asume las responsabilidades que un servicio administrado cubriría; cada una tiene un control asignado:

| Responsabilidad | Control |
|---|---|
| **Servidor** | EC2 Graviton `t4g.medium` (2 vCPU, 4 GB) 🔶, Amazon Linux 2023, IMDSv2 obligatorio, sin par de llaves SSH, sin IP pública, *auto-recovery* de EC2 ante fallo de hardware |
| **Imagen** | Imagen propia `auxo-postgres` = `postgres:18` oficial + pgBackRest + pgaudit, construida en CI, escaneada y publicada en ECR; referenciada por *digest* |
| **Contenedor** | Usuario no root, `no-new-privileges`, capacidades mínimas, raíz de solo lectura salvo datos y `/run`, gestionado por `systemd` con reinicio automático |
| **Almacenamiento** | Volumen EBS gp3 dedicado a datos, cifrado con KMS, `DeleteOnTermination=false` |
| **Red** | Subred privada; grupo de seguridad que solo admite 5432 desde `api`, `worker` y migraciones; nombre DNS privado `db.auxo.internal` (Route 53) |
| **Cifrado en tránsito** | `ssl=on`, `pg_hba.conf` solo `hostssl` con `scram-sha-256`; clientes con `sslmode=verify-full` contra CA interna |
| **Roles de BD** | `auxo_owner` (DDL, solo migraciones) · `auxo_app` (DML, sin DDL; sin `UPDATE/DELETE` en auditoría) · `auxo_readonly` (reportes / auditoría). Contraseñas en Secrets Manager |
| **Respaldos y PITR** | pgBackRest a S3: completo semanal, diferencial diario, **archivo continuo de WAL** (`archive_timeout=60s`). Bucket con SSE-KMS, versionado, **Object Lock** (35 días) y acceso solo para el rol de la instancia. Segunda capa: snapshots EBS diarios con AWS Backup (14 días) |
| **Prueba de restauración** | Mensual y automatizada: restaurar en una instancia temporal de staging, verificar conteos y sumas de control, destruirla. Resultado registrado |
| **Parches** | SO: SSM Patch Manager semanal en ventana de mantenimiento. PostgreSQL: versión menor mensual cambiando el *digest* (corte de ~1 min, anunciado) |
| **Auditoría de BD** | pgaudit para DDL, cambios de roles y conexiones; logs a CloudWatch |
| **Monitoreo** | CloudWatch Agent: disco, memoria, CPU. Alarmas: disco > 75 %, antigüedad del último respaldo > 26 h, retraso de archivo de WAL > 5 min, conexiones fallidas, instancia caída |
| **Disponibilidad** | Una instancia (riesgo aceptado, ADR-012). Fase posterior: réplica en *streaming* en otra zona |

**Objetivos de recuperación 🔶:** RPO ≤ 1–5 min (WAL continuo) · RTO ≤ 2 h (nueva instancia por Terraform + restauración pgBackRest).
**Salida futura:** al ser PostgreSQL estándar, migrar a RDS es un procedimiento de *dump/restore* o replicación lógica, sin cambios de código.

Convenciones de modelo: UUID v7, `company_id` obligatorio, concurrencia optimista (`version`), `SELECT … FOR UPDATE` en transiciones críticas, restricciones `UNIQUE`/`CHECK`/FK en base de datos, migraciones versionadas ejecutadas por una tarea ECS dedicada antes del despliegue.

## 4. Procesamiento asíncrono y automatización

```mermaid
sequenceDiagram
  participant U as Usuario
  participant API as api
  participant DB as PostgreSQL
  participant Q as SQS
  participant W as worker
  U->>API: Aprobar estimación
  API->>DB: BEGIN · cambio de estado · INSERT outbox_event · COMMIT
  API-->>U: 200 OK
  API->>Q: on_commit → enviar mensaje (id del evento)
  Q->>W: Recibir mensaje (long polling)
  W->>DB: ¿evento ya procesado por este manejador? (idempotencia)
  W->>W: Ejecutar manejadores (notificar, recalcular, alertar)
  W->>DB: Marcar procesado · borrar mensaje
  Note over Q,W: Reintentos por visibilidad; tras 5 fallos → DLQ + alarma
```

- **Transactional Outbox:** el evento se guarda en la misma transacción que el cambio de negocio.
- **Barrido de respaldo:** cada 5 min se reenvían eventos no despachados (cubre fallos entre `COMMIT` y envío).
- **Idempotencia:** tabla `processed_event` con clave única (evento, manejador).
- **Trabajos programados:** EventBridge Scheduler publica mensajes en SQS (no hay endpoints HTTP internos expuestos):
  - Cada 5 min: barrido del outbox.
  - Cada hora: evaluar umbrales de consumo, vencimientos y escalamientos.
  - Diario (laborable, 7:00 hora Bogotá): resumen ejecutivo y recordatorio de horas sin registrar (respetando la zona horaria de cada persona).
- **Cola de mensajes fallidos (DLQ)** con alarma; reprocesamiento manual auditado.

## 5. Autenticación entre servicios

- `web` → `api`: tráfico por ECS Service Connect dentro de la VPC; el grupo de seguridad de `api` solo admite tráfico de `web`.
- Además, `web` adjunta una **aserción de servicio** (JWT de vida corta, 5 min) firmada con una clave asimétrica de **KMS** que nunca sale de KMS. `api` la verifica con la clave pública (`iss`, `aud`, `exp`). Sin secretos compartidos.
- `worker` no expone puertos; solo consume SQS con su rol IAM.

## 6. Integraciones

| Integración | Fase | Mecanismo | Alcance OAuth |
|---|---|---|---|
| Google OIDC (login) | MVP | Authorization Code + PKCE, servidor | `openid email profile` |
| Gmail (envío de notificaciones) | MVP | Buzón dedicado `notificaciones@auxo.co` 🔶, token de actualización en Secrets Manager | `gmail.send` únicamente |
| Slack | 2 | App de Slack con bot token | `chat:write` mínimo |
| Jira | 2 | API REST con token de servicio | Solo lectura inicialmente |
| Calendar | 2 | Publicar ausencias aprobadas en un calendario compartido "Ausencias del equipo" 🔶, propiedad del buzón dedicado. Solo nombre, franja y "No disponible"; nunca categoría ni motivo (dato Restringido) | `calendar.events` 🔶, solo para el buzón dedicado; sin delegación de dominio |
| Directory | 2 | Detección de cuentas suspendidas | Sin delegación de dominio salvo ADR aprobado |
| Gmail lectura / WhatsApp | 3 / ? | Requiere evaluación de amenazas previa | — |

Todas las integraciones pasan por `integrations/` con timeouts, reintentos con backoff, *allowlist* de hosts de salida (prevención de SSRF) y auditoría. Salida a Internet solo por NAT Gateway; grupos de seguridad limitan salida a 443.

## 7. Cuentas y entornos

AWS Organizations con cuentas separadas (aislamiento de IAM, red, secretos y facturación):

| Cuenta | Uso | Datos |
|---|---|---|
| `auxo-management` | Organización, facturación, IAM Identity Center | — |
| `auxo-os-staging` | Staging, despliegue automático desde `main` | Sintéticos |
| `auxo-os-prod` | Producción, despliegue con aprobación manual | Reales |
| Local | Docker Compose (misma imagen `auxo-postgres`) | Sintéticos |

- **Acceso humano a AWS:** IAM Identity Center federado con Google Workspace (SAML), MFA heredado, permisos temporales. Sin usuarios IAM con llaves de acceso.
- **Políticas de control (SCP):** restringir regiones a `us-east-1`, prohibir S3 público, exigir IMDSv2, prohibir creación de llaves de acceso de usuarios IAM, impedir desactivar CloudTrail/GuardDuty.
- **Detección:** CloudTrail (organización), GuardDuty, VPC Flow Logs (muestreo), alertas de presupuesto.

## 8. CI/CD (GitHub Actions + OIDC hacia AWS)

```
PR  → lint (ruff, eslint) → tipos (mypy estricto, tsc strict) → pruebas unitarias e integración (Postgres efímero en Docker)
    → pruebas de autorización (matriz roles × sociedades) → SAST (Semgrep, Bandit)
    → dependencias (pip-audit, osv-scanner) → secretos (gitleaks) → IaC (Checkov) → escaneo de imágenes (Trivy)
    → revisión de código obligatoria (1 aprobación; 2 si toca access/, identity/, pricing/ o infra/)

main → build de imágenes (web, api, auxo-postgres) → push a ECR (scan on push, tags inmutables) → deploy staging
     → tarea de migraciones → smoke tests → [aprobación manual] → producción (mismo digest)
```

- GitHub asume un rol IAM mediante OIDC, restringido al repositorio y al entorno. Sin llaves de AWS en GitHub.
- Ramas protegidas, `CODEOWNERS` para módulos sensibles, dependencias fijadas con hash.
- Despliegue de ECS con *rolling update* y *circuit breaker* (reversión automática si fallan los health checks).

## 9. Infraestructura como código

Terraform, estado remoto en S3 (versionado, cifrado) con bloqueo nativo de S3. Estructura:

```
infra/terraform/
  modules/  network · ecs-service · postgres-ec2 · backups · sqs · scheduler · secrets-kms · alb-waf · monitoring · github-oidc
  envs/     staging/ · prod/
```

La instancia de base de datos se define íntegramente en Terraform + `cloud-init` (instalación de Docker, montaje del volumen, unidad `systemd`, agente de CloudWatch, configuración de pgBackRest). No se configura a mano.

## 10. Observabilidad y operación

- Logs estructurados JSON con `request_id`, `user_id` (UUID, nunca correo), `company_id`. Sin PII ni secretos en logs.
- Alarmas: errores 5xx, latencia p95, mensajes en DLQ, outbox atascado > 15 min, accesos denegados anómalos, alarmas de base de datos (§3.3).
- Runbooks documentados: restauración de base de datos, rotación de secretos, respuesta a incidente de cuenta comprometida.

## 11. Costo estimado 🔶 (a validar con AWS Pricing Calculator)

| Recurso | Producción (USD/mes aprox.) |
|---|---|
| EC2 `t4g.medium` + EBS 50 GB gp3 | 30–35 |
| Respaldos (S3 + snapshots EBS) | 3–8 |
| ECS Fargate ARM (web 0,5 vCPU · api 0,5 vCPU · worker 0,25 vCPU, 24/7) | 35–45 |
| Application Load Balancer | 18–25 |
| AWS WAF (Web ACL + reglas administradas) | 10–15 |
| NAT Gateway (una zona) | 33–40 |
| Secrets Manager, KMS, SQS, EventBridge, CloudWatch, GuardDuty, CloudTrail | 15–25 |
| **Total producción** | **~145–190** |

Staging con tamaños mínimos y tareas detenidas fuera de horario: ~50–70 USD/mes. El ahorro de la base autogestionada frente a RDS (~30–60 USD/mes) se compensa con tiempo de operación del equipo (parches, monitoreo, pruebas de restauración).

## 12. Estructura de los repositorios

Dos repositorios privados, clonados uno al lado del otro en `auxo-os/`:

```
auxo-os/
  backend/            repo auxo-os-backend
    src/auxo/<módulo>/, tests/   Django + DRF
    infra/
      terraform/
      docker/postgres/  Dockerfile de auxo-postgres, configuración de pgBackRest
    docs/               documentos + ADR + runbooks
    docker-compose.yml  entorno local completo (toma el frontend de ../frontend)
    .github/workflows/  CI del api y de la imagen de PostgreSQL
  frontend/           repo auxo-os-frontend
    src/app, src/components, src/lib   Next.js (BFF)
    design/             generador del sistema de diseño
    .github/workflows/  CI de la web
```

Un cambio que toca api y web se hace en ambos repositorios: primero el api (compatible con la web actual) y después la web.

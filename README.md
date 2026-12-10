# AUXO OS

Plataforma de gestión y automatización empresarial de AUXO Consulting.

**Fase actual:** 4 — Fundaciones técnicas (en curso). Siguiente: Fase 5, MVP "De la solicitud a la entrega".

## Qué hay construido

| Área | Estado |
|---|---|
| Inicio de sesión con Google Workspace (OIDC + PKCE, validación completa del ID token, alta previa obligatoria) | ✅ |
| Sesiones de servidor (token opaco, solo se guarda su hash, expiración por inactividad y absoluta, revocación) | ✅ |
| Identidad de servicio web → api (JWT ES256 firmado; en AWS lo firma KMS) | ✅ local · ⏳ firmante KMS |
| Roles CEO, CTO, Project, Desarrollador, QA, Diseño, DevOps, Admin. plataforma, con alcance global/sociedad/proyecto | ✅ |
| Reglas: sin autoasignación, solo el CEO otorga roles privilegiados, nunca cero CEO, reautenticación para cambiar roles | ✅ |
| Usuarios: invitación (solo dominio corporativo), suspensión/desactivación con cierre inmediato de sesiones | ✅ |
| Auditoría append-only (bloqueada en la base de datos) | ✅ |
| Outbox transaccional con consumo idempotente | ✅ · ⏳ publicador SQS y worker |
| Frontend: login, inicio, administración de usuarios y roles, CSP con nonce, protección CSRF | ✅ |
| PostgreSQL 18 en Docker (imagen `auxo-postgres` con pgaudit y pgBackRest) | ✅ local · ⏳ EC2 |
| CI: lint, tipos, pruebas, SAST, dependencias, secretos, escaneo de imágenes | ✅ definido · ⏳ primer run en GitHub |
| **Fase 5 · Entrega:** clientes, proyectos, registro de solicitudes (canal de origen), ciclo de estados con separación de funciones, historial, concurrencia optimista (`If-Match`) | ✅ |
| **Admin de Django (Unfold)** en `/admin/`: solo CEO y CTO globales, login con Google, inlines, todas las escrituras por los servicios (mismas reglas y auditoría), sin borrados — ver ADR-013 | ✅ |
| TEMPORAL: login con correo y contraseña, solo local y apagado por defecto (ADR-014) | ✅ |
| Fase 5 · Precios: tarifas, política de margen, estimación y aprobación | ⏳ siguiente |
| Fase 5 · Administración (solo CEO y CTO): empleados con estado operativo, carga asignada, horas off y por reponer; ficha (cargo, área, contacto, ingreso, contrato) y foto (avatar visible en toda la plataforma); roles; costo por hora con historial y asignación a proyectos (otorga y revoca el acceso) | ✅ |
| Fase 5 · Alertas de capacidad, horas reales por proyecto | ⏳ |
| Infraestructura AWS con Terraform | ⏳ (por ahora se trabaja en local) |

## Estructura

AUXO OS vive en dos repositorios que se clonan uno al lado del otro:

```
auxo-os/
├── backend/    repo auxo-os-backend · este: api Django 5 + DRF y lo que levanta la plataforma
│   ├── src/auxo/<módulo>/, tests/
│   ├── docker-compose.yml   db + api + web (toma el frontend de ../frontend)
│   ├── infra/      Docker de PostgreSQL y Terraform
│   ├── docs/       descubrimiento, arquitectura, seguridad, modelo de datos, contratos, ADR
│   └── scripts/    preparación del entorno local
└── frontend/   repo auxo-os-frontend · web Next.js 16, BFF: la única puerta hacia el api
    └── design/     generador del sistema de diseño
```

```bash
mkdir auxo-os && cd auxo-os
git clone git@github.com:<cuenta>/auxo-os-backend.git backend
git clone git@github.com:<cuenta>/auxo-os-frontend.git frontend
cd backend
```

## Desarrollo local

Requisitos: Docker Desktop y Python 3.13. Node.js no es necesario (el frontend se compila en Docker). Todos los comandos se ejecutan desde `backend/`.

```bash
./scripts/dev-setup.sh                       # genera .env con secretos locales aleatorios
docker compose up -d --build                 # db + api + web  (AUXO_WEB_PORT=3100 si el 3000 está ocupado)
docker compose exec api python manage.py migrate
docker compose exec api python manage.py bootstrap --ceo-email tu.correo@auxo.co --ceo-name "Tu nombre"
```

Para iniciar sesión con Google, cree una credencial OAuth "Web application" en la consola de Google Cloud del dominio `auxo.co` con la URI de redirección `http://localhost:<AUXO_WEB_PORT>/auth/callback` (por defecto 3000), y complete `GOOGLE_OIDC_CLIENT_ID` y `GOOGLE_OIDC_CLIENT_SECRET` en `.env`.

### Admin (CEO y CTO)

`http://localhost:8000/admin/`. Con credenciales de Google, agregue también la URI `http://localhost:8000/admin/oidc/callback` a la credencial OAuth y `GOOGLE_OIDC_ADMIN_REDIRECT_URI` en `.env`. Sin credenciales (solo local):

```bash
docker compose exec api python manage.py admin_dev_link --email tu.correo@auxo.co   # enlace de un solo uso, 5 min
```

### TEMPORAL: entrar con correo y contraseña (solo local, ADR-014)

Mientras no haya credenciales de Google: ponga `AUXO_PASSWORD_LOGIN=true` en `.env`, reinicie (`docker compose up -d --force-recreate api web`) y asigne la contraseña (se pide por teclado):

```bash
docker compose exec api python manage.py set_local_password --email tu.correo@auxo.co
```

Aparece el formulario en `http://localhost:<AUXO_WEB_PORT>/login` y en `http://localhost:8000/admin/`. Para retirarlo: `AUXO_PASSWORD_LOGIN=false` y `set_local_password --email … --clear`.

### Pruebas y verificaciones del backend

```bash
python3 -m venv .venv && .venv/bin/pip install --require-hashes -r requirements-dev.txt
set -a && source .env && set +a && export DB_HOST=localhost
.venv/bin/pytest            # pruebas (incluye matriz de autorización por rol)
.venv/bin/mypy src          # tipos estrictos
.venv/bin/ruff check src tests
PYTHONPATH=src .venv/bin/lint-imports
.venv/bin/bandit -q -r src -x src/auxo/config/settings_test.py
.venv/bin/pip-audit -r requirements.txt
```

## Documentación

| Documento | Contenido |
|---|---|
| [01 — Descubrimiento](docs/01-descubrimiento.md) | Hechos confirmados, proceso AS-IS, matriz de priorización, alcance del MVP, preguntas abiertas |
| [02 — Arquitectura](docs/02-arquitectura.md) | Componentes, despliegue en AWS, base de datos autogestionada, módulos, asincronía, CI/CD, costos |
| [03 — Seguridad](docs/03-seguridad.md) | Autenticación, sesiones, autorización, multiempresa, amenazas, controles ASVS / ISO 27001 |
| [04 — Modelo de datos](docs/04-modelo-datos.md) | Entidades, restricciones, estados |
| [05 — Contratos API](docs/05-contratos-api.md) | Convenciones e inventario de endpoints |
| [06 — Decisiones (ADR)](docs/06-decisiones-arquitectura.md) | Decisiones arquitectónicas y alternativas descartadas |

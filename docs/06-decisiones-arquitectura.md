# 06 — Registro de decisiones de arquitectura (ADR)

Estados: **Propuesta** (pendiente de aprobación) · **Aceptada** · **Reemplazada**.

---

## ADR-001 — Monolito modular Django + Next.js como BFF
**Estado:** Propuesta
**Contexto:** equipo pequeño, un dominio en descubrimiento, prioridad en mantenibilidad.
**Decisión:** un backend Django con módulos de frontera explícita (verificada con `import-linter`) y un frontend Next.js que actúa como BFF. Sin microservicios.
**Consecuencias:** despliegue y transacciones simples; los módulos podrán extraerse si un día lo justifican la carga o el equipo. Requiere disciplina en las fronteras.

## ADR-002 — Autenticación OIDC en el backend y sesión opaca de servidor
**Estado:** Reemplazada por ADR-016 (2026-12-03) en lo relativo a la sesión. El login OIDC en el backend sigue vigente.
**Contexto:** no exponer tokens al navegador; el backend debe ser la autoridad.
**Decisión:** Django ejecuta Authorization Code + PKCE con Google, valida el ID token y crea una sesión de servidor (se guarda el hash). El BFF guarda solo una cookie `__Host-` HttpOnly con el token opaco. No se usan JWT de sesión.
**Alternativas descartadas:** JWT en el navegador (difícil de revocar, riesgo XSS); NextAuth con decisiones en el frontend (dispersa la autoridad).
**Consecuencias:** revocación inmediata; una consulta a BD por petición (aceptable para el volumen previsto; se puede cachear).

## ADR-003 — Backend privado: subred privada + aserción de servicio firmada con KMS
**Estado:** Propuesta
**Decisión:** `api` en subredes privadas, sin exposición en el ALB; su grupo de seguridad solo admite tráfico de `web` (ECS Service Connect). `web` adjunta un JWT de 5 min firmado con una clave asimétrica de KMS; `api` lo verifica.
**Alternativas descartadas:** mTLS con AWS Private CA (≈ 400 USD/mes); secreto compartido (difícil de rotar, se puede filtrar).
**Consecuencias:** dos barreras independientes (red e identidad) sin secretos compartidos.

## ADR-004 — Autorización: RBAC con alcance, permisos en código y selectores obligatorios
**Estado:** Propuesta
**Decisión:** roles asignados con alcance (global, sociedad, departamento, proyecto); permisos definidos en código; punto único de decisión `authorize()` y selectores con alcance para toda consulta; `DenyAll` por defecto en DRF.
**Consecuencias:** cambios de permisos pasan por revisión de código; pruebas matriciales obligatorias.

## ADR-005 — Multiempresa con `company_id` y FK compuestas
**Estado:** Propuesta
**Decisión:** una sola base de datos, columna `company_id` obligatoria y claves foráneas compuestas para impedir mezclas entre sociedades. RLS de PostgreSQL se evalúa en fase 2.
**Alternativas descartadas:** un esquema o una base por sociedad (complejidad y costo sin beneficio para 2 sociedades con usuarios compartidos).

## ADR-006 — Asincronía con Transactional Outbox + SQS + EventBridge Scheduler
**Estado:** Propuesta
**Decisión:** eventos escritos en `outbox_event` en la misma transacción; envío a SQS tras el commit; `worker` en ECS consume con idempotencia; barrido cada 5 min; DLQ con alarma. Los trabajos programados son mensajes de EventBridge Scheduler a la misma cola.
**Alternativas descartadas:** Celery + Redis (otro servidor que administrar); Lambda (segunda forma de empaquetar y desplegar el mismo código).

## ADR-007 — Dinero en `NUMERIC` con moneda por sociedad, sin conversión en el MVP
**Estado:** Propuesta
**Decisión:** montos `NUMERIC(14,2)` + código ISO 4217. Cada proyecto tiene una moneda fija. No se convierten monedas en el MVP; los reportes consolidados se presentan por moneda.
**Consecuencias:** evita errores de redondeo y de tipo de cambio; la consolidación USD/COP queda para el módulo financiero.

## ADR-008 — Correo saliente con buzón dedicado y `gmail.send`, sin delegación de dominio
**Estado:** Propuesta
**Decisión:** cuenta `notificaciones@auxo.co` 🔶, consentimiento OAuth único con alcance `gmail.send`, token de actualización en AWS Secrets Manager con rotación documentada.
**Alternativas descartadas:** delegación de autoridad sobre todo el dominio (privilegio excesivo, prohibido por el prompt maestro salvo aprobación expresa).

## ADR-009 — Cloud SQL zonal con PITR
**Estado:** Reemplazada por ADR-012

## ADR-010 — Sin lectura de correo, WhatsApp ni IA en el MVP
**Estado:** Propuesta
**Decisión:** el MVP se alimenta con registro manual de solicitudes. La lectura de Gmail, la entrada por WhatsApp (solo vía WhatsApp Business Platform oficial) y el resumen automático con IA se diseñarán en fases posteriores, cada una con evaluación de amenazas y aprobación previa.
**Consecuencias:** el MVP es menos "mágico" pero acota el riesgo sobre datos de clientes; establece primero el modelo de datos que esas automatizaciones necesitarán.

## ADR-011 — Región `us-east-1` 🔶
**Estado:** Propuesta — validar con asesoría legal
**Decisión:** desplegar en AWS `us-east-1` (menor costo, latencia aceptable desde América).
**Pendiente:** requisitos de transferencia internacional de datos personales de contratistas en distintos países.

## ADR-012 — AWS como nube; PostgreSQL autogestionado en Docker sobre EC2
**Estado:** Aceptada por Dirección (2026-11-13)
**Contexto:** Dirección decidió centralizar la base de datos en AWS con Docker (opción C).
**Decisión:**
- Toda la plataforma en AWS (`us-east-1`): ECS Fargate para `web`, `api` y `worker`; ALB + WAF; SQS; EventBridge Scheduler; Secrets Manager; KMS; S3.
- PostgreSQL 18 en un contenedor Docker (imagen propia `auxo-postgres`) sobre una instancia EC2 dedicada, en subred privada, con los controles compensatorios de [02-arquitectura.md §3.3](02-arquitectura.md).
- Google Workspace se mantiene como proveedor de identidad y de APIs.
**Alternativas consideradas:** RDS PostgreSQL (recomendada originalmente; mayor costo, menor carga operativa); arquitectura híbrida Google Cloud + AWS (descartada).
**Riesgos aceptados:**
1. **Disponibilidad:** una sola instancia. Ante fallo del servidor o de la zona, la plataforma queda fuera de servicio hasta la recuperación (RTO ≤ 2 h; *auto-recovery* de EC2 cubre fallos de hardware en minutos).
2. **Operación:** parches, monitoreo, respaldos y pruebas de restauración son responsabilidad de AUXO. Requiere un responsable nombrado 🔶.
3. **Seguridad del servidor:** superficie mayor que un servicio administrado; mitigada con red privada, SSM sin SSH, IMDSv2, imagen escaneada, parches semanales, pgaudit y GuardDuty.
**Condiciones de revisión:** migrar a RDS o agregar réplica si AUXO OS pasa a ser crítico para facturación, si falla una prueba de restauración o si la operación consume más de ~4 h/mes.

## ADR-013 — Admin de Django (Unfold) para CEO y CTO
**Estado:** Aceptada por Dirección (2026-11-13)
**Contexto:** Dirección quiere un panel de administración con inlines para consultar y editar datos relacionados, de uso exclusivo de CEO y CTO.
**Decisión:**
- `django.contrib.admin` con tema **Unfold**, en el módulo `auxo.backoffice` (capa de presentación; ningún módulo depende de él — contrato de import-linter).
- **Acceso:** solo usuarios activos con rol CEO o CTO de alcance **global**, verificado en cada petición contra `access.policy`. Sin contraseñas: login con Google Workspace (mismo OIDC + PKCE, intentos marcados por propósito `APP`/`ADMIN` no intercambiables). Sesión propia (`auxo_admin_session`, path `/admin/`, 8 h, se cierra con el navegador), CSRF activo.
- **"Todo editable", con las mismas reglas:** cada guardado llama a los servicios del módulo (roles, estado de usuarios, clientes, proyectos, transiciones de funcionalidades), con concurrencia optimista, auditoría y eventos. Si un servicio rechaza, se revierte todo y se muestra el motivo. Otorgar/revocar roles exige login de menos de 15 min.
- **Sin borrados** (se desactiva, cancela o revoca). Auditoría y eventos solo de consulta (la base de datos impide modificar la auditoría).
- **CTO:** mismos permisos que en la plataforma; no ve auditoría, eventos, costos, tarifas, márgenes ni precios al cliente (campos sensibles ocultos por permiso).
- **Desarrollo local:** comando `admin_dev_link` (enlace de un solo uso, 5 min, solo hash guardado) disponible únicamente con `AUXO_ENV=local` y `DEBUG`; la ruta no existe en otros entornos.
**Pendiente para AWS:** publicar `/admin/` en un host separado (p. ej. `admin.auxo.co`) en el ALB con WAF y lista de IPs permitidas; tomar la IP del cliente del encabezado del ALB; registrar la URI de redirección del admin en la credencial OAuth.
**Riesgo aceptado:** el admin es una segunda interfaz de escritura; se mitiga reutilizando los servicios y con pruebas que verifican que las reglas se aplican también aquí.


## ADR-014 — TEMPORAL: login con correo y contraseña en desarrollo local
**Estado:** Aceptada por Dirección (2026-11-13) · **Temporal** — se retira cuando funcione el login con Google.
**Contexto:** aún no hay credenciales OAuth de Google y Dirección quiere seguir construyendo funcionalidades.
**Decisión:**
- Interruptor `AUXO_PASSWORD_LOGIN` (apagado por defecto). La api **se niega a arrancar** si se activa fuera de `AUXO_ENV=local`/`test`; con el interruptor apagado, las rutas responden 404.
- Plataforma: `POST /api/v1/auth/password/login` crea la misma sesión de servidor que el login de Google (mismas expiraciones, revocación y reautenticación). El BFF (`/auth/password`) solo muestra el formulario con `AUXO_PASSWORD_LOGIN=true` y `AUXO_ENV=local`.
- Admin: formulario en `/admin/login/` (POST con CSRF); sigue exigiendo CEO o CTO global.
- Contraseñas solo con hash (hasher de Django), mínimo 12 caracteres y validadores de Django; se asignan con `manage.py set_local_password` (se piden por teclado, nunca por la API ni como argumento). Mensaje genérico y tiempo similar para correo inexistente o clave incorrecta; bloqueo tras 5 fallos por correo durante 15 min; todos los intentos en auditoría.
**Retiro:** apagar el interruptor, ejecutar `set_local_password --clear` para cada usuario y borrar `identity/password_login.py`, sus rutas, el comando y los formularios.
**Riesgo aceptado:** factor de autenticación más débil que Google Workspace (sin MFA), limitado a la máquina local.


## ADR-015 — Documentos de evidencia de reposición de horas en almacenamiento privado
**Estado:** Propuesta (2026-11-13)
**Contexto:** la reposición de horas off admite un documento de evidencia (puede contener datos personales, p. ej. una incapacidad médica). Es el primer archivo que sube un usuario a la plataforma.
**Decisión:**
- Solo PDF, PNG y JPEG, **detectados por firma** (magic bytes), máx. 5 MB; se ignoran la extensión y el `Content-Type` del cliente.
- Clave aleatoria `<usuario>/<uuid7>.<ext>`; el nombre original solo se muestra, saneado. Se guarda el SHA-256 en el registro y en auditoría.
- Nunca se sirve por URL pública: la descarga pasa por el api, que verifica que el solicitante sea el dueño, y responde siempre como adjunto con `nosniff` y `no-store`.
- Si la transacción falla, el archivo se borra (sin huérfanos). Al anular una reposición el archivo se conserva (historial auditado).
- **Local/Docker:** disco en el volumen `evidence` (`/data/evidence`, permisos 700, usuario 10001).
**Pendiente antes de producción:** bucket S3 privado con cifrado SSE-KMS, *Block Public Access*, versionado y política de retención; acceso solo desde el rol de tarea de `api`. Evaluar escaneo antivirus (p. ej. GuardDuty Malware Protection for S3). Límite de tamaño de cuerpo en el ALB/WAF acorde a 5 MB (el BFF ya admite 6 MB en server actions).
**Riesgo aceptado:** en local los archivos no están cifrados en reposo.


## ADR-016 — Tokens JWT de usuario en cookies HttpOnly (reemplaza la sesión opaca de ADR-002)
**Estado:** Aceptada por Dirección (2026-12-03)
**Contexto:** Dirección pidió que el backend emita un token JWT para el frontend con `djangorestframework-simplejwt`, manteniendo la autorización CRUD por usuario. Se evaluaron tres opciones: mantener la sesión opaca (la más simple), JWT en cookie HttpOnly y JWT legible por el JavaScript del navegador. Dirección eligió la segunda.
**Decisión:**
- **Access** JWT ES256 de **5 min** (`iss=auxo-api`, `aud=auxo-web`, `sub`, `jti`, `auth_time`, `sx` = caducidad absoluta, `sid` = sesión). **No lleva roles ni datos personales.** Clave EC P-256 propia (`AUXO_JWT_*`), distinta de la de servicio y de la `SECRET_KEY`.
- **Refresh** de un solo uso, vida de 8 h que se renueva al rotar, con tope absoluto de 7 días (24 h para roles privilegiados), igual que la sesión anterior. De cada refresh solo se guarda el `jti` (tablas `token_blacklist` de simplejwt), nunca el token.
- **Detección de reutilización:** un refresh ya rotado y reutilizado en menos de 30 s se trata como peticiones simultáneas del mismo navegador (prefetch, pestañas). Pasado ese margen se considera robo: se revocan todos los refresh del usuario y se registra `identity.refresh_reuse_detected`.
- **El navegador nunca ve los tokens:** el BFF los guarda en cookies `__Host-auxo_access` y `__Host-auxo_refresh` (HttpOnly, Secure, SameSite=Lax) y envía el access al api como `Authorization: Bearer`, junto con la aserción de servicio (ADR-003, sin cambios). `proxy.ts` renueva el access antes de renderizar cuando le quedan menos de 30 s.
- **Revocación:** el api carga al usuario en cada petición y exige que esté activo, y `authorize()` vuelve a leer los roles. Por eso suspender, desactivar o quitar un rol surte efecto **de inmediato**, aunque el access siga vigente. Suspender o desactivar además borra todos los refresh. El cierre de sesión invalida el refresh, pero el access de ese navegador sigue siendo válido hasta 5 min (la cookie se borra).
- **Reautenticación:** cambiar roles exige `auth_time` de menos de 15 min. Renovar no cuenta como volver a autenticarse.
- Endpoints: `POST auth/refresh` y `POST auth/logout` (ambos con `{"refresh"}`; sin access). El login (Google y contraseña local) devuelve `access`, `refresh`, `access_expires_at`, `refresh_expires_at` y `expires_at`.
**Alternativas descartadas:** mantener la sesión opaca (decisión de Dirección); JWT legible por el JavaScript del navegador (cualquier XSS robaría el token).
**Consecuencias:** quien tenga una sesión abierta debe volver a iniciar sesión una vez. La tabla `identity_session` queda obsoleta y se eliminará en una migración posterior. Ejecutar `manage.py flushexpiredtokens` periódicamente para purgar refresh caducados.
**Pendiente antes de producción:** clave de firma en Secrets Manager (o firmante KMS, como la de servicio), con rotación documentada. Solo el api debe recibir `AUXO_JWT_PRIVATE_KEY_PEM`: hoy en local `web` lee el mismo `.env`.
**Riesgo aceptado:** hasta 5 min de validez del access tras cerrar sesión en un navegador comprometido.


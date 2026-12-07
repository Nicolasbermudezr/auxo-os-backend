# Revisión de código limpio — diciembre 2026

Recorrido completo de `backend/` y `frontend/` con criterios de código limpio: duplicación, nombres, responsabilidades, tamaño de funciones y archivos. Se aplicaron solo arreglos que **no cambian el comportamiento**, verificados con pruebas, lint, tipos y build. Los cambios grandes quedan aquí como propuestas, en orden de prioridad.

## 1. Lo que se hizo

### Estructura del repositorio
- `apps/api` → `backend/` y `apps/web` → `frontend/` (con `git mv`, se conserva el historial).
- Se actualizaron las rutas en:
  - `docker-compose.yml`;
  - CI (`.github/workflows/ci.yml`) y `CODEOWNERS`;
  - `.gitignore`;
  - `design/auxo/generate.py`;
  - el README (nueva sección «Estructura»);
  - `docs/02-arquitectura.md` y `docs/07-sistema-diseno.md`.

### Backend
- **Un solo `NotFound` y un solo `Forbidden`.** Viven en `auxo.core.errors`. Antes había 8 copias (una por módulo).
- **`User.display_name`.** Reemplaza las 20 apariciones de `full_name or email` repartidas en los servicios y serializadores.
- **`private_files.download()`.** Es una sola respuesta de descarga segura (nosniff, CSP `default-src 'none'`, `no-store`) que usan chat, honorarios, peticiones y tiempo libre. Antes cada uno la armaba a mano.
- **Formato uniforme con `ruff format`.** Se aplicó a `src/` y `tests/`; las migraciones quedan excluidas en `pyproject.toml`.
- **Verificación:**
  - ruff: sin hallazgos;
  - mypy strict: sin errores en 133 archivos;
  - import-linter: 20 contratos cumplidos;
  - pytest: todo en verde.

### Frontend
- **`lib/server/download.ts`.** Un solo reenvío de descargas para chat, tiempo libre, honorarios y peticiones; las 4 rutas quedaron de 3 líneas. Los recursos que no se pueden ver responden 404 en vez de 403, así no se revela si existen.
- **`lib/server/forms.ts`.** Validadores compartidos: `uuid`, `optionalUuid`, `optionalDate`, `version`, `amount`, `pick`, `normalizeFx`. Antes cada archivo de acciones tenía su copia.
- **`lib/server/action-result.ts`.** Un solo `Result`/`callApi` para las acciones que no navegan y un solo `redirectWithError` para las que sí. Este último lleva al login cuando el api pide volver a iniciar sesión.
- **`lib/format.ts`.** Nuevos `formatDateTime` y `formatMonth`, que reemplazan formateadores duplicados en 5 archivos.
- **Nombres más claros:**
  - `call` → `runAndReturn` en facturación;
  - se quitaron los alias de importación (`callApi as call`, `pick as read`).
- **Limpieza:** se quitaron una importación sin uso y una directiva de eslint innecesaria.

### Errores corregidos durante la revisión
- **Hilos del chat.** Responder en un hilo rompía la página («This page couldn’t load»). La causa: un `useEffect` sin llaves devolvía el resultado de `scrollIntoView`, y Chrome reciente devuelve ahí una promesa que React intentaba ejecutar como limpieza. Se corrigió ese efecto y el mismo patrón en `modal-button`.
- **Zona horaria.** Las horas del chat y `formatDateTime` no fijaban zona horaria: el servidor (UTC) y el navegador (Colombia) dibujaban horas distintas. Esto causaba un error de hidratación (React #418) en cada carga del chat, y las páginas hechas en el servidor mostraban horas 5 h corridas. Ahora todo se muestra en `America/Bogota`.

## 2. Propuestas (no aplicadas)

### Prioridad alta
1. **Funciones demasiado largas o complejas** (ruff C901/PLR; 19 superan los umbrales):
   - `delivery.import_tasks` (complejidad 17);
   - `task_import.parse_sheet` y `_apply`;
   - `billing.project_audit`;
   - `chat.post_message`;
   - `docs.clean_content`;
   - `team/finance.py:486` (71 sentencias).

   Propuesta: partirlas en pasos con nombre (validar, calcular, guardar, notificar) y cubrir cada paso con pruebas.
2. **Servicios con demasiados argumentos:** `team/services` (14) y `delivery` (11 a 13). Propuesta: un `dataclass` de entrada validado por el serializador.
3. **`chat-shell.tsx:102`.** Actualiza el estado dentro de un efecto, lo que provoca un render en cascada; es el único error de eslint que queda. Propuesta: derivar los no leídos de la conversación abierta al renderizar, sin efecto.

### Prioridad media
4. **Archivos grandes:**
   - Servicios del backend: `chat/services` (981 líneas), `delivery/services` (935), `team/services` (886), `billing/services` (861) y `docs/services` (816). Propuesta: separarlos por subdominio, por ejemplo `chat/services/{messages,channels,directs}.py`.
   - `frontend/src/lib/server/types.ts` (869 líneas). Propuesta: un archivo de tipos por módulo.
   - Componentes: `docs/page-editor` (631 líneas), `chat/conversation` (517), `chat/chat-shell` (435), `requests/[id]/page` (425) y `board/page` (411). Propuesta: extraer los paneles y secciones a componentes propios.
5. **Archivos fuera de lugar.** `admin/users/team-actions.ts` y `team-forms.tsx` pertenecen a Finanzas › Equipo (`finance/team/`).
6. **Formatos de horas duplicados.** Tablero, horas de tarea y facturación tienen su propio formato de horas; deberían usar `formatHours` de `lib/format.ts`.

### Prioridad baja
7. **Parámetros `ip` sin uso** en `chat/services` (2 funciones).
8. **Hallazgos sueltos de ruff:** C420 en `identity/serializers` e `intake/services`; RET504 en `delivery/services:557`.
9. **`notFound()` responde HTTP 200** (con la marca de 404) cuando la página ya empezó a transmitirse. Afecta a toda la app; es el comportamiento de Next con streaming. Propuesta: validar el acceso antes de que empiece la transmisión, en el layout o en `proxy.ts`, si se necesita un 404 real.

## 3. Tareas de entorno pendientes
- **Recrear el entorno virtual del backend.** Sus comandos (`pytest`, `mypy`, …) apuntan a la ruta vieja `apps/api`:

  ```
  cd backend && rm -rf .venv && python3 -m venv .venv && .venv/bin/pip install -r requirements.txt -r requirements-dev.in
  ```

  Mientras tanto, se pueden usar `.venv/bin/python -m pytest|mypy|ruff`.
- **Actualizar el intérprete de Python en el editor:** `backend/.venv`.
- **Carpeta `apps/` vacía.** Solo tiene un `.DS_Store` y se puede borrar.

> **Actualización (mismo día):** después de esta revisión el código se separó en dos repositorios, `auxo-os-backend` y `auxo-os-frontend` (ver la sección 12 de `02-arquitectura.md`). Las rutas `frontend/…` de este documento corresponden al repositorio del frontend.

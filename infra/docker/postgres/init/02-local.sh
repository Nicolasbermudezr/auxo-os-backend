#!/bin/bash
# Solo entorno local: asigna contraseñas de desarrollo y permite al propietario crear la BD de pruebas.
# Nunca se ejecuta en AWS (la instancia de producción no monta este script).
set -euo pipefail
if [ "${AUXO_LOCAL_DEV:-}" != "1" ]; then
  echo "02-local.sh omitido (AUXO_LOCAL_DEV != 1)"
  exit 0
fi
psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" <<SQL
ALTER ROLE auxo_owner PASSWORD '${LOCAL_DB_OWNER_PASSWORD}' CREATEDB;
ALTER ROLE auxo_app PASSWORD '${LOCAL_DB_APP_PASSWORD}';
SQL

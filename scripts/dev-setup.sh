#!/usr/bin/env bash
# Genera .env local con secretos aleatorios y un par de claves para la aserción de servicio.
# No sobrescribe un .env existente.
set -euo pipefail
cd "$(dirname "$0")/.."

if [ -f .env ]; then
  echo ".env ya existe; no se modifica."
  exit 0
fi

rand() { python3 -c "import secrets; print(secrets.token_urlsafe(32))"; }
priv=$(openssl ecparam -name prime256v1 -genkey -noout | openssl pkcs8 -topk8 -nocrypt)
pub=$(printf '%s\n' "$priv" | openssl ec -pubout 2>/dev/null)
# Par independiente para firmar los JWT de usuario (ADR-016).
jwt_priv=$(openssl ecparam -name prime256v1 -genkey -noout | openssl pkcs8 -topk8 -nocrypt)
jwt_pub=$(printf '%s\n' "$jwt_priv" | openssl ec -pubout 2>/dev/null)
oneline() { printf '%s' "$1" | awk '{printf "%s\\n", $0}'; }

owner_pw=$(rand)
sed \
  -e "s|^DJANGO_SECRET_KEY=.*|DJANGO_SECRET_KEY=$(rand)|" \
  -e "s|^LOCAL_DB_SUPERUSER_PASSWORD=.*|LOCAL_DB_SUPERUSER_PASSWORD=$(rand)|" \
  -e "s|^LOCAL_DB_OWNER_PASSWORD=.*|LOCAL_DB_OWNER_PASSWORD=${owner_pw}|" \
  -e "s|^LOCAL_DB_APP_PASSWORD=.*|LOCAL_DB_APP_PASSWORD=$(rand)|" \
  -e "s|^DB_PASSWORD=.*|DB_PASSWORD=${owner_pw}|" \
  -e "s|^AUXO_SERVICE_PUBLIC_KEY_PEM=.*|AUXO_SERVICE_PUBLIC_KEY_PEM=\"$(oneline "$pub")\"|" \
  -e "s|^AUXO_SERVICE_PRIVATE_KEY_PEM=.*|AUXO_SERVICE_PRIVATE_KEY_PEM=\"$(oneline "$priv")\"|" \
  -e "s|^AUXO_JWT_PRIVATE_KEY_PEM=.*|AUXO_JWT_PRIVATE_KEY_PEM=\"$(oneline "$jwt_priv")\"|" \
  -e "s|^AUXO_JWT_PUBLIC_KEY_PEM=.*|AUXO_JWT_PUBLIC_KEY_PEM=\"$(oneline "$jwt_pub")\"|" \
  .env.example > .env
chmod 600 .env
echo ".env creado. Complete GOOGLE_OIDC_CLIENT_ID y GOOGLE_OIDC_CLIENT_SECRET para iniciar sesión."

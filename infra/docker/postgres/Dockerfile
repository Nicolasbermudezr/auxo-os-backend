# Imagen auxo-postgres: PostgreSQL 18 oficial + pgaudit + pgBackRest.
# En CI se reemplaza la etiqueta por el digest (@sha256:...) y se escanea antes de publicarse en ECR.
FROM postgres:18-bookworm

RUN apt-get update \
 && apt-get install -y --no-install-recommends postgresql-18-pgaudit pgbackrest \
 && rm -rf /var/lib/apt/lists/*

COPY postgresql.conf /etc/postgresql/postgresql.conf
COPY init/ /docker-entrypoint-initdb.d/

USER postgres
CMD ["postgres", "-c", "config_file=/etc/postgresql/postgresql.conf"]

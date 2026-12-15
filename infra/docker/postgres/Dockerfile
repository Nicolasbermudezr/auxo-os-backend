# Imagen auxo-postgres: PostgreSQL 18 oficial + pgaudit + pgBackRest.
# Imagen base fijada por digest; Dependabot propone las actualizaciones. Se escanea antes de publicarse en ECR.
FROM postgres:19-bookworm@sha256:f8b826440669ad283328d2ac8326682539eddd91867904ad5abf4ec19269d241

RUN apt-get update \
 && apt-get install -y --no-install-recommends postgresql-18-pgaudit pgbackrest \
 && rm -rf /var/lib/apt/lists/*

COPY postgresql.conf /etc/postgresql/postgresql.conf
COPY init/ /docker-entrypoint-initdb.d/

USER postgres
CMD ["postgres", "-c", "config_file=/etc/postgresql/postgresql.conf"]

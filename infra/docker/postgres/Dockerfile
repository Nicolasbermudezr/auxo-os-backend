# Imagen auxo-postgres: PostgreSQL 18 oficial + pgaudit + pgBackRest.
# Imagen base fijada por digest; Dependabot propone las actualizaciones. Se escanea antes de publicarse en ECR.
FROM postgres:18-bookworm@sha256:e742a2668255221388004f3a42b6150a2103f5054ab3a4a93ae9e4f01e551c35

RUN apt-get update \
 && apt-get install -y --no-install-recommends postgresql-18-pgaudit pgbackrest \
 && rm -rf /var/lib/apt/lists/*

COPY postgresql.conf /etc/postgresql/postgresql.conf
COPY init/ /docker-entrypoint-initdb.d/

USER postgres
CMD ["postgres", "-c", "config_file=/etc/postgresql/postgresql.conf"]

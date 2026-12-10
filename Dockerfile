# Imagen de producción de api y worker. Usuario no root, sin herramientas de compilación en la capa final.
# En CI la imagen base se fija por digest (@sha256:...).
FROM python:3.13-slim-bookworm AS build
ENV PIP_DISABLE_PIP_VERSION_CHECK=1 PIP_NO_CACHE_DIR=1
WORKDIR /build
COPY requirements.txt .
RUN python -m venv /venv && /venv/bin/pip install --no-deps -r requirements.txt

FROM python:3.13-slim-bookworm
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 PATH="/venv/bin:$PATH" DJANGO_SETTINGS_MODULE=auxo.config.settings
RUN groupadd --system --gid 10001 auxo && useradd --system --uid 10001 --gid auxo --no-create-home auxo
COPY --from=build /venv /venv
WORKDIR /app
COPY --chown=root:root manage.py ./
COPY --chown=root:root src ./src
ENV PYTHONPATH=/app/src
# Estilos y scripts del admin (servidos por WhiteNoise). Valores ficticios: collectstatic no usa secretos ni BD.
RUN AUXO_ENV=test DJANGO_SECRET_KEY=collectstatic-only DB_PASSWORD=unused \
    python manage.py collectstatic --noinput --verbosity 0
# Evidencias de reposición de horas (solo desarrollo/local; en AWS van a S3 privado, ADR-015).
RUN mkdir -p /data/evidence && chown 10001:10001 /data/evidence && chmod 700 /data/evidence
ENV AUXO_EVIDENCE_ROOT=/data/evidence
USER 10001
EXPOSE 8000
# Modo por defecto: api. El worker usa el mismo artefacto con otro comando (Fase 5).
# El log de acceso registra la ruta sin query string (%(U)s y no %(r)s): el callback OIDC del admin lleva `code`
# y `state` en la query, y no deben quedar en los logs.
CMD ["gunicorn", "auxo.config.wsgi:application", "--bind", "0.0.0.0:8000", "--workers", "3", "--timeout", "30", "--access-logfile", "-", "--access-logformat", "%(h)s %(t)s \"%(m)s %(U)s %(H)s\" %(s)s %(b)s %(M)sms"]

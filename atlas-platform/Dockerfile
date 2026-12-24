ARG BASE_IMAGE=atlas-poly:sso
FROM ${BASE_IMAGE}
WORKDIR /app
COPY apps/api/requirements.txt /app/requirements.txt
ARG INSTALL_DEPS=0
RUN if [ "$INSTALL_DEPS" = "1" ]; then pip install --no-cache-dir -r /app/requirements.txt; fi
COPY apps /app/apps
COPY pyproject.toml /app/pyproject.toml
ARG DATALOOM_REVISION=development
# The base image may ship a non-root USER; write metadata before dropping privileges.
USER root
RUN python /app/apps/version.py "$DATALOOM_REVISION"
LABEL org.opencontainers.image.revision=$DATALOOM_REVISION
RUN id -u atlas >/dev/null 2>&1 || useradd --create-home --uid 10001 atlas && mkdir -p /var/lib/atlas/storage && chown -R atlas:atlas /app /var/lib/atlas
USER atlas
ENV PYTHONPATH=/app
ENV DATABASE_URL=postgresql+psycopg://atlas:atlas@postgres:5432/atlas_core
ENV ATLAS_STORAGE_ROOT=/var/lib/atlas/storage
EXPOSE 8000
CMD ["uvicorn", "apps.api.main:app", "--host", "0.0.0.0", "--port", "8000"]

# API, worker server, migrations, MLflow publisher and worker agent. Linux arm64. No torch and no training libraries.
# Built without network from wheels that were fetched and checked before: docs/KUBERNETES_RUNBOOK.md.
FROM python@sha256:9c504e2d8eba50b78e60b845f7d93fd7dc10017060e6a462ee09c020cf506876
COPY docker/control-plane/requirements.lock /tmp/requirements.lock
RUN --mount=from=wheels,target=/wheels --network=none python -m pip install --no-cache-dir --disable-pip-version-check \
    --no-index --find-links /wheels --no-deps --require-hashes -r /tmp/requirements.lock && rm /tmp/requirements.lock
COPY backend/tensorramp /opt/tensorramp/backend/tensorramp
COPY ml/tensorramp_ml /opt/tensorramp/ml/tensorramp_ml
COPY migrations /opt/tensorramp/migrations
COPY observability/monitoring_views.sql /opt/tensorramp/observability/
COPY alembic.ini /opt/tensorramp/
ENV PYTHONPATH=/opt/tensorramp/backend:/opt/tensorramp/ml PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /opt/tensorramp
USER 65532:65532

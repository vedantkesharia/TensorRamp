# MLflow 2.22.5 tracking server. Linux arm64. Built without network, like docker/control-plane.
#
# On x86-64 the packages are the ones already locked for AWS, with Python 3.12 (see docs/KUBERNETES_RUNBOOK.md; not built so far):
#   --build-arg BASE=python:3.12-slim-bookworm@sha256:632b142d1919e68b62ff253ce73cec78dc0ea7ae7809f096f50e36311ac3d0b2
#   --build-arg LOCK=deploy/aws/mlflow.lock
ARG BASE=python@sha256:9c504e2d8eba50b78e60b845f7d93fd7dc10017060e6a462ee09c020cf506876
FROM ${BASE}
ARG LOCK=docker/mlflow/requirements.lock
COPY ${LOCK} /tmp/requirements.lock
RUN --mount=from=wheels,target=/wheels --network=none python -m pip install --no-cache-dir --disable-pip-version-check \
    --no-index --find-links /wheels --no-deps --require-hashes -r /tmp/requirements.lock && rm /tmp/requirements.lock
# Refuses requests under a foreign name, as on the local platform. The chart passes it to gunicorn.
COPY backend/tensorramp/mlflow_guard.py /opt/mlflow_guard.py
ENV PYTHONDONTWRITEBYTECODE=1 HOME=/tmp
USER 65532:65532

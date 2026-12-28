# MLflow 2.22.1 tracking server. Linux arm64. Built without network, like docker/control-plane.
FROM python@sha256:9c504e2d8eba50b78e60b845f7d93fd7dc10017060e6a462ee09c020cf506876
COPY docker/mlflow/requirements.lock /tmp/requirements.lock
RUN --mount=from=wheels,target=/wheels --network=none python -m pip install --no-cache-dir --disable-pip-version-check \
    --no-index --find-links /wheels --no-deps --require-hashes -r /tmp/requirements.lock && rm /tmp/requirements.lock
ENV PYTHONDONTWRITEBYTECODE=1 HOME=/tmp
USER 65532:65532

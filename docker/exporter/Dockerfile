# Building downloads three wheels (about 5 MB). The default base is the ARM64 image that docker/cpu-worker uses too. On Linux
# compose.observability.linux.yaml names the same release for both processor families.
ARG BASE=python@sha256:9c504e2d8eba50b78e60b845f7d93fd7dc10017060e6a462ee09c020cf506876
FROM ${BASE}
COPY docker/exporter/requirements.lock /tmp/requirements.lock
RUN python -m pip install --no-cache-dir --disable-pip-version-check --no-deps --only-binary=:all: --require-hashes \
    -r /tmp/requirements.lock
# Only the exporter: no scheduler, worker or evidence code.
COPY backend/tensorramp/__init__.py backend/tensorramp/exporter.py /opt/tensorramp/tensorramp/
ENV PYTHONPATH=/opt/tensorramp PYTHONDONTWRITEBYTECODE=1
USER 65532:65532
EXPOSE 9464
CMD ["python", "-m", "tensorramp.exporter", "--host", "0.0.0.0", "--allow-container-network"]

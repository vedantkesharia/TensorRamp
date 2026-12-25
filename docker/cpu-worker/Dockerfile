FROM python@sha256:9c504e2d8eba50b78e60b845f7d93fd7dc10017060e6a462ee09c020cf506876

RUN python -m pip install --no-cache-dir --disable-pip-version-check --no-deps --only-binary=:all: \
    torch==2.8.0 pydantic==2.13.5 pydantic-core==2.46.5 annotated-types==0.7.0 \
    typing-extensions==4.16.0 typing-inspection==0.4.2 filelock==3.19.1 sympy==1.14.0 \
    networkx==3.2.1 jinja2==3.1.6 fsspec==2025.3.0 mpmath==1.3.0 MarkupSafe==3.0.4 \
    && python -m pip check

LABEL org.tensorramp.runtime="cpu-worker-v1"
ENV PYTHONPATH="/opt/tensorramp/backend:/opt/tensorramp/ml" \
    PYTHONDONTWRITEBYTECODE="1" HF_HUB_OFFLINE="1" HF_DATASETS_OFFLINE="1"
COPY backend/ /opt/tensorramp/backend/
COPY ml/ /opt/tensorramp/ml/
WORKDIR /work
USER 65532:65532
CMD ["python", "-m", "tensorramp_ml.local_worker"]

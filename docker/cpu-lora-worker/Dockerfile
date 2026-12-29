# CPU worker for small LoRA and MLP jobs, on x86-64 and ARM64. Complete in itself: no local parent image and no folder with packages.
# Built with scripts/build_cpu_lora_worker.py. The older local ARM64 image of docker/llm-cpu-worker has Python 3.11 and the same libraries.
FROM python:3.12-slim-bookworm@sha256:632b142d1919e68b62ff253ce73cec78dc0ea7ae7809f096f50e36311ac3d0b2
COPY requirements.lock /tmp/requirements.lock
RUN python -m pip install --no-cache-dir --disable-pip-version-check --only-binary=:all: --no-deps --require-hashes \
    --index-url=https://pypi.org/simple -r /tmp/requirements.lock \
    && python -m pip check && rm /tmp/requirements.lock
COPY source/backend/ /opt/tensorramp/backend/
COPY source/ml/ /opt/tensorramp/ml/
ENV PYTHONPATH="/opt/tensorramp/backend:/opt/tensorramp/ml" PYTHONDONTWRITEBYTECODE="1" HF_HUB_OFFLINE="1" HF_DATASETS_OFFLINE="1"
USER 65532:65532
RUN python -c "import importlib.metadata as m; from tensorramp_ml.llm_dependencies import runtime_pins; assert all(m.version(k)==v for k,v in runtime_pins().items()); import torch; assert torch.__version__=='2.8.0+cpu'; import tensorramp_ml.local_worker, tensorramp_ml.managed_llm_worker, tensorramp_ml.llm_fixture"
LABEL org.tensorramp.runtime="cpu-worker-v1" org.tensorramp.preemption="checkpoint-boundary-v1" org.tensorramp.llm-cpu-fixture="generated-qwen-lora-v1"
WORKDIR /work
CMD ["python", "-m", "tensorramp_ml.local_worker"]

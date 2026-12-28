# CUDA worker for one exclusively assigned NVIDIA GPU. Never built or run so far: scripts/build_cuda_worker.py explains why.
# The base has no NVIDIA_VISIBLE_DEVICES, unlike NVIDIA's CUDA images: only the --gpus request of the agent selects a device.
FROM python:3.12-slim-bookworm@sha256:632b142d1919e68b62ff253ce73cec78dc0ea7ae7809f096f50e36311ac3d0b2
COPY requirements.lock /tmp/requirements.lock
RUN python -m pip install --no-cache-dir --disable-pip-version-check --only-binary=:all: --no-deps --require-hashes \
    --index-url=https://pypi.org/simple -r /tmp/requirements.lock \
    && python -m pip check && rm /tmp/requirements.lock
COPY source/backend/ /opt/tensorramp/backend/
COPY source/ml/ /opt/tensorramp/ml/
ENV PYTHONPATH="/opt/tensorramp/backend:/opt/tensorramp/ml" PYTHONDONTWRITEBYTECODE="1" HF_HUB_OFFLINE="1" HF_DATASETS_OFFLINE="1"
# From here on as the user of the jobs, so that the check below also proves that this user can read everything.
USER 65532:65532
RUN python -c "import importlib.metadata as m; from tensorramp_ml.llm_dependencies import runtime_pins; assert all(m.version(k)==v for k,v in runtime_pins().items()); import torch; assert torch.version.cuda=='12.8'; import tensorramp_ml.cuda_worker, tensorramp_ml.managed_llm_worker"
LABEL org.tensorramp.runtime="cuda-worker-v1" org.tensorramp.cuda="12.8"
WORKDIR /work
CMD ["python", "-m", "tensorramp_ml.cuda_worker"]

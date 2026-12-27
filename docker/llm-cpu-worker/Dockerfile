ARG PARENT=sha256:515f5ee05f4d403e338b9c283ef20aeab715937563e749bcc7b4ee977a938bf6
FROM ${PARENT} AS llm-dependencies

USER 0:0
COPY requirements.lock /tmp/requirements.lock
COPY wheelhouse/ /tmp/wheelhouse/
RUN python -m pip install --no-cache-dir --disable-pip-version-check --no-index \
    --find-links=/tmp/wheelhouse --no-deps --require-hashes \
    --target=/opt/tensorramp/llm-packages -r /tmp/requirements.lock \
    && PYTHONPATH="/opt/tensorramp/llm-packages:/opt/tensorramp/backend:/opt/tensorramp/ml" \
       python -m pip check \
    && rm -rf /tmp/wheelhouse /tmp/requirements.lock

FROM ${PARENT}
COPY --from=llm-dependencies /opt/tensorramp/llm-packages/ /opt/tensorramp/llm-packages/
COPY source/backend/tensorramp/domain.py /opt/tensorramp/backend/tensorramp/domain.py
COPY source/backend/tensorramp/resource_contracts.py /opt/tensorramp/backend/tensorramp/resource_contracts.py
COPY source/backend/tensorramp/managed_workloads.py /opt/tensorramp/backend/tensorramp/managed_workloads.py
COPY source/ml/tensorramp_ml/__init__.py /opt/tensorramp/ml/tensorramp_ml/__init__.py
COPY source/ml/tensorramp_ml/artifacts.py /opt/tensorramp/ml/tensorramp_ml/artifacts.py
COPY source/ml/tensorramp_ml/checkpoint.py /opt/tensorramp/ml/tensorramp_ml/checkpoint.py
COPY source/ml/tensorramp_ml/compare.py /opt/tensorramp/ml/tensorramp_ml/compare.py
COPY source/ml/tensorramp_ml/local_worker.py /opt/tensorramp/ml/tensorramp_ml/local_worker.py
COPY source/ml/tensorramp_ml/managed_llm_worker.py /opt/tensorramp/ml/tensorramp_ml/managed_llm_worker.py
COPY source/ml/tensorramp_ml/spec.py /opt/tensorramp/ml/tensorramp_ml/spec.py
COPY source/ml/tensorramp_ml/training.py /opt/tensorramp/ml/tensorramp_ml/training.py
COPY source/ml/tensorramp_ml/llm_artifacts.py /opt/tensorramp/ml/tensorramp_ml/llm_artifacts.py
COPY source/ml/tensorramp_ml/llm_checkpoint.py /opt/tensorramp/ml/tensorramp_ml/llm_checkpoint.py
COPY source/ml/tensorramp_ml/llm_contract.py /opt/tensorramp/ml/tensorramp_ml/llm_contract.py
COPY source/ml/tensorramp_ml/llm_data.py /opt/tensorramp/ml/tensorramp_ml/llm_data.py
COPY source/ml/tensorramp_ml/llm_dependencies.py /opt/tensorramp/ml/tensorramp_ml/llm_dependencies.py
COPY source/ml/tensorramp_ml/llm_eval.py /opt/tensorramp/ml/tensorramp_ml/llm_eval.py
COPY source/ml/tensorramp_ml/llm_fixture.py /opt/tensorramp/ml/tensorramp_ml/llm_fixture.py
COPY source/ml/tensorramp_ml/llm_runner.py /opt/tensorramp/ml/tensorramp_ml/llm_runner.py
COPY source/ml/tensorramp_ml/llm_runtime.py /opt/tensorramp/ml/tensorramp_ml/llm_runtime.py
COPY source/ml/tensorramp_ml/llm_spec.py /opt/tensorramp/ml/tensorramp_ml/llm_spec.py
COPY source/ml/tensorramp_ml/llm_training.py /opt/tensorramp/ml/tensorramp_ml/llm_training.py

ENV PYTHONPATH="/opt/tensorramp/llm-packages:/opt/tensorramp/backend:/opt/tensorramp/ml"
LABEL org.tensorramp.llm-cpu-fixture="generated-qwen-lora-v1"
USER 65532:65532
RUN python -c "import importlib.metadata as m; from tensorramp_ml.llm_dependencies import PINS; assert all(m.version(k)==v for k,v in PINS.items()); assert m.version('torch')=='2.8.0'; import datasets, peft, safetensors, tokenizers, transformers; from tensorramp.managed_workloads import classify; from tensorramp_ml.compare import assert_equal"

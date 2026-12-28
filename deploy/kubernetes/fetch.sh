#!/usr/bin/env bash
# Fetch the tools, node image and wheels of the local test cluster: 588 MB, $0. Needs approval first. Every file is checked
# against a fixed hash. Everything goes to .local/k8s. For an Apple Silicon Mac; see docs/KUBERNETES_RUNBOOK.md.
set -euo pipefail
cd "$(dirname "$0")/../.."; ROOT=$PWD; mkdir -p .local/k8s; cd .local/k8s; mkdir -p bin wheels/control-plane wheels/mlflow
curl -sSfL -o bin/kind https://github.com/kubernetes-sigs/kind/releases/download/v0.33.0/kind-darwin-arm64
echo "0c8c7dbe5e23594a198b786c4bc13dacc101fa6196b0cb0b23a1ca44e61f4b4f  bin/kind" | shasum -a 256 -c
curl -sSfL -o helm.tgz https://get.helm.sh/helm-v4.3.3-darwin-arm64.tar.gz
echo "f9159afca8952e25e7fd4f9b74b07cb402b11a6c38c5366f930cfd2ef27f5462  helm.tgz" | shasum -a 256 -c
tar -xzf helm.tgz --strip-components 1 -C bin darwin-arm64/helm; rm helm.tgz; chmod 755 bin/*
docker pull -q kindest/node:v1.36.4@sha256:099e049362a1526b2db71494e1947aae99bd16290d7c895f2b7ea312e3cbfaed &
for n in control-plane mlflow; do "$ROOT/.venv/bin/python" -m pip download -q --disable-pip-version-check --no-deps --require-hashes --only-binary=:all: --python-version 3.11 --implementation cp --abi cp311 --abi abi3 --abi none $(for i in 34 28 27 26 24 17 12 5; do echo --platform manylinux_2_${i}_aarch64; done) --platform manylinux2014_aarch64 --platform any -r "$ROOT/docker/$n/requirements.lock" -d wheels/$n & done
wait
for n in control-plane mlflow; do  # a failed background download must not go unnoticed
  [ "$(ls wheels/$n | wc -l)" -eq "$(grep -c '^[a-zA-Z]' "$ROOT/docker/$n/requirements.lock")" ]
done
bin/kind version; bin/helm version --short

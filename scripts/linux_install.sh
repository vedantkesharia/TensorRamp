#!/bin/sh
# Prepares this folder for the platform on Linux. Run as an ordinary user who may use Docker. Guide: docs/LINUX_INSTALLATION.md
#   check      looks and changes nothing: system, tools, space, ports
#   node       Node.js into .local/node, only if there is none that is new enough (30 MB)
#   packages   Python, MLflow and frontend packages, every one checked against a hash (about 600 MB)
#   images     PostgreSQL, Prometheus, Grafana, and the two images built here (about 1 GB)
# Nothing goes outside this folder and Docker. Every step can be repeated. Afterwards: sh scripts/tensorramp.sh setup
set -eu
cd "$(dirname "$0")/.."
NODE_VERSION=v22.24.0
case "$(uname -m)" in
  x86_64) NODE_ARCH=x64 NODE_SHA=d97f6cf3dcda8aac8401ffc168b0e6b6debb387a10816752e40e4bc88de33fa2 ;;
  aarch64 | arm64) NODE_ARCH=arm64 NODE_SHA=2c80687029b236cb3db838be270e061391b6cee0bf32ac9aa303a3f15c405152 ;;
  *) echo "This processor is not supported" >&2; exit 1 ;;
esac
PATH=$PWD/.local/node/bin:$PATH
export PATH
fail() { echo "$1" >&2; exit 1; }
# at_least 1.10 1.9 : whether the first version is not older than the second
at_least() { [ "$(printf '%s\n%s\n' "$2" "$1" | sort -V | head -n 1)" = "$2" ]; }
node_ok() { command -v node >/dev/null && at_least "$(node --version | tr -d v)" 22.18; }

check() {
  bad=0
  look() { if [ "$2" = 1 ]; then echo "  yes  $1"; else echo "  NO   $1: $3"; bad=1; fi; }
  yes() { if "$@" >/dev/null 2>&1; then echo 1; else echo 0; fi; }
  look "Linux" "$(yes test "$(uname -s)" = Linux)" "this script is for Linux"
  look "ordinary user" "$(yes test "$(id -u)" -ne 0)" "jobs refuse to run for root"
  look "Docker answers" "$(yes docker info)" "start it, and add this user to the group docker (which equals root rights)"
  look "Compose 2.24.4 or newer" "$(yes at_least "$(docker compose version --short 2>/dev/null | tr -d v || echo 0)" 2.24.4)" "older ones do not know !override"
  look "cgroup 2" "$(yes test "$(docker info --format '{{.CgroupVersion}}' 2>/dev/null)" = 2)" "limits for jobs need it"
  look "Python 3.12 with venv" "$(yes python3.12 -c 'import ensurepip, venv')" "the locked packages are for this version"
  look "OpenSSL 3 in Python" "$(yes python3.12 -c 'import ssl; assert ssl.OPENSSL_VERSION_INFO[0] >= 3')" "TLS 1.3 is needed"
  look "curl, tar, xz, ss" "$(yes sh -c 'command -v curl && command -v tar && command -v xz && command -v ss')" "install curl, tar, xz-utils and iproute2"
  look "Node.js 22.18 or newer" "$(yes node_ok)" "run: sh scripts/linux_install.sh node"
  look "15 GB free here" "$(yes test "$(df -Pk . | awk 'NR==2 {print $4}')" -gt 15000000)" "images, packages and checkpoints need space"
  look "7 GB memory" "$(yes test "$(awk '/MemTotal/ {print $2}' /proc/meminfo 2>/dev/null || echo 0)" -gt 7000000)" "services and one job need it"
  used=$(ss -Hltn 2>/dev/null | awk '{print $4}' | sed 's/.*://' | grep -xE '3000|3100|3443|5105|8010|9090|9095|9443|9444|9464|9465|55439' | sort -u | tr '\n' ' ' || true)
  look "ports are free" "$(yes test -z "$used")" "in use: $used(this is normal if the platform already runs)"
  return $bad
}

node_js() {
  if node_ok; then echo "Node.js $(node --version) is there"; return; fi
  mkdir -p .local
  file=.local/node-$NODE_VERSION.tar.xz
  curl -sSfL -o "$file" "https://nodejs.org/dist/$NODE_VERSION/node-$NODE_VERSION-linux-$NODE_ARCH.tar.xz"
  echo "$NODE_SHA  $file" | sha256sum -c --quiet || { rm "$file"; fail "Node.js is not the expected file"; }
  rm -rf .local/node.new && mkdir .local/node.new
  tar -xJf "$file" -C .local/node.new --strip-components 1
  rm -rf .local/node "$file" && mv .local/node.new .local/node
  echo "Node.js $(node --version) in .local/node"
}

packages() {
  python3.12 -c 'import sys' 2>/dev/null || fail "Python 3.12 is missing"
  node_ok || fail "Node.js 22.18 or newer is missing. Run: sh scripts/linux_install.sh node"
  if [ "$(uname -m)" = x86_64 ]; then
    set -- docker/cuda-worker/host-requirements.lock deploy/aws/mlflow.lock
  elif [ "${ALLOW_UNLOCKED:-}" = 1 ]; then
    set -- "" ""
  else
    fail "Locked packages exist for x86-64 only. ALLOW_UNLOCKED=1 installs the same direct versions with whatever they need today."
  fi
  [ -x .venv/bin/python ] || python3.12 -m venv .venv
  [ -x .local/mlflow-venv/bin/python ] || python3.12 -m venv .local/mlflow-venv
  if [ -n "$1" ]; then
    .venv/bin/python -m pip install -q --disable-pip-version-check --no-deps --only-binary=:all: --require-hashes -r "$1"
    .local/mlflow-venv/bin/python -m pip install -q --disable-pip-version-check --no-deps --only-binary=:all: --require-hashes -r "$2"
  else
    .venv/bin/python -c 'import tomllib; print("\n".join(tomllib.load(open("pyproject.toml", "rb"))["project"]["dependencies"]))' >.local/unlocked.txt
    .venv/bin/python -m pip install -q --disable-pip-version-check --only-binary=:all: -r .local/unlocked.txt
    .local/mlflow-venv/bin/python -m pip install -q --disable-pip-version-check --only-binary=:all: mlflow==2.22.1
  fi
  # The project itself is not packaged: a path file needs no build tools from the network.
  printf '%s\n%s\n' "$PWD/backend" "$PWD/ml" >"$(.venv/bin/python -c 'import sysconfig; print(sysconfig.get_paths()["purelib"])')/tensorramp.pth"
  .venv/bin/python -m pip check
  .local/mlflow-venv/bin/python -m pip check
  .venv/bin/python -c 'import tensorramp.console_api, tensorramp.remote_server, tensorramp.worker_agent'
  (cd frontend && npm ci --ignore-scripts --no-audit --no-fund)
}

images() {
  [ -x .venv/bin/python ] || fail "Run packages first"
  postgres=postgres:17@sha256:1b1eb5b6a5814539681da4115da7c68dba070af277f94e0a771b05d3b2ff4b3a
  docker pull -q "$postgres" && docker tag "$postgres" postgres:17
  grep -h 'image: .*@sha256' compose.observability.yaml | awk '{print $2}' | xargs -n1 docker pull -q
  # Compose wants these names even to build. They are not used by the build.
  TENSORRAMP_UID=$(id -u) TENSORRAMP_GID=$(id -g) docker compose -f compose.observability.yaml -f compose.observability.linux.yaml build exporter
  (cd scripts && ../.venv/bin/python build_cpu_lora_worker.py --approve-download)
}

case "${1:-}" in
  check) check ;;
  node) node_js ;;
  packages) packages ;;
  images) images ;;
  *) sed -n '2,8s/^# \{0,1\}//p' "$0"; exit 2 ;;
esac

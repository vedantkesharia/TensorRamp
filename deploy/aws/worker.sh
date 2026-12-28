#!/bin/bash
# Sets up the GPU worker of the AWS experiment. Runs as root on the pinned Ubuntu 24.04 GPU image, one stage per call.
#   inspect    driver, runtime and device; changes nothing
#   install    user and Python environment
#   key        a one-time key for the invitation; prints its certificate
#   enroll PRIVATE_ADDRESS FILE   open the encrypted invitation, enroll, destroy key and invitation
#   build      the CUDA image; prints its ID
#   agent PRIVATE_ADDRESS IMAGE_ID [PAUSE]   start the agent
#   block SECONDS PRIVATE_ADDRESS   cut this machine's connection to the control plane, then restore it by itself
set -euo pipefail
umask 077
SRC=/opt/tensorramp/src BASE=/srv/tensorramp PY=/opt/tensorramp/venv/bin/python
cd "$SRC"

case "${1:-}" in
inspect)
  cloud-init status --wait >/dev/null || true
  nvidia-smi --query-gpu=index,name,memory.total,driver_version,compute_cap,mig.mode.current,ecc.mode.current --format=csv
  nvidia-smi | grep -o 'CUDA Version: [0-9.]*'
  docker version --format 'docker {{.Server.Version}}'
  docker info --format 'runtimes {{range $name, $x := .Runtimes}}{{$name}} {{end}}cgroup {{.CgroupVersion}}'
  nvidia-ctk --version | head -1
  uname -r; nproc; free -g | sed -n 2p; df -h / | tail -1
  ;;
install)
  systemctl disable --now ssh.socket ssh.service >/dev/null 2>&1 || true
  systemctl disable --now unattended-upgrades apt-daily.timer apt-daily-upgrade.timer >/dev/null 2>&1 || true  # could replace the driver or restart Docker
  if ! docker info --format '{{json .Runtimes}}' | grep -q nvidia; then  # before any workload; the driver is not touched
    nvidia-ctk runtime configure --runtime=docker >/dev/null 2>&1
    systemctl restart docker
  fi
  python3.12 -c 'import ensurepip' 2>/dev/null || { apt-get -o DPkg::Lock::Timeout=300 -qq update; DEBIAN_FRONTEND=noninteractive apt-get -o DPkg::Lock::Timeout=300 -qq install -y python3.12-venv >/dev/null; }
  id tensorramp >/dev/null 2>&1 || useradd --system --create-home --home-dir "$BASE" --shell /usr/sbin/nologin --groups docker tensorramp
  install -d -m 700 -o tensorramp -g tensorramp "$BASE" "$BASE/staging" "$BASE/evidence"
  [ -d /opt/tensorramp/venv ] || python3.12 -m venv /opt/tensorramp/venv
  /opt/tensorramp/venv/bin/pip install -q --disable-pip-version-check --no-deps --only-binary=:all: --require-hashes -r docker/cuda-worker/host-requirements.lock
  /opt/tensorramp/venv/bin/pip check
  chmod -R a+rX /opt/tensorramp
  echo installed
  ;;
key)
  install -d -m 700 "$BASE-key"
  openssl req -x509 -newkey rsa:3072 -nodes -days 1 -subj /CN=invitation -keyout "$BASE-key/key.pem" -out "$BASE-key/cert.pem" 2>/dev/null
  cat "$BASE-key/cert.pem"
  ;;
enroll)
  folder=$(sudo -u tensorramp mktemp -d "$BASE/enroll.XXXXXX")
  openssl cms -decrypt -inform PEM -inkey "$BASE-key/key.pem" -recip "$BASE-key/cert.pem" -in "$3" | sudo -u tensorramp tar -C "$folder" -x
  began=$(date +%s%N)
  sudo -u tensorramp env PYTHONPATH=backend:ml "$PY" -m tensorramp.worker_agent enroll --invitation "$folder/invitation" --identity "$BASE/identity" --server "https://$2:9444"
  echo "enrollment_ms $(( ($(date +%s%N) - began) / 1000000 ))"
  rm -r "$folder" "$BASE-key"
  ;;
build)
  "$PY" scripts/build_cuda_worker.py --approve-download > "$BASE/build.log" 2>&1 || { tail -30 "$BASE/build.log"; exit 1; }
  tail -1 "$BASE/build.log"
  docker image inspect --format '{{.Size}} bytes' tensorramp-cuda-worker:local
  ;;
agent)
  cat > /etc/systemd/system/tensorramp-agent.service <<U
[Unit]
After=docker.service
[Service]
User=tensorramp
WorkingDirectory=$SRC
Environment=PYTHONPATH=backend:ml PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 HOME=$BASE
ExecStart=$PY -m tensorramp.worker_agent run --identity $BASE/identity --server https://$2:9443 --staging $BASE/staging --enable-physical-gpu --gpu-image-id $3 --checkpoint-pause-seconds ${4:-0}
NoNewPrivileges=yes
Restart=no
KillMode=mixed
TimeoutStopSec=90
U
  systemctl daemon-reload
  systemctl restart tensorramp-agent
  sleep 4
  systemctl is-active tensorramp-agent
  ;;
block)
  # A security group change would not end open connections, so the packets are dropped here. The restore is scheduled first.
  systemd-run --quiet --on-active="$2" iptables -D OUTPUT -d "$3" -p tcp --dport 9443 -j DROP
  iptables -I OUTPUT -d "$3" -p tcp --dport 9443 -j DROP
  date -u +%FT%T.%3NZ
  ;;
*) echo "unknown stage" >&2; exit 2 ;;
esac

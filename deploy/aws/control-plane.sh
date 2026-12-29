#!/bin/bash
# Sets up the control plane of the AWS experiment. Runs as root on Ubuntu 24.04, one stage per call. Prints no secret.
#   install                 packages, user, Python environments, images
#   start PRIVATE_ADDRESS   database, migrations, authority, certificate, monitoring role, services
#   verify PRIVATE_ADDRESS  every check that must pass before a GPU machine is created
#   invite CERTIFICATE_FILE   print an invitation that only the holder of that key can read
#   operate SCRIPT-OR-MODULE ARGUMENTS   one operator step with the owner's database account, for example: operate -m tensorramp.remote_admin list
#   close-enrollment PRIVATE_ADDRESS   restart the worker server without its enrollment port
set -euo pipefail
umask 077
SRC=/opt/tensorramp/src BASE=/srv/tensorramp PY=/opt/tensorramp/venv/bin/python
cd "$SRC"
as() { sudo -u tensorramp env PYTHONPATH=backend:ml PYTHONDONTWRITEBYTECODE=1 "$@"; }
# Setup steps with the owner's database account. Only root can read its address; the services get the restricted roles.
owner() { (set -a; . "$BASE-root/env"; set +a; sudo --preserve-env=TENSORRAMP_DATABASE_URL -u tensorramp env PYTHONPATH=backend:ml PYTHONDONTWRITEBYTECODE=1 "$@"); }

unit() {  # name, file with its environment, command
  cat > "/etc/systemd/system/tensorramp-$1.service" <<U
[Unit]
After=network-online.target docker.service
[Service]
User=tensorramp
WorkingDirectory=$SRC
EnvironmentFile=$BASE-root/$2
Environment=PYTHONPATH=backend:ml PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
ExecStart=$3
NoNewPrivileges=yes
ProtectSystem=strict
ReadWritePaths=$BASE
InaccessiblePaths=$BASE-root
TimeoutStopSec=45
PrivateTmp=yes
Restart=no
U
}

server_unit() {  # address, extra options
  unit server env-scheduler "$PY -m tensorramp.remote_server --pki $BASE/pki --store $BASE/store --host $1 --private-network --enable-physical-gpu --port 9443 --metrics-port 9465 $2"
}

case "${1:-}" in
install)
  cloud-init status --wait >/dev/null || true
  systemctl disable --now ssh.socket ssh.service >/dev/null 2>&1 || true  # administration is through Systems Manager only
  systemctl disable --now unattended-upgrades apt-daily.timer apt-daily-upgrade.timer >/dev/null 2>&1 || true  # could restart Docker during a drill
  export DEBIAN_FRONTEND=noninteractive NEEDRESTART_SUSPEND=1
  apt-get -o DPkg::Lock::Timeout=300 -qq update
  apt-get -o DPkg::Lock::Timeout=300 -qq install -y docker.io docker-compose-v2 python3.12-venv >/dev/null
  id tensorramp >/dev/null 2>&1 || useradd --system --create-home --home-dir "$BASE" --shell /usr/sbin/nologin tensorramp
  install -d -m 700 -o tensorramp -g tensorramp "$BASE" "$BASE/store" "$BASE/pki" "$BASE/mlflow" "$BASE/evidence"
  install -d -m 700 "$BASE-root"
  for name in venv mlflow-venv; do [ -d "/opt/tensorramp/$name" ] || python3.12 -m venv "/opt/tensorramp/$name"; done
  /opt/tensorramp/venv/bin/pip install -q --disable-pip-version-check --no-deps --only-binary=:all: --require-hashes -r docker/cuda-worker/host-requirements.lock &
  first=$!
  /opt/tensorramp/mlflow-venv/bin/pip install -q --disable-pip-version-check --no-deps --only-binary=:all: --require-hashes -r deploy/aws/mlflow.lock &
  second=$!
  install -d -m 700 "$BASE/secrets"
  for name in postgres-password grafana-password; do [ -s "$BASE/secrets/$name" ] || openssl rand -hex 24 | tr -d '\n' > "$BASE/secrets/$name"; done
  # Bind-mounted secrets keep the owner they have here, and both images read them as their own unprivileged user.
  chown 999 "$BASE/secrets/postgres-password"; chown 472 "$BASE/secrets/grafana-password"
  chmod 400 "$BASE/secrets/"*
  docker compose -f deploy/aws/compose.yaml pull -q
  wait $first; wait $second
  /opt/tensorramp/venv/bin/pip check; /opt/tensorramp/mlflow-venv/bin/pip check
  chmod -R a+rX /opt/tensorramp
  echo installed
  ;;
start)
  address=$2
  docker compose -f deploy/aws/compose.yaml up -d --wait --wait-timeout 90 postgres
  password=$(cat "$BASE/secrets/postgres-password")
  printf 'TENSORRAMP_DATABASE_URL=postgresql+psycopg://tensorramp:%s@127.0.0.1:55439/tensorramp_gpu\nTENSORRAMP_MLFLOW_TRACKING_URI=http://127.0.0.1:5105\n' "$password" > "$BASE-root/env"
  unset password
  owner "$(dirname $PY)/alembic" upgrade head 2>&1 | tail -1
  owner "$PY" -m tensorramp.database_roles apply --directory "$BASE/roles"
  for name in scheduler tracking; do
    printf 'TENSORRAMP_DATABASE_URL=%s\nTENSORRAMP_MLFLOW_TRACKING_URI=http://127.0.0.1:5105\nTENSORRAMP_TRUSTED_JOB_API=1\n' "$(cat "$BASE/roles/$name-url")" > "$BASE-root/env-$name"
  done
  printf 'TENSORRAMP_EXPORTER_DATABASE_URL_FILE=%s\n' "$BASE/monitor-url" > "$BASE-root/env-exporter"
  : > "$BASE-root/env-none"
  owner "$PY" -m tensorramp.remote_admin register-store --store "$BASE/store"
  [ -e "$BASE/pki/ca.key" ] || as "$PY" -m tensorramp.remote_admin init-ca --pki "$BASE/pki"
  as "$PY" -m tensorramp.remote_admin server-certificate --pki "$BASE/pki" --name "$address" --days 1
  if [ ! -e "$BASE/monitor-url" ]; then
    "$PY" scripts/monitoring_role.py create --database tensorramp_gpu --role tensorramp_monitor
    sed 's/@tensorramp-postgres:5432/@127.0.0.1:55439/' .local/observability/tensorramp_monitor-url > "$BASE/monitor-url"
    rm .local/observability/tensorramp_monitor-url
    chown tensorramp: "$BASE/monitor-url"
  fi
  unit exporter env-exporter "$PY -m tensorramp.exporter --host 127.0.0.1"
  unit api env-scheduler "$PY -m uvicorn tensorramp.app:app --host 127.0.0.1 --port 8000"
  unit mlflow env-none "/opt/tensorramp/mlflow-venv/bin/mlflow server --host 127.0.0.1 --port 5105 --workers 1 --gunicorn-opts=-c/opt/tensorramp/src/backend/tensorramp/mlflow_guard.py --backend-store-uri sqlite:///$BASE/mlflow/mlflow.db --default-artifact-root $BASE/mlflow/artifacts --no-serve-artifacts"
  unit alerts env-none "$PY -m tensorramp.alert_receiver serve --port 9095 --prometheus http://127.0.0.1:9090 --directory $BASE/alerts"
  unit publisher env-tracking "$PY -m tensorramp.tracking_cli watch"
  server_unit "$address" "--enrollment-port 9444"
  systemctl daemon-reload
  systemctl restart tensorramp-alerts tensorramp-exporter tensorramp-api tensorramp-mlflow tensorramp-publisher tensorramp-server
  docker compose -f deploy/aws/compose.yaml up -d
  echo started
  ;;
verify)
  set -a; . "$BASE-root/env"; set +a
  PYTHONPATH=backend:ml PYTHONDONTWRITEBYTECODE=1 "$PY" deploy/aws/control.py verify --address "$2" --private "$BASE"
  ;;
invite)
  # The answer travels through Systems Manager, which keeps command output, so it leaves this machine only encrypted.
  folder=$(as mktemp -d "$BASE/invite.XXXXXX")
  owner "$PY" -m tensorramp.remote_admin invite --pki "$BASE/pki" --output "$folder/invitation"
  tar -C "$folder" -c invitation | openssl cms -encrypt -binary -aes-256-cbc -outform PEM "$2"
  rm -r "$folder"
  ;;
operate)
  shift
  owner "$PY" "$@"
  ;;
close-enrollment)
  server_unit "$2" ""
  systemctl daemon-reload
  systemctl restart tensorramp-server
  sleep 3
  ! ss -Hltn | grep -q ':9444 ' && echo "enrollment closed"
  ;;
*) echo "unknown stage" >&2; exit 2 ;;
esac

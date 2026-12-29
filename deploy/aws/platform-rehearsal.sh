#!/bin/bash
# The first installation of the whole platform on an independent Linux machine: Ubuntu 24.04, x86-64, no GPU. Runs the commands of
# docs/LINUX_INSTALLATION.md and nothing else, so a missing step in the guide shows up here. Plan: docs/AWS_CPU_REHEARSAL.md
#   prepare    as root: packages of the system and the user
#   install    linux_install.sh, setup, start, status        accept    deployment_acceptance.py
#   tools      only linux_install.sh, for the second machine of docs/AWS_DISTRIBUTED_PLAN.md
#   service    systemd runs the platform from now on
#   reboot     restarts in the middle of a training job      crash     the same without any shutdown, like a power failure
#   after      systemd started everything, the deadline stands, the job continued and has the same result
#   collect    reports without secrets into one archive
set -euo pipefail
umask 022
SRC=/opt/tensorramp/src HOME_=/srv/tensorramp CODE=/srv/tensorramp/TensorRamp OUT=/srv/tensorramp/report
me() { sudo -H -u tensorramp env -C "$CODE" "$@"; }

timed() {  # name, command...: the duration goes into the report, the full output into a log
  local name=$1 began=$SECONDS code=0; shift
  "$@" >"$OUT/$name.log" 2>&1 || code=$?
  echo "$name exit=$code seconds=$((SECONDS - began))" | tee -a "$OUT/steps.txt"
  [ $code = 0 ] || { tail -n 25 "$OUT/$name.log"; exit $code; }
}

case "${1:-}" in
prepare)
  cloud-init status --wait >/dev/null || true
  systemctl disable --now ssh.socket ssh.service >/dev/null 2>&1 || true
  export DEBIAN_FRONTEND=noninteractive NEEDRESTART_SUSPEND=1
  id tensorramp >/dev/null 2>&1 || useradd --create-home --home-dir "$HOME_" --shell /usr/sbin/nologin tensorramp
  install -d -m 755 -o tensorramp -g tensorramp "$OUT"
  timed apt bash -c 'apt-get -o DPkg::Lock::Timeout=300 -qq update && apt-get -o DPkg::Lock::Timeout=300 -qq install -y docker.io docker-compose-v2 docker-buildx python3.12-venv curl xz-utils'
  usermod -aG docker tensorramp
  [ -d "$CODE" ] || { cp -r "$SRC" "$CODE" && rm "$CODE/SOURCE-SHA256SUMS" && chown -R tensorramp: "$CODE"; }
  ;;
tools|install)
  timed node me sh scripts/linux_install.sh node
  timed check me sh scripts/linux_install.sh check
  timed packages me sh scripts/linux_install.sh packages
  timed images me sh scripts/linux_install.sh images
  [ "$1" = install ] || exit 0
  timed setup me sh scripts/tensorramp.sh setup
  timed start me sh scripts/tensorramp.sh start
  timed status me sh scripts/tensorramp.sh status
  # Only this machine itself may reach anything. Names of the system's own services are left out.
  ss -Hltn | awk '{print $4}' | grep -vE '^(127\.|\[::1\])' >"$OUT/open-ports.txt" || true
  cat "$OUT/open-ports.txt"
  ;;
accept)
  timed acceptance me .venv/bin/python scripts/deployment_acceptance.py
  cp "$CODE/.local/platform/deployment-acceptance.json" "$OUT/"
  ;;
service)
  sed "s#FOLDER#$CODE#g; s#USER#tensorramp#g" "$CODE/deploy/linux/tensorramp.service" >/etc/systemd/system/tensorramp.service
  systemctl daemon-reload
  timed stop me sh scripts/tensorramp.sh stop
  timed service-start systemctl enable --now tensorramp
  sync
  ;;
reboot|crash)
  systemctl is-active -q experiment-end.timer || { echo "No deadline would survive this. Not restarted" >&2; exit 1; }
  cat /proc/sys/kernel/random/boot_id >"$OUT/boot-before.txt"
  timed "before-$1" me .venv/bin/python scripts/restart_drill.py before
  if [ "$1" = reboot ]; then systemctl reboot; else echo b >/proc/sysrq-trigger; fi
  ;;
after)
  [ "$(cat /proc/sys/kernel/random/boot_id)" != "$(cat "$OUT/boot-before.txt")" ] || { echo "The machine was not restarted" >&2; exit 1; }
  systemctl is-active experiment-end.timer || { echo "The deadline is gone. The machine ends now" >&2; systemctl poweroff; exit 1; }
  for _ in $(seq 60); do state=$(systemctl is-active tensorramp || true); [ "$state" != activating ] && break; sleep 5; done
  timed service-after-restart systemctl is-active tensorramp
  timed status-after-restart me sh scripts/tensorramp.sh status
  timed after-restart me .venv/bin/python scripts/restart_drill.py after
  tail -n 1 "$OUT/after-restart.log" | tee -a "$OUT/restarts.txt"
  ;;
collect)
  { . /etc/os-release; echo "$PRETTY_NAME"; uname -mr; docker version --format '{{.Server.Version}}'; docker compose version --short; python3.12 --version; df -h / | tail -1; free -m | sed -n 2p; } >"$OUT/system.txt"
  ! grep -rlE 'postgresql(\+psycopg)?://[^:]+:[^@]{8,}@|PRIVATE KEY' "$OUT" || { echo "A report looks like it holds a secret; nothing was packed" >&2; exit 1; }
  tar -C "$OUT" -cJf /srv/tensorramp/report.tar.xz .
  echo /srv/tensorramp/report.tar.xz
  ;;
*) echo "unknown stage" >&2; exit 2 ;;
esac

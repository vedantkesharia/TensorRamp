#!/bin/bash
# Two Ubuntu 24.04 machines without a GPU: a control plane and a worker. Runs as root after platform-rehearsal.sh (control: prepare, install;
# worker: prepare, tools). Order and meaning: docs/AWS_DISTRIBUTED_PLAN.md. scripts/distributed_session.py sends these commands.
#   control machine
#     stage NAME [VALUE]        a stage of scripts/distributed_acceptance.py
#     invitation                reads the worker's certificate, prints the invitation encrypted for it
#     image-id                  the ID of the training image that was approved here
#     offer image|backup        packs it, serves it on the closed enrollment port for ten minutes, prints its SHA-256
#   worker machine
#     key                       a one-time key; prints its certificate
#     enroll ADDRESS            reads the encrypted invitation, enrolls, destroys the invitation
#     image ADDRESS SHA         fetches and loads the training image; prints its ID
#     agent ADDRESS IMAGE       the agent as a service
#     console ADDRESS           the HTTPS console as this machine sees it
#     fault NAME ADDRESS        waits until a job has three checkpoints, then breaks something
#     network|stale ADDRESS     measurements and refused late messages; stale reads the authority of the ended attempt
#     restore ADDRESS SHA       fetches and opens the backup and restores it here
set -euo pipefail
umask 077
HOME_=/srv/tensorramp CODE=/srv/tensorramp/TensorRamp
WORK=$HOME_/worker HAND=$HOME_/handover KEY=/srv/tensorramp-key
me() { sudo -H -u tensorramp env -C "$CODE" PYTHONPATH=backend:ml PYTHONDONTWRITEBYTECODE=1 "$@"; }
fetch() {  # address, name, sha256
  curl -sSf --retry 5 --retry-connrefused --noproxy '*' -o "$HOME_/$2" "http://$1:9444/$2"
  echo "$3  $HOME_/$2" | sha256sum -c --quiet
}

case "${1:-}" in
stage) me .venv/bin/python scripts/distributed_acceptance.py "${@:2}" ;;
invitation)
  cat >"$HOME_/worker.pem"
  me .venv/bin/python scripts/distributed_acceptance.py invite "$HOME_/invitation" >/dev/null
  tar -C "$HOME_" -c invitation | openssl cms -encrypt -aes256 -binary -outform PEM "$HOME_/worker.pem"
  rm -r "$HOME_/invitation"
  ;;
image-id) docker image inspect -f '{{.Id}}' tensorramp-cpu-worker:lora-py312 ;;
offer)
  systemctl stop handover 2>/dev/null || true
  rm -rf "$HAND"
  install -d -m 755 "$HAND"
  if [ "$2" = image ]; then
    docker save tensorramp-cpu-worker:lora-py312 | gzip -1 >"$HAND/image"
  else
    rm -rf "$HOME_/copy"
    me .venv/bin/python scripts/distributed_acceptance.py backup "$HOME_/copy" >&2
    # Everything in it is private, also the database, so only the worker machine's key opens it.
    tar -C "$HOME_" -c copy | openssl cms -encrypt -aes256 -binary -stream -outform DER -out "$HAND/backup" "$HOME_/worker.pem"
    rm -r "$HOME_/copy"
  fi
  chmod 644 "$HAND/$2"
  systemd-run --quiet --unit=handover --property=RuntimeMaxSec=600 --property=DynamicUser=yes --property=ProtectHome=tmpfs --property=BindReadOnlyPaths="$HAND:/run/handover" \
    /usr/bin/python3 -m http.server 9444 --bind "$(ip -4 -o route get 169.254.169.254 | grep -o 'src [0-9.]*' | cut -d' ' -f2)" --directory /run/handover
  sha256sum "$HAND/$2" | cut -d' ' -f1
  ;;
key)
  install -d -m 700 "$KEY"
  [ -f "$KEY/key.pem" ] || openssl req -x509 -newkey rsa:3072 -nodes -days 1 -subj /CN=worker-machine -keyout "$KEY/key.pem" -out "$KEY/cert.pem" 2>/dev/null
  cat "$KEY/cert.pem"
  ;;
enroll)
  install -d -m 700 -o tensorramp -g tensorramp "$WORK"
  openssl cms -decrypt -inform PEM -inkey "$KEY/key.pem" -recip "$KEY/cert.pem" | sudo -u tensorramp tar -C "$WORK" -x
  me .venv/bin/python -m tensorramp.worker_agent enroll --invitation "$WORK/invitation" --identity "$WORK/identity" --server "https://$2:9444"
  ! me .venv/bin/python -m tensorramp.worker_agent enroll --invitation "$WORK/invitation" --identity "$WORK/second" --server "https://$2:9444" 2>/dev/null || { echo "The invitation worked twice" >&2; exit 1; }
  rm -r "$WORK/invitation"
  ;;
image)
  fetch "$2" image "$3"
  gunzip -c "$HOME_/image" | docker load >&2
  rm "$HOME_/image"
  docker image inspect -f '{{.Id}}' tensorramp-cpu-worker:lora-py312
  ;;
agent)
  cat >/etc/systemd/system/tensorramp-agent.service <<U
[Unit]
After=docker.service
[Service]
User=tensorramp
WorkingDirectory=$CODE
Environment=PYTHONPATH=backend:ml PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1 HOME=$HOME_
ExecStart=$CODE/.venv/bin/python -m tensorramp.worker_agent run --identity $WORK/identity --server https://$2:9443 --staging $WORK/staging --image-id $3 --checkpoint-pause-seconds 1
NoNewPrivileges=yes
Restart=no
KillMode=process
TimeoutStopSec=60
U
  systemctl daemon-reload
  systemctl restart tensorramp-agent
  sleep 3
  systemctl is-active tensorramp-agent
  ;;
console)
  # No trust is set up here, so -k only for the question whether anything is given away without a session.
  c() { curl -sk --noproxy '*' --resolve "console.tensorramp.internal:3443:$2" -o /dev/null -w '%{http_code}' "https://console.tensorramp.internal:3443$1"; }
  page=$(c /login "$2") jobs=$(c /api/console/v1/jobs "$2") trusted=yes
  curl -s --noproxy '*' --resolve "console.tensorramp.internal:3443:$2" -o /dev/null https://console.tensorramp.internal:3443/ || trusted=no
  closed=yes
  for port in 3000 3100 5105 8010 9090 9095 9464 9465 55439; do ! timeout 2 bash -c "</dev/tcp/$2/$port" 2>/dev/null || { closed=no; echo "open: $port" >&2; }; done
  echo "{\"page\": $page, \"jobs_without_session\": $jobs, \"trusted_without_our_authority\": \"$trusted\", \"other_ports_closed\": \"$closed\"}"
  [ "$page $jobs $trusted $closed" = "200 401 no yes" ]
  ;;
fault)
  for _ in $(seq 600); do
    container=$(docker ps -q --filter name=tensorramp-cpu-)  # a folder of the job before may still be there, so look into the one of this container
    if [ -n "$container" ]; then
      folder=$(docker inspect -f '{{range .Mounts}}{{.Source}}{{end}}' "$container" 2>/dev/null || true)
      [ -z "$folder" ] || [ -z "$(find "$folder" -name step-000006 -print -quit 2>/dev/null)" ] || break
    fi
    container=
    sleep 0.2
  done
  [ -n "$container" ] || { echo "No training container with three checkpoints" >&2; exit 1; }
  case "$2" in
    agent) systemctl kill -s KILL tensorramp-agent; sleep 1; docker ps -q --filter "id=$container" | grep -q . && echo "the container outlived its agent"; systemctl reset-failed tensorramp-agent; systemctl start tensorramp-agent ;;
    container) docker kill "$container" ;;
    short | long)
      seconds=$([ "$2" = short ] && echo 10 || echo 180)
      # The restore is scheduled first. Packets are dropped, so neither side is told.
      systemd-run --quiet --on-active="$seconds" --timer-property=AccuracySec=100ms iptables -D OUTPUT -d "$3" -p tcp --dport 9443 -j DROP
      iptables -I OUTPUT -d "$3" -p tcp --dport 9443 -j DROP
      if [ "$2" = long ]; then  # the agent must stop the work by itself before its lease of 30 s ends
        for second in $(seq 40); do [ -n "$(docker ps -q --filter "id=$container")" ] || break; sleep 1; done
        echo "the agent ended the container after about $second s without the control plane"
        [ "$second" -lt 35 ]
      fi
      ;;
  esac
  ;;
network) me .venv/bin/python deploy/aws/probe.py network --identity "$WORK/identity" --server "https://$2:9443" ;;
stale)
  for _ in $(seq 15); do [ -n "$(ls -A "$WORK/staging")" ] || break; sleep 1; done
  [ -z "$(ls -A "$WORK/staging")" ] || { echo "Files of ended jobs are left on the worker" >&2; exit 1; }
  me .venv/bin/python deploy/aws/probe.py stale --identity "$WORK/identity" --server "https://$2:9443" --authority "$(cat)"
  ;;
restore)
  fetch "$2" backup "$3"
  openssl cms -decrypt -inform DER -inkey "$KEY/key.pem" -recip "$KEY/cert.pem" -in "$HOME_/backup" | sudo -u tensorramp tar -C "$HOME_" -x
  rm "$HOME_/backup"
  me sh scripts/tensorramp.sh setup >&2
  me .venv/bin/python scripts/distributed_acceptance.py restored "$HOME_/copy"
  rm -r "$HOME_/copy" "$KEY"
  ;;
*) echo "unknown stage" >&2; exit 2 ;;
esac

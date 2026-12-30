#!/bin/bash
# Two Ubuntu 24.04 machines without a GPU as one k3s cluster. Runs as root after `platform-rehearsal.sh prepare`.
# Order and meaning: docs/AWS_KUBERNETES_PLAN.md. scripts/kubernetes_session.py sends these commands.
#   both       fetch                 k3s with its own images, on the control machine Helm too; every file against its SHA-256
#   control    build                 packages, then all images
#   control    server                the Kubernetes server and first node
#   control    token                 reads the worker's certificate, prints the join token encrypted for it
#   control    offer                 packs the two images the other node needs, serves them for ten minutes, prints the SHA-256
#   control    nodes                 both nodes ready, traffic between them encrypted, limits in force
#   control    run COMMAND...        scripts/kubernetes_local.py or scripts/kubernetes_drills.py with their arguments
#   worker     key                   a one-time key; prints its certificate
#   worker     join ADDRESS          reads the encrypted token, joins as the second node, destroys token and key
#   worker     images ADDRESS SHA    fetches and loads the two images
#   worker     reset                 waits for a training pod, then cuts the machine off like a power failure
#   worker     back                  after a reset: another boot, the deadline still set, k3s running
#   control    collect               evidence without secrets, one archive
#   both       remove                uninstalls k3s and shows that nothing of it is left
set -euo pipefail
umask 077
HOME_=/srv/tensorramp CODE=/srv/tensorramp/TensorRamp BIN=/usr/local/bin
KEY=/srv/tensorramp-key HAND=/srv/tensorramp/handover GOT=/srv/tensorramp/downloads
K3S=https://github.com/k3s-io/k3s/releases/download/v1.36.6%2Bk3s1
IMAGES=/var/lib/rancher/k3s/agent/images
export BUILDX_NO_DEFAULT_ATTESTATIONS=1  # with an attached build record Docker names the wrapper, Kubernetes the image
export KUBECONFIG=/etc/rancher/k3s/k3s.yaml TENSORRAMP_CLUSTER=k3s PYTHONDONTWRITEBYTECODE=1
address() { ip -4 -o route get 169.254.169.254 | grep -o 'src [0-9.]*' | cut -d' ' -f2; }
get() {  # address, file, sha256
  curl -sSfL --retry 5 -o "$2" "$1"
  echo "$3  $2" | sha256sum -c --quiet
}
unit() {  # name, arguments...: k3s as a service that comes back after a restart
  local name=$1; shift
  cat >"/etc/systemd/system/$name.service" <<UNIT
[Unit]
After=network-online.target
Wants=network-online.target
[Service]
Type=notify
KillMode=process
Delegate=yes
LimitNOFILE=1048576
LimitNPROC=infinity
LimitCORE=infinity
TasksMax=infinity
TimeoutStartSec=0
Restart=always
RestartSec=5s
ExecStartPre=-/sbin/modprobe br_netfilter
ExecStartPre=-/sbin/modprobe overlay
ExecStartPre=-/sbin/modprobe wireguard
ExecStart=$BIN/k3s $*
[Install]
WantedBy=multi-user.target
UNIT
  systemctl daemon-reload
  systemctl enable --quiet --now "$name"
}

case "${1:-}" in
fetch)
  install -d -m 755 "$IMAGES"
  get "$K3S/k3s" "$BIN/k3s" 66ceb8e67edfa547195135d74783bfadc2ecc04a91059e90ae5f70a3dbc98c15
  get "$K3S/k3s-airgap-images-amd64.tar.zst" "$IMAGES/k3s.tar.zst" b3029b1a682b8597587e89f5b1c48493e579a6ea1d0ec6a9aac718a8c356e5be
  chmod 755 "$BIN/k3s"
  if [ "${2:-}" = control ]; then
    ln -sf k3s "$BIN/kubectl"
    install -d -m 755 "$CODE/.local/k8s/bin"
    get https://get.helm.sh/helm-v4.3.3-linux-amd64.tar.gz /tmp/helm.tar.gz 6cdf79e68da335e67f615c89c9ff090ff4733dbfef5ee8fd5f93ffbdd7460656
    tar -xzf /tmp/helm.tar.gz -C "$CODE/.local/k8s/bin" --strip-components=1 --no-same-owner linux-amd64/helm
    rm /tmp/helm.tar.gz
  fi
  "$BIN/k3s" --version
  ;;
build)
  # The image ID that Docker names must be the one Kubernetes reports. That needs the same kind of image store as containerd's.
  if [ ! -f /etc/docker/daemon.json ]; then
    echo '{"features": {"containerd-snapshotter": true}}' >/etc/docker/daemon.json
    systemctl restart docker
  fi
  cd "$CODE"
  # Links of the chart to files that the bundle carries only once.
  ln -sfn ../../../../observability/grafana/provisioning/dashboards/tensorramp.yml deploy/kubernetes/tensorramp/files/dashboard-provider.yml
  ln -sfn ../../../../observability/grafana/dashboards deploy/kubernetes/tensorramp/files/dashboards
  ln -sfn ../../../../observability/prometheus/rules.yml deploy/kubernetes/tensorramp/files/rules.yml
  install -d "$GOT/control" "$GOT/mlflow"
  [ -x .venv/bin/python ] || python3.12 -m venv .venv
  fetch() { .venv/bin/python -m pip download -q --disable-pip-version-check --no-deps --only-binary=:all: --require-hashes -d "$1" -r "$2"; }
  fetch "$GOT/control" docker/cuda-worker/host-requirements.lock & one=$!
  fetch "$GOT/mlflow" deploy/aws/mlflow.lock & two=$!
  wait $one; wait $two
  .venv/bin/python -m pip install -q --disable-pip-version-check --no-index --find-links "$GOT/control" --no-deps --require-hashes -r docker/cuda-worker/host-requirements.lock
  BASE=python:3.12-slim-bookworm@sha256:632b142d1919e68b62ff253ce73cec78dc0ea7ae7809f096f50e36311ac3d0b2
  python() { docker build -q --provenance=false --build-arg "BASE=$BASE" "$@" .; }
  python --build-context "wheels=$GOT/control" --build-arg LOCK=docker/cuda-worker/host-requirements.lock -f docker/control-plane/Dockerfile -t tensorramp-control:local
  python --build-context "wheels=$GOT/mlflow" --build-arg LOCK=deploy/aws/mlflow.lock -f docker/mlflow/Dockerfile -t tensorramp-mlflow:local
  # Its lock is for CPython 3.11; the image is the one of compose.observability.linux.yaml.
  docker build -q --provenance=false --build-arg BASE=python:3.11.18-slim-trixie@sha256:460ebf263e489b10d56154d7e3f4380623a3dbbb28c1c71d49a0a9766864801d -f docker/exporter/Dockerfile -t tensorramp-exporter:local .
  docker build -q --provenance=false -f docker/frontend/Dockerfile -t tensorramp-frontend:local .
  (cd scripts && ../.venv/bin/python build_cpu_lora_worker.py --approve-download)
  docker pull -q postgres:17@sha256:1b1eb5b6a5814539681da4115da7c68dba070af277f94e0a771b05d3b2ff4b3a
  docker tag postgres:17@sha256:1b1eb5b6a5814539681da4115da7c68dba070af277f94e0a771b05d3b2ff4b3a postgres:17
  .venv/bin/python scripts/kubernetes_local.py pull
  docker builder prune -af >/dev/null
  rm -r "$GOT"
  ;;
server)
  # Pods of different machines talk through WireGuard. Secrets are encrypted in the cluster's own store.
  unit k3s server --node-name tensorramp-control --node-ip "$(address)" --node-label tensorramp.org/role=control --flannel-backend=wireguard-native \
    --secrets-encryption --write-kubeconfig-mode=600 --disable=traefik --disable=servicelb --disable=metrics-server --disable-cloud-controller --kubelet-arg=pod-max-pids=256
  for _ in $(seq 60); do kubectl get node tensorramp-control >/dev/null 2>&1 && break; sleep 2; done
  kubectl wait --for=condition=Ready node/tensorramp-control --timeout=120s
  ;;
token)
  cat >"$HOME_/worker.pem"
  openssl cms -encrypt -aes256 -binary -outform PEM -in /var/lib/rancher/k3s/server/node-token "$HOME_/worker.pem"
  ;;
key)
  install -d -m 700 "$KEY"
  [ -f "$KEY/key.pem" ] || openssl req -x509 -newkey rsa:3072 -nodes -days 1 -subj /CN=worker-machine -keyout "$KEY/key.pem" -out "$KEY/cert.pem" 2>/dev/null
  cat "$KEY/cert.pem"
  ;;
join)
  openssl cms -decrypt -binary -inform PEM -inkey "$KEY/key.pem" -recip "$KEY/cert.pem" -out "$KEY/token"
  unit k3s-agent agent --server "https://$2:6443" --token-file "$KEY/token" --node-name tensorramp-second --node-ip "$(address)" --kubelet-arg=pod-max-pids=256
  rm "$KEY/key.pem"
  ;;
offer)
  systemctl stop handover 2>/dev/null || true
  systemctl reset-failed handover 2>/dev/null || true  # its time limit leaves it marked as failed
  rm -rf "$HAND"
  install -d -m 755 "$HAND"
  "$CODE/.venv/bin/python" "$CODE/scripts/kubernetes_local.py" pack --output "$HAND/images"
  chmod 644 "$HAND/images"
  systemd-run --quiet --unit=handover --property=RuntimeMaxSec=600 --property=DynamicUser=yes --property=ProtectHome=tmpfs --property=BindReadOnlyPaths="$HAND:/run/handover" \
    /usr/bin/python3 -m http.server 9444 --bind "$(address)" --directory /run/handover
  sha256sum "$HAND/images" | cut -d' ' -f1
  ;;
images)
  install -d "$GOT"
  curl -sSf --retry 5 --retry-connrefused --noproxy '*' -o "$GOT/images" "http://$2:9444/images"
  echo "$3  $GOT/images" | sha256sum -c --quiet
  tar -C "$GOT" -xf "$GOT/images" --no-same-owner
  read -r name digest <"$GOT/training"
  "$BIN/k3s" ctr -n k8s.io images import "$GOT/control.tar" >/dev/null
  "$BIN/k3s" ctr -n k8s.io images import "$GOT/training.tar" >/dev/null
  "$BIN/k3s" ctr -n k8s.io images ls "name==docker.io/library/$name" | grep -q "$digest" || { echo "The loaded training image is not the approved one" >&2; exit 1; }
  "$BIN/k3s" ctr -n k8s.io images tag --force "docker.io/library/$name" "docker.io/library/${name%:*}@$digest" >/dev/null
  rm -r "$GOT"
  echo "$digest"
  ;;
nodes)
  kubectl wait --for=condition=Ready node/tensorramp-control node/tensorramp-second --timeout=120s >/dev/null
  modinfo -F name wireguard >/dev/null && ip -d link show flannel-wg | grep -q wireguard || { echo "The traffic between the nodes is not encrypted" >&2; exit 1; }
  k3s secrets-encrypt status | grep -q 'Encryption Status: Enabled'
  kubectl get nodes -o json | "$CODE/.venv/bin/python" -c 'import json, sys
print(json.dumps({n["metadata"]["name"]: [n["status"]["nodeInfo"][k] for k in ("kubeletVersion", "architecture", "osImage", "containerRuntimeVersion")] for n in json.load(sys.stdin)["items"]}))'
  ;;
run)
  case "$2" in scripts/kubernetes_local.py|scripts/kubernetes_drills.py) ;; *) echo "unknown command" >&2; exit 2 ;; esac
  cd "$CODE" && exec .venv/bin/python "${@:2}"
  ;;
reset)
  systemctl is-active -q experiment-end.timer || { echo "No deadline would survive this. Not reset" >&2; exit 1; }
  cat /proc/sys/kernel/random/boot_id >"$HOME_/boot-before"
  for _ in $(seq 240); do
    "$BIN/k3s" crictl ps --label io.kubernetes.pod.namespace=tensorramp-workers -o json | grep -q '"tensorramp-[0-9a-f-]*"' && found=1 && break
    sleep 0.5
  done
  [ "${found:-}" ] || { echo "No training pod came to this machine" >&2; exit 1; }
  sleep 6  # the checkpoint of step 2 is accepted by then, the last one is not
  sync -f "$HOME_/boot-before"
  systemd-run --quiet --on-active=2 --timer-property=AccuracySec=100ms sh -c 'echo b >/proc/sysrq-trigger'
  echo "reset in 2 seconds"
  ;;
back)
  [ "$(cat /proc/sys/kernel/random/boot_id)" != "$(cat "$HOME_/boot-before")" ] || { echo "The machine was not restarted" >&2; exit 1; }
  systemctl is-active experiment-end.timer || { echo "The deadline is gone. The machine ends now" >&2; systemctl poweroff; exit 1; }
  for _ in $(seq 60); do systemctl is-active -q k3s-agent && break; sleep 2; done
  systemctl is-active k3s-agent
  ;;
collect)
  OUT=$HOME_/report
  install -d "$OUT/evidence"
  cp "$CODE"/.local/k8s/evidence/*.json "$OUT/evidence/"
  kubectl get nodes,pods,pvc,networkpolicy,resourcequota -A -o wide >"$OUT/cluster.txt"
  kubectl get events -A --sort-by=.lastTimestamp >"$OUT/events.txt"
  { . /etc/os-release; echo "$PRETTY_NAME"; uname -mr; "$BIN/k3s" --version; docker version --format '{{.Server.Version}}'; df -h / | tail -1; free -m | sed -n 2,3p; ss -Hltnu | awk '{print $1, $5}' | grep -vE ' (127\.|\[::1\])'; } >"$OUT/system.txt"
  ! grep -rlE 'postgresql(\+psycopg)?://[^:]+:[^@]{8,}@|PRIVATE KEY|K10[0-9a-f]{20}' "$OUT" || { echo "A report looks like it holds a secret; nothing was packed" >&2; exit 1; }
  tar -C "$OUT" -cJf "$HOME_/report.tar.xz" .
  echo "$HOME_/report.tar.xz"
  ;;
remove)
  systemctl disable --quiet --now k3s k3s-agent 2>/dev/null || true
  rm -f /etc/systemd/system/k3s.service /etc/systemd/system/k3s-agent.service
  systemctl daemon-reload
  pkill -f containerd-shim-runc-v2.*k8s.io || true
  sleep 2
  for _ in 1 2 3 4 5; do  # the last programs of a pod may hold a mount for some seconds
    awk '$2 ~ "^/(run/k3s|var/lib/kubelet|var/lib/rancher|run/netns/cni)" {print $2}' /proc/self/mounts | sort -r | xargs -r -n1 umount && break
    sleep 3
  done
  for link in cni0 flannel-wg; do ip link delete "$link" 2>/dev/null || true; done
  rm -rf /etc/rancher /var/lib/rancher /var/lib/kubelet /run/k3s "$KEY"
  ! pgrep -f "$BIN/k3s" && [ ! -e /var/lib/rancher ] && echo "k3s is gone"
  ;;
*) echo "unknown stage" >&2; exit 2 ;;
esac

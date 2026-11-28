#!/usr/bin/env bash
# ahmad-root-setup.sh: the ONLY root entry point for the Ahmad build.
#
# Install (after reading this file):
#   sudo install -o root -g root -m 755 ops/ahmad-root-setup.sh /usr/local/sbin/
#   echo 'kidriqrif ALL=(root) NOPASSWD: /usr/local/sbin/ahmad-root-setup.sh' | sudo tee /etc/sudoers.d/ahmad-setup
#   sudo chmod 440 /etc/sudoers.d/ahmad-setup && sudo visudo -c
# Revoke: sudo rm /etc/sudoers.d/ahmad-setup
#
# Design rules:
#   - Fixed verbs only. No verb takes a path, a package name or a command from its arguments.
#   - Root never runs git, uv, pip or Python inside a user-owned tree. Code is copied by
#     `git archive` run AS the owner and unpacked AS the ahmad user.
#   - The ahmad user gets no sudo, no docker group and no read access to the owner's home.
#   - Every step is idempotent, so it is safe to re-run.
set -euo pipefail
umask 022

OWNER="kidriqrif"                       # human account that owns the source repo
OWNER_HOME="/home/${OWNER}"
SRC_REPO="${OWNER_HOME}/ahmad"          # fixed source path
WORK_DIR="/srv/ahmad-work"              # shared work folder (root-owned parent; owner links ~/ahmad-work to it)
AHMAD_USER="ahmad"
AHMAD_HOME="/home/${AHMAD_USER}"
IPC_DIR="/run/ahmad"                    # audio frontend <-> core socket dir

OLLAMA_VERSION="v0.40.19"
OLLAMA_SHA256="8eb99f9dd91c82f4c51a2c891415bfbdf07bd43f627d82514c47dfd613d2070f"
SEARXNG_IMAGE="docker.io/searxng/searxng:latest"
SEARXNG_PORT="8888"

APT_PACKAGES=(
  git curl ca-certificates zstd rsync jq acl sqlite3
  ffmpeg sox alsa-utils pulseaudio-utils libportaudio2 portaudio19-dev libsndfile1
  espeak-ng                                   # phonemiser for Kokoro / Piper
  tesseract-ocr tesseract-ocr-msa             # OCR (English + Malay)
  kdeconnect                                  # Android pairing (texts, calls, notifications)
  docker.io docker-compose-v2                 # SearXNG only
  pipx gitleaks
  gnome-screenshot                            # GNOME screenshots (owner-side frontend only)
)

no_symlink() { [[ ! -L "$1" ]] || die "refusing: $1 is a symlink"; }
log() { printf '\033[1;34m[ahmad-root]\033[0m %s\n' "$*"; }
die() { printf '\033[1;31m[ahmad-root] error:\033[0m %s\n' "$*" >&2; exit 1; }
[[ ${EUID} -eq 0 ]] || die "run with sudo"
id "${OWNER}" >/dev/null 2>&1 || die "owner account ${OWNER} not found"

step_apt() {
  log "apt: installing system packages"
  export DEBIAN_FRONTEND=noninteractive
  apt-get update -q
  apt-get install -y -q --no-install-recommends "${APT_PACKAGES[@]}"
}

step_ollama() {
  if [[ -x /usr/local/bin/ollama ]] && /usr/local/bin/ollama --version 2>/dev/null | grep -q "${OLLAMA_VERSION#v}"; then
    log "ollama: ${OLLAMA_VERSION} already installed"
  else
    log "ollama: downloading pinned ${OLLAMA_VERSION} and verifying sha256"
    local tmp; tmp="$(mktemp -d)"; trap 'rm -rf "${tmp}"' RETURN
    curl -fsSL -o "${tmp}/ollama.tar.zst" \
      "https://github.com/ollama/ollama/releases/download/${OLLAMA_VERSION}/ollama-linux-amd64.tar.zst"
    echo "${OLLAMA_SHA256}  ${tmp}/ollama.tar.zst" | sha256sum -c - >/dev/null || die "ollama checksum mismatch"
    rm -rf /usr/local/lib/ollama
    tar --zstd -xf "${tmp}/ollama.tar.zst" -C /usr/local
  fi
  id ollama >/dev/null 2>&1 || useradd --system --home-dir /var/lib/ollama --create-home --shell /usr/sbin/nologin ollama
  cat >/etc/systemd/system/ollama.service <<'EOF'
[Unit]
Description=Ollama (local models for Ahmad, loopback only)
After=network-online.target

[Service]
User=ollama
Group=ollama
ExecStart=/usr/local/bin/ollama serve
Environment=OLLAMA_HOST=127.0.0.1:11434
Environment=OLLAMA_NUM_PARALLEL=1
Environment=OLLAMA_MAX_LOADED_MODELS=2
Environment=OLLAMA_KEEP_ALIVE=30m
Restart=always
RestartSec=3
NoNewPrivileges=true
ProtectSystem=full
PrivateTmp=true

[Install]
WantedBy=multi-user.target
EOF
  systemctl daemon-reload
  systemctl enable --now ollama.service
  log "ollama: running on 127.0.0.1:11434"
}

step_docker() {
  log "docker: enabling engine and installing SearXNG (loopback only)"
  systemctl enable --now docker.service
  install -d -m 755 /opt/searxng /opt/searxng/config
  if [[ ! -f /opt/searxng/config/settings.yml ]]; then
    local secret; secret="$(head -c 32 /dev/urandom | sha256sum | cut -d' ' -f1)"
    cat >/opt/searxng/config/settings.yml <<EOF
use_default_settings: true
server:
  secret_key: "${secret}"
  limiter: false
  image_proxy: false
  bind_address: "0.0.0.0"
search:
  safe_search: 0
  formats: [html, json]
general:
  instance_name: "ahmad-search"
EOF
  fi
  # the container runs as its own non-root uid and must be able to read its settings
  chmod 644 /opt/searxng/config/settings.yml
  cat >/opt/searxng/compose.yml <<EOF
services:
  searxng:
    image: ${SEARXNG_IMAGE}
    restart: unless-stopped
    ports: ["127.0.0.1:${SEARXNG_PORT}:8080"]
    volumes: ["/opt/searxng/config:/etc/searxng:rw"]
    cap_drop: [ALL]
    cap_add: [CHOWN, SETGID, SETUID]
EOF
  cat >/etc/systemd/system/searxng.service <<'EOF'
[Unit]
Description=SearXNG for Ahmad (docker compose, loopback only)
Requires=docker.service
After=docker.service network-online.target

[Service]
Type=oneshot
RemainAfterExit=yes
WorkingDirectory=/opt/searxng
ExecStart=/usr/bin/docker compose -f /opt/searxng/compose.yml up -d
ExecStop=/usr/bin/docker compose -f /opt/searxng/compose.yml down

[Install]
WantedBy=multi-user.target
EOF
  systemctl daemon-reload
  systemctl enable searxng.service
  systemctl restart searxng.service
  local i
  for i in $(seq 1 30); do
    if curl -fsS -o /dev/null "http://127.0.0.1:${SEARXNG_PORT}/healthz"; then
      log "searxng: healthy on http://127.0.0.1:${SEARXNG_PORT}"; return 0
    fi
    sleep 2
  done
  log "searxng: NOT healthy after 60s; container status and logs:"
  docker compose -f /opt/searxng/compose.yml ps -a || true
  docker compose -f /opt/searxng/compose.yml logs --tail 60 || true
  return 1
}

step_user() {
  if ! id "${AHMAD_USER}" >/dev/null 2>&1; then
    log "user: creating ${AHMAD_USER} (no sudo, no extra groups)"
    useradd --create-home --home-dir "${AHMAD_HOME}" --shell /bin/bash --user-group "${AHMAD_USER}"
    passwd -l "${AHMAD_USER}" >/dev/null   # no password login; reach it with sudo -iu ahmad
    # created only on first run: on re-runs ahmad owns this tree, so root must not touch it.
    install -d -o "${AHMAD_USER}" -g "${AHMAD_USER}" -m 700 "${AHMAD_HOME}/.ahmad"
  fi
  no_symlink "${AHMAD_HOME}"
  chmod 750 "${AHMAD_HOME}"

  log "user: shared work folder ${WORK_DIR}"
  install -d -o root -g root -m 755 /srv
  no_symlink "${WORK_DIR}"
  if [[ ! -d "${WORK_DIR}" ]]; then
    # subfolders are made only on first creation; afterwards root never touches paths inside,
    # because either user could swap them for symlinks.
    local d
    for d in "${WORK_DIR}" "${WORK_DIR}/notes" "${WORK_DIR}/files" "${WORK_DIR}/backups"; do
      install -d -o "${AHMAD_USER}" -g "${OWNER}" -m 2770 "${d}"
      setfacl -m "u:${OWNER}:rwx,u:${AHMAD_USER}:rwx" "${d}"
      setfacl -d -m "u:${OWNER}:rwX,u:${AHMAD_USER}:rwX" "${d}"
    done
  fi
  # ahmad gets NO access to the owner's home (not even traverse). Owner can: ln -s /srv/ahmad-work ~/ahmad-work
  setfacl -x "u:${AHMAD_USER}" "${OWNER_HOME}" 2>/dev/null || true

  log "user: IPC dir ${IPC_DIR} (owner's audio frontend <-> ahmad core)"
  cat >/etc/tmpfiles.d/ahmad.conf <<EOF
d ${IPC_DIR} 2770 ${AHMAD_USER} ${OWNER} -
EOF
  systemd-tmpfiles --create /etc/tmpfiles.d/ahmad.conf

  if ! runuser -u "${AHMAD_USER}" -- test -x "${AHMAD_HOME}/.local/bin/uv"; then
    log "user: installing uv for ${AHMAD_USER} (pipx, unprivileged)"
    runuser -u "${AHMAD_USER}" -- env HOME="${AHMAD_HOME}" pipx install uv >/dev/null
  fi
}

step_linger() {
  log "linger: services keep running while logged out"
  loginctl enable-linger "${AHMAD_USER}"
  loginctl enable-linger "${OWNER}"     # keeps the owner's PipeWire (mic/speaker) alive for the audio frontend
  # /dev/snd access normally comes from the logged-in seat; the audio group covers logged-out boots.
  usermod -aG audio "${OWNER}"
}

step_deploy() {
  id "${AHMAD_USER}" >/dev/null 2>&1 || die "run 'user' first"
  log "deploy: copying committed HEAD of ${SRC_REPO} into ${AHMAD_HOME}/app"
  local stage="${AHMAD_HOME}/app.new"
  runuser -u "${AHMAD_USER}" -- rm -rf "${stage}"
  runuser -u "${AHMAD_USER}" -- install -d -m 750 "${stage}"
  # git runs as the repo owner, tar runs as ahmad; root only connects the pipe.
  runuser -u "${OWNER}" -- git -C "${SRC_REPO}" archive --format=tar HEAD \
    | runuser -u "${AHMAD_USER}" -- tar -x -C "${stage}"
  runuser -u "${AHMAD_USER}" -- bash -c "
    set -e
    if [ -d '${AHMAD_HOME}/app/.venv' ]; then mv '${AHMAD_HOME}/app/.venv' '${stage}/.venv'; fi
    rm -rf '${AHMAD_HOME}/app' && mv '${stage}' '${AHMAD_HOME}/app'
    cd '${AHMAD_HOME}/app'
    '${AHMAD_HOME}/.local/bin/uv' sync --frozen --python 3.12 --no-dev
    install -d '${AHMAD_HOME}/.config/systemd/user'
    cp ops/systemd/ahmad-core.service '${AHMAD_HOME}/.config/systemd/user/'
  "
  step_svc daemon-reload
  log "deploy: done"
}

ahmad_systemctl() {
  systemctl --machine="${AHMAD_USER}@.host" --user "$@"
}

step_svc() {
  local action="${1:-status}"
  case "${action}" in
    daemon-reload) ahmad_systemctl daemon-reload ;;
    start|stop|restart|enable|disable|status) ahmad_systemctl "${action}" ahmad-core.service --no-pager || true ;;
    logs) journalctl _UID="$(id -u "${AHMAD_USER}")" -n 200 --no-pager ;;
    *) die "svc: unknown action '${action}' (start|stop|restart|enable|disable|status|logs|daemon-reload)" ;;
  esac
}

step_import_env() {
  # Moves KEY=VALUE lines from the owner's private staging file into ahmad's env file.
  # Root only connects the pipe: the owner's file is read AS the owner, ahmad's file is
  # written AS ahmad, so a symlink in either place can't make root read or write anything.
  id "${AHMAD_USER}" >/dev/null 2>&1 || die "run 'user' first"
  local stage="${OWNER_HOME}/.config/ahmad-staging/ahmad.env"
  runuser -u "${OWNER}" -- test -f "${stage}" || die "nothing to import at ${stage}"
  runuser -u "${OWNER}" -- cat "${stage}" | (cd / && runuser -u "${AHMAD_USER}" -- python3 -I -c '
import os, re, sys
path = os.path.expanduser("~/.ahmad/ahmad.env")
os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
cur = {}
if os.path.exists(path):
    for line in open(path):
        m = re.match(r"^([A-Z][A-Z0-9_]*)=(.*)$", line.rstrip("\n"))
        if m: cur[m.group(1)] = m.group(2)
new = 0
for line in sys.stdin:
    m = re.match(r"^([A-Z][A-Z0-9_]*)=(.*)$", line.rstrip("\n"))
    if m and m.group(2):
        cur[m.group(1)] = m.group(2); new += 1
fd = os.open(path + ".tmp", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
with os.fdopen(fd, "w") as f:
    f.writelines(f"{k}={v}\n" for k, v in sorted(cur.items()))
os.replace(path + ".tmp", path)
os.chmod(path, 0o600)
print(f"imported {new} key(s); ahmad.env now has {len(cur)} key(s): " + ", ".join(sorted(cur)))
')
  runuser -u "${OWNER}" -- shred -u "${stage}"
  log "import-env: staging file shredded"
}

step_doctor() {
  runuser -u "${AHMAD_USER}" -- bash -c "cd '${AHMAD_HOME}/app' && ./.venv/bin/ahmad doctor"
}

usage() {
  cat <<EOF
usage: ahmad-root-setup.sh <step> [action]
  apt       install system packages
  ollama    install pinned Ollama ${OLLAMA_VERSION} (sha256-checked) as a loopback system service
  docker    enable Docker and run SearXNG on 127.0.0.1:${SEARXNG_PORT}
  user      create the '${AHMAD_USER}' user, ${WORK_DIR}, ${IPC_DIR}, uv for ${AHMAD_USER}
  linger    enable linger for ${AHMAD_USER} and ${OWNER}
  all       apt ollama docker user linger
  import-env  move keys from ~${OWNER}/.config/ahmad-staging/ahmad.env into ~${AHMAD_USER}/.ahmad/ahmad.env (600), then shred the staging file
  deploy    copy committed HEAD of ${SRC_REPO} to ${AHMAD_HOME}/app and uv sync as ${AHMAD_USER}
  svc       <start|stop|restart|enable|disable|status|logs|daemon-reload> for ahmad-core
  doctor    run 'ahmad doctor' as ${AHMAD_USER}
EOF
}

case "${1:-}" in
  apt) step_apt ;;
  ollama) step_ollama ;;
  docker) step_docker ;;
  user) step_user ;;
  linger) step_linger ;;
  all) step_apt; step_ollama; step_docker; step_user; step_linger ;;
  import-env) step_import_env ;;
  deploy) step_deploy ;;
  svc) step_svc "${2:-status}" ;;
  doctor) step_doctor ;;
  *) usage; exit 2 ;;
esac

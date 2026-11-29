#!/bin/bash
# ahmad-root-setup.sh: the ONLY root entry point for the Ahmad build.
#
# Install and update: see README "Root setup". Always review the root-owned copy in /usr/local/sbin,
# never the working tree, which anything running as the owner can change.
# Revoke: sudo rm /etc/sudoers.d/ahmad-setup
#
# Design rules:
#   - Fixed verbs only. No verb takes a path, a package name or a command from its arguments.
#   - Root never operates on a path inside a tree a non-root user can write. Work inside such a
#     tree runs AS that user (as_owner / as_ahmad), so a planted symlink gains nothing.
#   - Root never runs git, uv, pip or Python inside a user-owned tree. Code is copied by
#     `git archive` run AS the owner and unpacked AS the ahmad user.
#   - The ahmad user gets no sudo, no docker group and no access to the owner's home.
#   - Every step is idempotent and reconciles existing state, so it is safe to re-run.
set -euo pipefail
umask 022
export PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin

OWNER="kidriqrif"                       # human account that owns the source repo
OWNER_HOME="/home/${OWNER}"
SRC_REPO="${OWNER_HOME}/ahmad"          # fixed source path
WORK_DIR="/srv/ahmad-work"              # shared work folder; owner links ~/ahmad-work to it
AHMAD_USER="ahmad"
AHMAD_HOME="/home/${AHMAD_USER}"
IPC_DIR="/run/ahmad"                    # audio frontend <-> core socket dir

OLLAMA_VERSION="v0.40.19"
OLLAMA_SHA256="8eb99f9dd91c82f4c51a2c891415bfbdf07bd43f627d82514c47dfd613d2070f"
OLLAMA_PORT="11434"
SEARXNG_IMAGE="docker.io/searxng/searxng:2026.11.28-d96f0ec9b@sha256:cf1291dbfb8f21585ebbaeb2665d5ecd10431c62cbbcf6503301f362a9c3f6db"
SEARXNG_PORT="8888"
UV_VERSION="0.13.10"                    # builds every release; bump only after review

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

log() { printf '\033[1;34m[ahmad-root]\033[0m %s\n' "$*"; }
die() { printf '\033[1;31m[ahmad-root] error:\033[0m %s\n' "$*" >&2; exit 1; }
no_symlink() { [[ ! -L "$1" ]] || die "refusing: $1 is a symlink"; }
as_owner() { (cd / && runuser -u "${OWNER}" -- "$@" 9>&-); }   # 9>&-: keep the root lock fd from the user
as_ahmad() { (cd / && runuser -u "${AHMAD_USER}" -- "$@" 9>&-); }
ahmad_systemctl() { systemctl --machine="${AHMAD_USER}@.host" --user "$@"; }
require_ahmad() { id "${AHMAD_USER}" >/dev/null 2>&1 || die "run 'user' first"; }

[[ ${EUID} -eq 0 ]] || die "run with sudo"
id "${OWNER}" >/dev/null 2>&1 || die "owner account ${OWNER} not found"
# One run at a time: two deploys at once would delete and rebuild the same release dir.
# /run is writable only by root, so no user can plant this path.
exec 9>/run/ahmad-root-setup.lock
flock -n 9 || die "another ahmad-root-setup.sh run is in progress"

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
    local tmp; tmp="$(mktemp -d)"
    # a RETURN trap outlives the function, so it removes itself
    trap 'rm -rf "${tmp}"; trap - RETURN' RETURN
    curl -fsSL --max-time 600 -o "${tmp}/ollama.tar.zst" \
      "https://github.com/ollama/ollama/releases/download/${OLLAMA_VERSION}/ollama-linux-amd64.tar.zst"
    echo "${OLLAMA_SHA256}  ${tmp}/ollama.tar.zst" | sha256sum -c - >/dev/null || die "ollama checksum mismatch"
    rm -rf /usr/local/lib/ollama
    tar --zstd -xf "${tmp}/ollama.tar.zst" -C /usr/local
  fi
  id ollama >/dev/null 2>&1 || useradd --system --home-dir /var/lib/ollama --create-home --shell /usr/sbin/nologin ollama
  cat >/etc/systemd/system/ollama.service <<EOF
[Unit]
Description=Ollama (local models for Ahmad, loopback only)
After=network-online.target

[Service]
User=ollama
Group=ollama
ExecStart=/usr/local/bin/ollama serve
Environment=OLLAMA_HOST=127.0.0.1:${OLLAMA_PORT}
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
  systemctl enable ollama.service
  # restart, not `enable --now`: a running process keeps its old listener otherwise
  systemctl restart ollama.service

  local deadline=$((SECONDS + 20)) addrs=""
  until addrs="$(ss -ltnH "sport = :${OLLAMA_PORT}" | awk '{print $4}')"; [[ -n "${addrs}" ]]; do
    (( SECONDS < deadline )) || die "ollama: nothing listening on ${OLLAMA_PORT} after 20s (journalctl -u ollama)"
    sleep 1
  done
  if grep -qvE "^(127\.0\.0\.1|\[::1\]):${OLLAMA_PORT}\$" <<<"${addrs}"; then
    die "ollama: listening beyond loopback: ${addrs//$'\n'/ }"
  fi
  log "ollama: running, loopback only (${addrs//$'\n'/ })"
}

step_docker() {
  log "docker: enabling engine and installing SearXNG (loopback only)"
  systemctl enable --now docker.service
  install -d -o root -g root -m 755 /opt/searxng
  # V1 mounted this dir read-write and let the container chown it; the settings file replaces it
  rm -rf --one-file-system /opt/searxng/config
  if [[ ! -f /opt/searxng/settings.yml ]]; then
    local secret; secret="$(head -c 32 /dev/urandom | sha256sum | cut -d' ' -f1)"
    (umask 077; cat >/opt/searxng/settings.yml <<EOF
use_default_settings: true
server:
  secret_key: "${secret}"
  limiter: false
  image_proxy: false
search:
  safe_search: 0
  formats: [html, json]
general:
  instance_name: "ahmad-search"
EOF
)
  fi
  chown root:root /opt/searxng/settings.yml
  chmod 600 /opt/searxng/settings.yml
  # Upstream layout (searxng/searxng container/docker-compose.yml). The image runs as root (no USER;
  # entrypoint.sh never drops privileges, so a 0600 root file is readable) and needs
  # its default capabilities; V1's cap_drop: ALL kept it from starting. Settings are root-owned and
  # read-only, and FORCE_OWNERSHIP=false stops the entrypoint from chowning them.
  cat >/opt/searxng/compose.yml <<EOF
services:
  searxng:
    image: ${SEARXNG_IMAGE}
    restart: unless-stopped
    ports: ["127.0.0.1:${SEARXNG_PORT}:8080"]
    environment: ["FORCE_OWNERSHIP=false"]
    volumes:
      - /opt/searxng/settings.yml:/etc/searxng/settings.yml:ro
      - searxng-cache:/var/cache/searxng
    security_opt: ["no-new-privileges:true"]
volumes:
  searxng-cache:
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
ExecStart=/usr/bin/docker compose -f /opt/searxng/compose.yml up -d --remove-orphans
ExecStop=/usr/bin/docker compose -f /opt/searxng/compose.yml down

[Install]
WantedBy=multi-user.target
EOF
  systemctl daemon-reload
  systemctl enable searxng.service
  systemctl restart searxng.service
  local deadline=$((SECONDS + 60))
  while (( SECONDS < deadline )); do
    if curl -fsS --max-time 3 -o /dev/null "http://127.0.0.1:${SEARXNG_PORT}/healthz"; then
      log "searxng: healthy on http://127.0.0.1:${SEARXNG_PORT}"; return 0
    fi
    sleep 2
  done
  log "searxng: NOT healthy after 60s; container status and logs:"
  docker compose -f /opt/searxng/compose.yml ps -a || true
  docker compose -f /opt/searxng/compose.yml logs --tail 60 || true
  return 1
}

check_ahmad_account() {
  local uid groups home
  uid="$(id -u "${AHMAD_USER}")"
  groups="$(id -nG "${AHMAD_USER}")"
  home="$(getent passwd "${AHMAD_USER}" | cut -d: -f6)"
  (( uid >= 1000 )) || die "refusing: ${AHMAD_USER} has system uid ${uid}"
  [[ "${groups}" == "${AHMAD_USER}" ]] \
    || die "refusing: ${AHMAD_USER} is in extra groups (${groups}); remove them with: gpasswd -d ${AHMAD_USER} <group>"
  [[ "${home}" == "${AHMAD_HOME}" ]] || die "refusing: ${AHMAD_USER} home is ${home}, expected ${AHMAD_HOME}"
  # LC_ALL=C: a translated heading would slip past the grep and pass the check
  if LC_ALL=C sudo -l -U "${AHMAD_USER}" 2>/dev/null | grep -q 'may run the following'; then
    die "refusing: ${AHMAD_USER} has sudo rights; remove them from /etc/sudoers*"
  fi
}

step_user() {
  if ! id "${AHMAD_USER}" >/dev/null 2>&1; then
    log "user: creating ${AHMAD_USER} (no sudo, no extra groups)"
    useradd --create-home --home-dir "${AHMAD_HOME}" --shell /bin/bash --user-group "${AHMAD_USER}"
    passwd -l "${AHMAD_USER}" >/dev/null   # no password login; reach it with sudo -iu ahmad
  fi
  check_ahmad_account
  # /home is root-owned, so neither home dir can be swapped under us
  no_symlink "${AHMAD_HOME}"
  chmod 750 "${AHMAD_HOME}"
  as_ahmad install -d -m 700 "${AHMAD_HOME}/.ahmad"

  log "user: shared work folder ${WORK_DIR}"
  no_symlink /srv
  install -d -o root -g root -m 755 /srv
  no_symlink "${WORK_DIR}"
  [[ ! -e "${WORK_DIR}" || -d "${WORK_DIR}" ]] || die "${WORK_DIR} exists and is not a directory"
  # Root-owned, so neither user can change its mode or ACL. Root touches nothing below it: the
  # subfolders are made by ahmad and inherit the default ACL, on first runs and re-runs alike.
  install -d -m 2770 "${WORK_DIR}"
  chown "root:${OWNER}" "${WORK_DIR}"
  chmod 2770 "${WORK_DIR}"
  setfacl -m "u:${OWNER}:rwx,u:${AHMAD_USER}:rwx,m::rwx" "${WORK_DIR}"
  setfacl -d -m "u::rwx,g::rwx,o::---,u:${OWNER}:rwx,u:${AHMAD_USER}:rwx,m::rwx" "${WORK_DIR}"
  as_ahmad mkdir -p "${WORK_DIR}/notes" "${WORK_DIR}/files" "${WORK_DIR}/backups"

  # an explicit deny entry, so a future `other` grant on the home can't leak through to ahmad.
  # The owner can still: ln -s /srv/ahmad-work ~/ahmad-work
  no_symlink "${OWNER_HOME}"
  setfacl -m "u:${AHMAD_USER}:---" "${OWNER_HOME}"

  log "user: IPC dir ${IPC_DIR} (owner's audio frontend <-> ahmad core)"
  cat >/etc/tmpfiles.d/ahmad.conf <<EOF
d ${IPC_DIR} 2770 ${AHMAD_USER} ${OWNER} -
EOF
  systemd-tmpfiles --create /etc/tmpfiles.d/ahmad.conf

  local uv_now; uv_now="$(as_ahmad "${AHMAD_HOME}/.local/bin/uv" --version 2>/dev/null || true)"
  if [[ "${uv_now}" != "uv ${UV_VERSION} "* ]]; then
    log "user: installing uv ${UV_VERSION} for ${AHMAD_USER} (pipx, unprivileged)"
    as_ahmad pipx install --force "uv==${UV_VERSION}" >/dev/null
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
  require_ahmad
  local sha
  sha="$(as_owner git -C "${SRC_REPO}" rev-parse --verify HEAD)"
  [[ "${sha}" =~ ^[0-9a-f]{40}$ ]] || die "deploy: unexpected HEAD '${sha}'"
  local rel="${AHMAD_HOME}/releases/${sha}"
  log "deploy: committed HEAD ${sha:0:12} -> ${rel}"
  # Each release is built in its final path (a venv can't be moved) and marked done only after
  # uv sync succeeds. ~/app is a symlink switched last, so a failed deploy leaves the old release live.
  # shortcut: releases are never pruned; uv hardlinks from its cache, so add pruning only if disk gets tight.
  if ! as_ahmad test -f "${rel}/.deployed"; then
    as_ahmad rm -rf "${rel}"
    as_ahmad install -d -m 750 "${AHMAD_HOME}/releases" "${rel}"
    as_owner git -C "${SRC_REPO}" archive --format=tar "${sha}" | as_ahmad tar -x -C "${rel}"
    # shellcheck disable=SC2016  # values go in as positional args, never spliced into the script
    as_ahmad bash -c 'cd "$1" && "$2/.local/bin/uv" sync --locked --python 3.12 --no-dev && touch .deployed' \
      _ "${rel}" "${AHMAD_HOME}" || die "deploy: uv sync failed; the previous release is still live"
  fi
  # shellcheck disable=SC2016  # same: positional args
  as_ahmad bash -c '
    set -e
    cd "$1"
    if [ -d app ] && [ ! -L app ]; then mv app "releases/pre-symlink.$(date +%s)"; fi
    # separate lines: set -e ignores a failure in the left side of &&
    ln -sfn "releases/$2" app.new
    mv -T app.new app
    install -d .config/systemd/user
    install -m 644 app/ops/systemd/ahmad-core.service .config/systemd/user/
  ' _ "${AHMAD_HOME}" "${sha}"
  step_svc daemon-reload
  # a running service keeps the old release's cwd and venv until restarted; try-restart skips a stopped one
  ahmad_systemctl try-restart ahmad-core.service
  log "deploy: ${sha:0:12} is live"
}

step_svc() {
  local action="${1:-status}"
  case "${action}" in
    daemon-reload) ahmad_systemctl daemon-reload ;;
    start|stop|restart|enable|disable) ahmad_systemctl "${action}" ahmad-core.service ;;
    status) ahmad_systemctl status ahmad-core.service --no-pager || [[ $? -eq 3 ]] ;;  # 3 = inactive
    logs) journalctl _UID="$(id -u "${AHMAD_USER}")" -n 200 --no-pager ;;
    *) die "svc: unknown action '${action}' (start|stop|restart|enable|disable|status|logs|daemon-reload)" ;;
  esac
}

# Runs AS ahmad. Reads KEY=VALUE lines on stdin and merges them into ~/.ahmad/ahmad.env (0600).
# Any line it can't parse aborts before anything is written. It never prints values.
IMPORT_ENV_PY=$(cat <<'PY'
import os, re, sys

LINE = re.compile(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*=\s*(.*?)\s*$")


def parse(lines, where):
    out = {}
    for n, raw in enumerate(lines, 1):
        line = raw.rstrip("\r\n")
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        m = LINE.match(line)
        if not m:
            sys.exit(f"import-env: {where} line {n} is not KEY=value; nothing changed")
        if m.group(2):
            out[m.group(1)] = m.group(2)
    return out


path = os.path.expanduser("~/.ahmad/ahmad.env")
cur = parse(open(path), path) if os.path.exists(path) else {}
new = parse(sys.stdin, "staging file")
cur.update(new)
os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)
fd = os.open(path + ".tmp", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
with os.fdopen(fd, "w") as f:
    f.writelines(f"{k}={v}\n" for k, v in sorted(cur.items()))
os.replace(path + ".tmp", path)
os.chmod(path, 0o600)
print(f"imported {len(new)} key(s); ahmad.env now has {len(cur)}: " + ", ".join(sorted(cur)))
PY
)

step_import_env() {
  # Root only connects the pipe: the owner's file is read AS the owner and ahmad's file is
  # written AS ahmad, so a symlink in either place can't make root read or write anything.
  require_ahmad
  local stage="${OWNER_HOME}/.config/ahmad-staging/ahmad.env"
  as_owner test -f "${stage}" || die "nothing to import at ${stage}"
  # Read it all before the importer starts: through a pipe, a read error part-way would only
  # show up after python had already written ahmad.env. Held in memory, never on disk.
  local data
  data="$(as_owner cat "${stage}")" || die "import-env: cannot read ${stage}; nothing changed"
  if ! printf '%s\n' "${data}" | as_ahmad python3 -I -c "${IMPORT_ENV_PY}"; then
    die "import-env: failed; ${stage} kept and ahmad.env unchanged"
  fi
  as_owner shred -u "${stage}"
  log "import-env: staging file shredded"
}

step_doctor() {
  require_ahmad
  # the PATH ahmad-core.service runs with: runuser keeps root's, which lacks ~/.local/bin (claude)
  as_ahmad env PATH="${AHMAD_HOME}/.local/bin:/usr/local/bin:/usr/bin:/bin" "${AHMAD_HOME}/app/.venv/bin/ahmad" doctor
}

usage() {
  cat <<EOF
usage: ahmad-root-setup.sh <step> [action]
  apt         install system packages
  ollama      install pinned Ollama ${OLLAMA_VERSION} (sha256-checked) as a loopback-only system service
  docker      enable Docker and run SearXNG (pinned image) on 127.0.0.1:${SEARXNG_PORT}
  user        create or check the '${AHMAD_USER}' user, ${WORK_DIR}, ${IPC_DIR}, uv for ${AHMAD_USER}
  linger      enable linger for ${AHMAD_USER} and ${OWNER}
  all         apt ollama docker user linger
  import-env  move keys from ~${OWNER}/.config/ahmad-staging/ahmad.env into ~${AHMAD_USER}/.ahmad/ahmad.env (600), then shred the staging file
  deploy      build committed HEAD of ${SRC_REPO} as a new release for ${AHMAD_USER}, then switch to it
  svc         <start|stop|restart|enable|disable|status|logs|daemon-reload> for ahmad-core
  doctor      run 'ahmad doctor' as ${AHMAD_USER}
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

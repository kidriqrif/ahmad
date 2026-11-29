#!/usr/bin/env bash
# Install or update the owner-side voice frontend: its own venv, the Kokoro voice files, a user service
# and the GNOME hotkey. Runs as the owner, never root. Re-run after pulling to update.
#   ops/install-voice.sh            install and enable (starts at next login)
#   ops/install-voice.sh --start    also (re)start it now
set -euo pipefail

[[ $EUID -ne 0 ]] || { echo "run this as your own user, not root" >&2; exit 1; }

REPO=$(cd "$(dirname "$0")/.." && pwd)
# Fixed paths, not XDG ones: the unit (%h/...) and ahmad-voice's defaults expect exactly these.
DATA=$HOME/.local/share/ahmad
VENV=$DATA/venv
VOICE_DIR=$DATA/voice
CONF=$HOME/.config
UNITS=${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user  # where systemd --user looks
HOTKEY=${AHMAD_HOTKEY:-<Super><Alt>a}
KOKORO=https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0
declare -A SHA256=(
  [kokoro-v1.0.int8.onnx]=6e742170d309016e5891a994e1ce1559c702a2ccd0075e67ef7157974f6406cb
  [voices-v1.0.bin]=bca610b8308e8d99f32e6fe4197e7ec01679264efed0cac9140fe9c29f1fbf7d
)

say() { printf '\033[1;34m[ahmad-voice]\033[0m %s\n' "$*"; }

# A separate, non-editable venv: a plain `uv sync` in the repo drops the voice extra, and the service
# shouldn't change under you while you edit the repo. The version rarely changes, so force the rebuild.
say "venv: $VENV"
(cd "$REPO" && UV_PROJECT_ENVIRONMENT=$VENV uv sync --locked --no-dev --no-editable --extra voice --reinstall-package ahmad -q)

mkdir -p "$VOICE_DIR"
for f in "${!SHA256[@]}"; do
  if [[ ! -s $VOICE_DIR/$f ]]; then
    say "downloading $f"
    curl -fL --retry 3 -o "$VOICE_DIR/$f.part" "$KOKORO/$f"
    mv "$VOICE_DIR/$f.part" "$VOICE_DIR/$f"
  fi
  echo "${SHA256[$f]}  $VOICE_DIR/$f" | sha256sum --check --quiet
done

say "speech-to-text model"
"$VENV/bin/python" -c "from faster_whisper import WhisperModel as W; W('base.en', compute_type='int8')"

mkdir -p "$CONF/ahmad" "$UNITS"
if [[ ! -e $CONF/ahmad/voice.env ]]; then
  cat > "$CONF/ahmad/voice.env" <<'ENV'
# ahmad-voice settings; restart after editing: systemctl --user restart ahmad-voice
#AHMAD_VOICE=am_michael
#AHMAD_STT_MODEL=base.en
#AHMAD_TTS_MODEL=kokoro-v1.0.int8.onnx
# seconds of quiet before Ahmad decides you have finished; lower is snappier but may cut you off
#AHMAD_END_SILENCE=0.8
ENV
fi
install -m 644 "$REPO/ops/systemd/ahmad-voice.service" "$UNITS/ahmad-voice.service"
systemctl --user daemon-reload
systemctl --user enable ahmad-voice.service
if [[ ${1:-} == --start ]]; then
  systemctl --user restart ahmad-voice.service
fi

# GNOME hotkey: press, talk, stop talking. Press again while Ahmad talks to cut him off.
if command -v gsettings >/dev/null; then
  KEYS=org.gnome.settings-daemon.plugins.media-keys
  KB=/org/gnome/settings-daemon/plugins/media-keys/custom-keybindings/ahmad-voice/
  gsettings set "$KEYS.custom-keybinding:$KB" name "Ahmad: talk"
  gsettings set "$KEYS.custom-keybinding:$KB" command "$VENV/bin/ahmad-voice trigger"
  gsettings set "$KEYS.custom-keybinding:$KB" binding "$HOTKEY"
  list=$(gsettings get "$KEYS" custom-keybindings)
  if [[ $list != *"$KB"* ]]; then
    if [[ $list == "@as []" || $list == "[]" ]]; then new="['$KB']"; else new="${list%]}, '$KB']"; fi
    gsettings set "$KEYS" custom-keybindings "$new"
  fi
  say "hotkey: $HOTKEY"
fi
say "done. Logs: journalctl --user -u ahmad-voice -f"

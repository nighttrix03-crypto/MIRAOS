#!/usr/bin/env bash
# Install zde (the current nested edition) into the user path without root.
#
#   ./scripts/install.sh            # builds release if needed and installs into ~/.local
#   PREFIX=/usr/local sudo -E ./scripts/install.sh   # system-wide install (optional)
#   ./scripts/install.sh --debug    # use the debug binary instead of release
#
# What gets installed:
#   $PREFIX/bin/zde-compositor
#   $PREFIX/bin/zde-nested          # nested-session launcher (compositor+shell)
#   $PREFIX/share/zde/shell/zde_shell/...
#   $PREFIX/share/applications/zde-nested.desktop
#   user systemd units in ~/.config/systemd/user/ (not enabled automatically)
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PREFIX="${PREFIX:-$HOME/.local}"
USE_DEBUG=0
[[ "${1:-}" == "--debug" ]] && USE_DEBUG=1

if [[ "$USE_DEBUG" -eq 1 ]]; then
  PROFILE=debug
  CARGO_FLAGS=""
else
  PROFILE=release
  CARGO_FLAGS="--release"
fi

BIN_SRC="$ROOT/compositor/target/$PROFILE/zde-compositor"

# 1) Build if the binary is missing or older than the sources.
# A copied tree (e.g. the archiso overlay, whose mkarchiso copy deliberately
# drops mode bits) may contain the binary without the execute bit; normalize
# it first so a perfectly good prebuilt binary never triggers a cargo build.
if [[ -f "$BIN_SRC" && ! -x "$BIN_SRC" ]]; then
  chmod 0755 "$BIN_SRC" 2>/dev/null || true
fi

need_build=0
if [[ ! -f "$BIN_SRC" ]]; then
  need_build=1
elif find "$ROOT/compositor/src" -name '*.rs' -newer "$BIN_SRC" 2>/dev/null | grep -q .; then
  need_build=1
fi

if [[ "$need_build" -eq 1 ]]; then
  if command -v cargo >/dev/null 2>&1; then
    echo ">> Building zde-compositor ($PROFILE)..."
    : "${CARGO_BUILD_JOBS:=3}"
    export CARGO_BUILD_JOBS CARGO_INCREMENTAL=0 CARGO_PROFILE_DEV_DEBUG=0
    # Lower I/O/CPU priority so the user's desktop does not freeze during the build.
    nice -n 19 ionice -c3 cargo build --manifest-path "$ROOT/compositor/Cargo.toml" $CARGO_FLAGS
  elif [[ -f "$BIN_SRC" ]]; then
    # Sources look newer but no toolchain is present (typical inside the ISO
    # chroot): ship the prebuilt binary instead of failing the whole install.
    echo ">> cargo unavailable; keeping the prebuilt compositor binary"
  else
    echo "ERROR: zde-compositor binary missing and cargo is not installed." >&2
    echo "       Install rust/cargo or build compositor/ once before running this script." >&2
    exit 1
  fi
fi

# 2) Install the binary and the shell.
echo ">> Installing into $PREFIX"
install -Dm755 "$BIN_SRC" "$PREFIX/bin/zde-compositor"

# 2b) Standalone lock-screen launcher (discovers the session socket and loads gtk4-layer-shell).
cat > "$PREFIX/bin/zde-lock" <<'LOCK'
#!/usr/bin/env bash
# ZDE lock screen: a standalone process that connects to the active session's Wayland socket.
set -u
PREFIX="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"
export ZDE_IPC_SOCKET="${ZDE_IPC_SOCKET:-$XDG_RUNTIME_DIR/zde/ipc.sock}"
export GSK_RENDERER="${GSK_RENDERER:-gl}"
export PYTHONPATH="$PREFIX/share/zde/shell${PYTHONPATH:+:$PYTHONPATH}"
exec python3 -m zde_shell.lock
LOCK
chmod 755 "$PREFIX/bin/zde-lock"

SHELL_DST="$PREFIX/share/zde/shell"
rm -rf "$SHELL_DST/zde_shell"
mkdir -p "$SHELL_DST"
cp -a "$ROOT/shell/zde_shell" "$SHELL_DST/"
find "$SHELL_DST" -type d -name __pycache__ -prune -exec rm -rf {} +

# 3) Nested-session launcher.
cat > "$PREFIX/bin/zde-nested" <<'LAUNCHER'
#!/usr/bin/env bash
# zde nested session: a Smithay compositor inside a window on your current desktop + a GTK4 shell.
set -u
PREFIX="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"
mkdir -p "$XDG_RUNTIME_DIR/zde"
export ZDE_WAYLAND_NAME="${ZDE_WAYLAND_NAME:-zde-wayland-0}"
export ZDE_IPC_SOCKET="${ZDE_IPC_SOCKET:-$XDG_RUNTIME_DIR/zde/ipc.sock}"
export ZDE_TERMINAL="${ZDE_TERMINAL:-foot}"
export GSK_RENDERER="${GSK_RENDERER:-gl}"
export PYTHONPATH="$PREFIX/share/zde/shell${PYTHONPATH:+:$PYTHONPATH}"

# A socket left over from a previous closed session does not block startup; the compositor removes it on launch.
# We remove it here too so it does not confuse other clients before the compositor is initialized.
rm -f "$ZDE_IPC_SOCKET"

"$PREFIX/bin/zde-compositor" &
COMP=$!
SHELL_PID=""
cleanup() {
  [[ -n "$SHELL_PID" ]] && kill -- "-$SHELL_PID" 2>/dev/null || true
  kill "$COMP" 2>/dev/null || true
  wait 2>/dev/null || true
  rm -f "$ZDE_IPC_SOCKET"
}
trap cleanup EXIT INT TERM

for _ in $(seq 1 100); do
  [[ -S "$ZDE_IPC_SOCKET" ]] && break
  kill -0 "$COMP" 2>/dev/null || { echo "zde: failed to start the compositor" >&2; exit 1; }
  sleep 0.1
done

setsid python3 -m zde_shell --ipc "$ZDE_IPC_SOCKET" &
SHELL_PID=$!
wait "$COMP"
LAUNCHER
chmod 755 "$PREFIX/bin/zde-nested"

# 4) Application menu entry.
DESKTOP_DIR="$PREFIX/share/applications"
mkdir -p "$DESKTOP_DIR"
cat > "$DESKTOP_DIR/zde-nested.desktop" <<DESKTOP
[Desktop Entry]
Type=Application
Name=zde (Nested)
Comment=Zero-Freeze Desktop — nested session for evaluation
Exec=$PREFIX/bin/zde-nested
Icon=utilities-terminal
Terminal=false
Categories=System;DesktopSettings;
DESKTOP
command -v update-desktop-database >/dev/null && update-desktop-database "$DESKTOP_DIR" 2>/dev/null || true

# 5) Documentation and protocol.
DOC_DIR="$PREFIX/share/doc/zde"
mkdir -p "$DOC_DIR"
cp -f "$ROOT/README.md" "$DOC_DIR/README.md"
cp -f "$ROOT/LICENSE" "$DOC_DIR/LICENSE" 2>/dev/null || true
cp -rf "$ROOT/protocols" "$DOC_DIR/protocols" 2>/dev/null || true

# 6) User systemd units (optional; not enabled).
# 3b) Optional silent speed engines (Blood daemons + Rust PE scanner).
# Failure here never blocks the main install: the apps fall back to pure
# Python parsers when an engine binary is missing.
if [[ -x "$ROOT/scripts/build-engines.sh" ]]; then
  echo ">> Building silent engines (best effort)..."
  "$ROOT/scripts/build-engines.sh" 2>&1 | tail -4 \
    || echo "!! engine build skipped (needs the blood toolchain and rust)"
fi

# 3c) Record the installed commit for the OTA updater (mira-update).
if [[ -d "$ROOT/.git" ]]; then
  mkdir -p "$PREFIX/share/miraos"
  git -C "$ROOT" rev-parse HEAD > "$PREFIX/share/miraos/installed-version" \
    2>/dev/null || true
fi

USER_UNIT_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
mkdir -p "$USER_UNIT_DIR"
for unit in zde-compositor.service zde-shell.service; do
  sed "s#@PREFIX@#$PREFIX#g" "$ROOT/systemd/$unit" > "$USER_UNIT_DIR/$unit"
done
if command -v systemctl >/dev/null; then
  systemctl --user daemon-reload 2>/dev/null || true
fi

cat <<DONE

OK - zde installed into: $PREFIX

To run now (without systemd):
    $PREFIX/bin/zde-nested

Or from the application menu: “zde (Nested)”.

User systemd units (optional, inside your current graphical session):
    systemctl --user start zde-compositor.service zde-shell.service
    systemctl --user status zde-compositor.service zde-shell.service

Note: this is a nested edition (a window on top of an existing desktop). Direct
KMS/DRM operation without a host surface requires the DRM backend (roadmap).
DONE

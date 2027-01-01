#!/usr/bin/env bash
# Install ZDE as a Wayland session in SDDM/GDM (requires root).
#
#   ./scripts/install-session.sh
#
# Installs:
#   /usr/local/bin/zde-compositor
#   /usr/local/bin/zde-session
#   /usr/local/share/zde/shell/zde_shell/...
#   /usr/share/wayland-sessions/zde.desktop
#
# Warning: actual login from SDDM requires a DRM backend in the compositor. The
# current winit build is intended for nested operation on top of an existing surface.
# See the README "Roadmap".
set -euo pipefail

if [[ "$(id -u)" -ne 0 ]]; then
  echo "Re-run with root privileges:  sudo -E $0" >&2
  exit 1
fi

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PREFIX=/usr/local

echo ">> Building release (CARGO_BUILD_JOBS=${CARGO_BUILD_JOBS:-3})..."
export CARGO_BUILD_JOBS="${CARGO_BUILD_JOBS:-3}"
export CARGO_INCREMENTAL=0 CARGO_PROFILE_DEV_DEBUG=0
nice -n 19 ionice -c3 cargo build --release --manifest-path "$ROOT/compositor/Cargo.toml"

install -Dm755 "$ROOT/compositor/target/release/zde-compositor" "$PREFIX/bin/zde-compositor"
install -Dm755 "$ROOT/session/zde-session" "$PREFIX/bin/zde-session"

mkdir -p "$PREFIX/share/zde/shell"
rm -rf "$PREFIX/share/zde/shell/zde_shell"
cp -a "$ROOT/shell/zde_shell" "$PREFIX/share/zde/shell/"
find "$PREFIX/share/zde/shell" -type d -name __pycache__ -prune -exec rm -rf {} +

install -Dm644 "$ROOT/session/wayland-sessions/zde.desktop" \
  /usr/share/wayland-sessions/zde.desktop

echo "OK - ZDE session installed. It will appear in SDDM after you log out."
echo "   Reminder: full direct login requires the DRM backend."

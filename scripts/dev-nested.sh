#!/usr/bin/env bash
# Run zde inside a nested window on your current session (no logout needed)
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

# Important: do not replace XDG_RUNTIME_DIR with a new value, because winit looks
# for the host session's Wayland socket ($WAYLAND_DISPLAY) inside this directory.
# We only ensure a valid value if it is missing (launch from VT/systemd).
export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"
mkdir -p "$XDG_RUNTIME_DIR/zde"

# Tuned for 6GB RAM + 5900 RPM HDD
export CARGO_BUILD_JOBS="${CARGO_BUILD_JOBS:-3}"
export CARGO_PROFILE_DEV_DEBUG=0
export CARGO_INCREMENTAL=0
# GTK4 on Haswell: GL/GLES renderer only (Vulkan is missing and causes slowdown/warnings).
export GSK_RENDERER="${GSK_RENDERER:-gl}"
export ZDE_WAYLAND_NAME="${ZDE_WAYLAND_NAME:-zde-wayland-0}"
# Development socket separate from the system service socket so they do not conflict.
export ZDE_IPC_SOCKET="${ZDE_IPC_SOCKET:-${XDG_RUNTIME_DIR}/zde/ipc-dev.sock}"
export ZDE_TERMINAL="${ZDE_TERMINAL:-foot}"

COMPOSITOR_BIN="${ROOT}/compositor/target/debug/zde-compositor"
if [[ ! -x "$COMPOSITOR_BIN" || "${1:-}" == "--build" ]]; then
    (cd "$ROOT/compositor" && cargo build)
fi

cleanup() {
    kill "${SHELL_PID:-}" "${COMP_PID:-}" 2>/dev/null || true
    wait "${SHELL_PID:-}" "${COMP_PID:-}" 2>/dev/null || true
}
trap cleanup EXIT INT TERM

"$COMPOSITOR_BIN" &
COMP_PID=$!

# Wait for the IPC socket (up to 5 seconds, without hacks)
for _ in $(seq 1 50); do
    [[ -S "$ZDE_IPC_SOCKET" ]] && break
    sleep 0.1
done

PYTHONPATH="${ROOT}/shell" python3 -m zde_shell --ipc "$ZDE_IPC_SOCKET" &
SHELL_PID=$!

echo "zde: nested compositor + shell running. Shortcuts:"
echo "  Mod+Return=terminal | Mod+Q=close | Mod+D=launcher | Mod+Space=layout"
echo "  Mod+1..5=workspaces | Print / Mod+Shift+S=screenshot | Mod+Shift+Esc=quit"
wait "$COMP_PID"

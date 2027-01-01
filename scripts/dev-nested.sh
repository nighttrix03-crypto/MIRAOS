#!/usr/bin/env bash
# تشغيل zde داخل نافذة متداخلة على جلستك الحالية (لا تسجيل خروج)
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

# مهم: لا نستبدل XDG_RUNTIME_DIR بقيمة جديدة، لأن winit يبحث عن مقبس
# Wayland الخاص بالجلسة المضيفة ($WAYLAND_DISPLAY) داخل هذا المجلد.
# نكتفي بضمان قيمة صحيحة إن لم تكن موجودة (تشغيل من VT/systemd).
export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"
mkdir -p "$XDG_RUNTIME_DIR/zde"

# مُحسّنة لـ 6GB RAM + HDD 5900 RPM
export CARGO_BUILD_JOBS="${CARGO_BUILD_JOBS:-3}"
export CARGO_PROFILE_DEV_DEBUG=0
export CARGO_INCREMENTAL=0
# GTK4 على Haswell: عارض GL/GLES فقط (Vulkan ناقص ويسبب بطء/تحذيرات).
export GSK_RENDERER="${GSK_RENDERER:-gl}"
export ZDE_WAYLAND_NAME="${ZDE_WAYLAND_NAME:-zde-wayland-0}"
# مقبس تطوير منفصل عن مقبس خدمة النظام حتى لا يتعارضا.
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

# انتظار مقبس IPC (حتى 5 ثوانٍ دون قرصنة)
for _ in $(seq 1 50); do
    [[ -S "$ZDE_IPC_SOCKET" ]] && break
    sleep 0.1
done

PYTHONPATH="${ROOT}/shell" python3 -m zde_shell --ipc "$ZDE_IPC_SOCKET" &
SHELL_PID=$!

echo "zde: nested + shell يعملان. الاختصارات:"
echo "  Mod+Return=طرفية | Mod+Q=إغلاق | Mod+D=مشغّل | Mod+Space=تخطيط"
echo "  Mod+1..5=مساحات | Print / Mod+Shift+S=لقطة | Mod+Shift+Esc=خروج"
wait "$COMP_PID"

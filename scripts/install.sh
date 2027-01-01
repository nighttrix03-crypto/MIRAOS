#!/usr/bin/env bash
# تثبيت zde (النسخة المتداخلة الحالية) في مسار المستخدم بدون root.
#
#   ./scripts/install.sh            # يبني release إن لزم ويثبّت في ~/.local
#   PREFIX=/usr/local sudo -E ./scripts/install.sh   # تثبيت نظامي (اختياري)
#   ./scripts/install.sh --debug    # استخدم ثنائي debug بدل release
#
# ما يُثبَّت:
#   $PREFIX/bin/zde-compositor
#   $PREFIX/bin/zde-nested          # مُشغّل الجلسة المتداخلة (مركّب+شل)
#   $PREFIX/share/zde/shell/zde_shell/...
#   $PREFIX/share/applications/zde-nested.desktop
#   وحدات systemd للمستخدم في ~/.config/systemd/user/ (لا تُفعَّل تلقائياً)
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

# 1) البناء إن لم يكن الثنائي موجوداً أو أقدم من المصادر.
need_build=0
if [[ ! -x "$BIN_SRC" ]]; then
  need_build=1
else
  newest_src="$(find "$ROOT/compositor/src" -name '*.rs' -printf '%T@\n' 2>/dev/null | sort -nr | head -1 || echo 0)"
  bin_time="$(stat -c %Y "$BIN_SRC" 2>/dev/null || echo 0)"
  # %T@ كسور؛ نقارن بصورة تقريبية عبر find -newer أسهل وأدق:
  if find "$ROOT/compositor/src" -name '*.rs' -newer "$BIN_SRC" | grep -q .; then
    need_build=1
  fi
  unset newest_src bin_time
fi

if [[ "$need_build" -eq 1 ]]; then
  echo ">> بناء zde-compositor ($PROFILE)..."
  : "${CARGO_BUILD_JOBS:=3}"
  export CARGO_BUILD_JOBS CARGO_INCREMENTAL=0 CARGO_PROFILE_DEV_DEBUG=0
  # خفض أولوية الإدخال/المعالجة حتى لا يتجمد سطح المستخدم أثناء البناء.
  nice -n 19 ionice -c3 cargo build --manifest-path "$ROOT/compositor/Cargo.toml" $CARGO_FLAGS
fi

# 2) تثبيت الثنائي والشل.
echo ">> التثبيت في $PREFIX"
install -Dm755 "$BIN_SRC" "$PREFIX/bin/zde-compositor"

# 2b) مُشغّل شاشة القفل المستقلة (يكتشف مقبس الجلسة ويحمّل gtk4-layer-shell).
cat > "$PREFIX/bin/zde-lock" <<'LOCK'
#!/usr/bin/env bash
# شاشة قفل ZDE: عملية مستقلة تتصل بمقبس Wayland للجلسة النشطة.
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

# 3) مُشغّل الجلسة المتداخلة.
cat > "$PREFIX/bin/zde-nested" <<'LAUNCHER'
#!/usr/bin/env bash
# جلسة zde المتداخلة: مركّب Smithay داخل نافذة على سطحك الحالي + شل GTK4.
set -u
PREFIX="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
export XDG_RUNTIME_DIR="${XDG_RUNTIME_DIR:-/run/user/$(id -u)}"
mkdir -p "$XDG_RUNTIME_DIR/zde"
export ZDE_WAYLAND_NAME="${ZDE_WAYLAND_NAME:-zde-wayland-0}"
export ZDE_IPC_SOCKET="${ZDE_IPC_SOCKET:-$XDG_RUNTIME_DIR/zde/ipc.sock}"
export ZDE_TERMINAL="${ZDE_TERMINAL:-foot}"
export GSK_RENDERER="${GSK_RENDERER:-gl}"
export PYTHONPATH="$PREFIX/share/zde/shell${PYTHONPATH:+:$PYTHONPATH}"

# المقبس المتبقي من جلسة سابقة مغلقة لا يمنع البدء؛ المُركّب يزيله عند الإقلاع.
# نزيله هنا أيضاً حتى لا يربك عملاء آخرين قبل تهيئة المُركّب.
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
  kill -0 "$COMP" 2>/dev/null || { echo "zde: فشل بدء المركّب" >&2; exit 1; }
  sleep 0.1
done

setsid python3 -m zde_shell --ipc "$ZDE_IPC_SOCKET" &
SHELL_PID=$!
wait "$COMP"
LAUNCHER
chmod 755 "$PREFIX/bin/zde-nested"

# 4) إدخال قائمة التطبيقات.
DESKTOP_DIR="$PREFIX/share/applications"
mkdir -p "$DESKTOP_DIR"
cat > "$DESKTOP_DIR/zde-nested.desktop" <<DESKTOP
[Desktop Entry]
Type=Application
Name=zde (Nested)
Comment=Zero-Freeze Desktop — جلسة متداخلة للتجربة
Exec=$PREFIX/bin/zde-nested
Icon=utilities-terminal
Terminal=false
Categories=System;DesktopSettings;
DESKTOP
command -v update-desktop-database >/dev/null && update-desktop-database "$DESKTOP_DIR" 2>/dev/null || true

# 5) الوثائق والبروتوكول.
DOC_DIR="$PREFIX/share/doc/zde"
mkdir -p "$DOC_DIR"
cp -f "$ROOT/README.md" "$DOC_DIR/README.md"
cp -f "$ROOT/LICENSE" "$DOC_DIR/LICENSE" 2>/dev/null || true
cp -rf "$ROOT/protocols" "$DOC_DIR/protocols" 2>/dev/null || true

# 6) وحدات systemd للمستخدم (اختيارية؛ لا تُفعَّل).
USER_UNIT_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
mkdir -p "$USER_UNIT_DIR"
for unit in zde-compositor.service zde-shell.service; do
  sed "s#@PREFIX@#$PREFIX#g" "$ROOT/systemd/$unit" > "$USER_UNIT_DIR/$unit"
done
if command -v systemctl >/dev/null; then
  systemctl --user daemon-reload 2>/dev/null || true
fi

cat <<DONE

✅ تم تثبيت zde في: $PREFIX

للتشغيل الآن (دون systemd):
    $PREFIX/bin/zde-nested

أو من قائمة التطبيقات: «zde (Nested)».

وحدات systemd للمستخدم (اختياري، داخل جلستك الرسومية الحالية):
    systemctl --user start zde-compositor.service zde-shell.service
    systemctl --user status zde-compositor.service zde-shell.service

ملاحظة: هذه نسخة متداخلة (نافذة فوق سطح موجود). التشغيل المباشر على
KMS/DRM بدون سطح مضيف يتطلب وحدة DRM الخلفية (خارطة الطريق).
DONE

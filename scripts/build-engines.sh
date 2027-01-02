#!/usr/bin/env bash
# Build and install the silent MiraOS speed engines into ~/.local/bin:
#
#   mira-blood-metrics  (Blood)  CPU / RAM / temperature vitals JSON
#   mira-blood-scan     (Blood)  lightning-fast application + hardware index
#   mira-pe-scanner     (Rust)   PE header + import table scanner
#
# The apps and the shell call these engines when present and fall back to
# pure Python parsers when they are not, so MiraOS works either way.
#
# Requirements: the Blood toolchain in ~/.blood/bin and a Rust toolchain.
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
BIN_DST="$HOME/.local/bin"
export PATH="$HOME/.blood/bin:$PATH"

mkdir -p "$BIN_DST"

# 1) Blood daemons.
if command -v blood >/dev/null 2>&1; then
  for daemon in mira-blood-metrics mira-blood-scan; do
    echo "==> building $daemon (blood)"
    (
      cd "$ROOT/daemons/$daemon"
      blood check
      blood build -o "$BIN_DST/$daemon"
    )
  done
else
  echo "!! blood toolchain not found in ~/.blood/bin — skipping Blood daemons"
fi

# 2) Rust PE scanner.
echo "==> building mira-pe-scanner (cargo)"
(
  cd "$ROOT/engines/mira-pe-scanner"
  CARGO_BUILD_JOBS=3 CARGO_PROFILE_DEV_DEBUG=0 CARGO_INCREMENTAL=0 \
    cargo build --release
  install -m 0755 target/release/mira-pe-scanner "$BIN_DST/mira-pe-scanner"
)

echo "==> engines installed:"
ls -la "$BIN_DST" | grep -E "mira-blood|mira-pe" || true
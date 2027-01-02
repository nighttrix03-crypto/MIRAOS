#!/usr/bin/env bash
# Build the final MiraOS-2.0 bootable ISO inside an isolated Arch Linux
# container (mkarchiso only runs on Arch; the host may be any distro).
#
#   ./scripts/build-iso.sh            # full build (stages + container + ISO)
#   SKIP_STAGE=1 ./scripts/build-iso.sh   # reuse the existing staging tree
#
# What it does:
#   1. Stages the repository into packaging/archiso/airootfs/opt/miraos/zde
#      (excluding .git, build caches and the Rust target dir) and drops the
#      prebuilt compositor binary in, so the ISO build never compiles Rust.
#   2. Runs an archlinux:latest container (privileged, SELinux label off)
#      that installs archiso + tools and executes mkarchiso with a scratch
#      work directory that is deleted right after the build (HDD-friendly).
#   3. Renames the result to MiraOS-2.0-x86_64.iso in ~/Downloads and
#      verifies the ISO 9660/El Torito tables.
#
# Memory-safe Rust flags are exported for any fallback build inside the
# container (CARGO_BUILD_JOBS=2, no debug info, no incremental cache).
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PROFILE="$ROOT/packaging/archiso"
STAGE="$PROFILE/airootfs/opt/miraos/zde"
OUT_DIR="${OUT_DIR:-$HOME/Downloads}"
FINAL_ISO="$OUT_DIR/MiraOS-2.0-x86_64.iso"
COMPOSITOR_BIN="$ROOT/compositor/target/release/zde-compositor"

mkdir -p "$OUT_DIR"

# --------------------------------------------------------------------------
# 1) Stage the source tree (idempotent; build artifacts stay out).
# --------------------------------------------------------------------------
if [[ "${SKIP_STAGE:-0}" != "1" ]]; then
  echo "==> Staging the ZDE tree into the profile overlay..."
  rm -rf "$STAGE"
  mkdir -p "$STAGE"
  rsync -a \
    --exclude='.git' \
    --exclude='compositor/target' \
    --exclude='__pycache__' \
    --exclude='*.pyc' \
    --exclude='packaging/archiso/airootfs/opt' \
    --exclude='*.iso' \
    "$ROOT/" "$STAGE/"
  # Prebuilt compositor binary: the ISO reuses it instead of compiling Rust.
  if [[ -x "$COMPOSITOR_BIN" ]]; then
    mkdir -p "$STAGE/compositor/target/release"
    install -m 0755 "$COMPOSITOR_BIN" \
      "$STAGE/compositor/target/release/zde-compositor"
    echo "    staged prebuilt compositor binary"
  else
    echo "    WARNING: no prebuilt compositor; the chroot would build Rust" >&2
  fi
  du -sh "$STAGE" | awk '{print "    staging size:", $1}'
fi

# --------------------------------------------------------------------------
# 2) Build inside an isolated Arch Linux container.
# --------------------------------------------------------------------------
command -v podman >/dev/null 2>&1 || { echo "podman is required" >&2; exit 1; }

echo "==> Building the ISO in an archlinux:latest container (this downloads"
echo "    the full package set and can take a while on slow links)..."

# Persistent pacman package cache: keeps subsequent ISO rebuilds fast on
# slow links (the tarballs are reused by the next container run).
PACMAN_CACHE="${MIRAOS_PACMAN_CACHE:-$HOME/.cache/miraos-iso-pacman}"
mkdir -p "$PACMAN_CACHE"

# Rootful + privileged: mkarchiso mounts squashfs/loop images and chroots.
# label=disable keeps SELinux from relabeling the user's repository.
pkexec podman run --rm --privileged \
  --security-opt label=disable \
  -v "$ROOT:/workspace:z" \
  -v "$OUT_DIR:/output:z" \
  -v "$PACMAN_CACHE:/var/cache/pacman/pkg:z" \
  archlinux:latest \
  bash -euo pipefail -c '
    echo "[container] refreshing keyring and installing build tools..."
    pacman-key --init >/dev/null 2>&1 || true
    pacman-key --populate archlinux >/dev/null 2>&1 || true
    pacman -Sy --noconfirm archlinux-keyring >/dev/null
    pacman -S --noconfirm --needed archiso squashfs-tools grub mtools \
      dosfstools xorriso

    # Memory-safe flags for any fallback Rust build inside the chroot.
    export CARGO_BUILD_JOBS=2
    export CARGO_PROFILE_DEV_DEBUG=0
    export CARGO_INCREMENTAL=0

    echo "[container] running mkarchiso..."
    mkarchiso -v -w /tmp/archiso-work -o /output /workspace/packaging/archiso

    # Verify the generated UEFI boot entry before discarding the work tree.
    # (A missing entry means systemd-boot would show an empty menu.)
    if [[ -d /tmp/archiso-work/iso ]]; then
      entry=/tmp/archiso-work/iso/loader/entries/mira-os-x86_64.conf
      if [[ ! -s "$entry" ]]; then
        echo "ERROR: UEFI boot entry missing from the built ISO tree" >&2
        exit 1
      fi
      if ! grep -q "vmlinuz-linux" "$entry"; then
        echo "ERROR: UEFI boot entry has no kernel path" >&2
        exit 1
      fi
      echo "[container] UEFI boot entry verified:"
      cat "$entry"
    fi

    # Free the scratch directory immediately (HDD-friendly).
    rm -rf /tmp/archiso-work
    echo "[container] work directory removed"
  '

# --------------------------------------------------------------------------
# 3) Normalize the output name and verify.
# --------------------------------------------------------------------------
BUILT="$(ls -t "$OUT_DIR"/MiraOS-2.0-*-x86_64.iso 2>/dev/null | head -1 || true)"
if [[ -z "$BUILT" ]]; then
  echo "!! no ISO found in $OUT_DIR after the build" >&2
  exit 1
fi
if [[ "$BUILT" != "$FINAL_ISO" ]]; then
  mv -f "$BUILT" "$FINAL_ISO"
fi

echo "==> Verifying $FINAL_ISO"
file "$FINAL_ISO"
ls -lh "$FINAL_ISO" | awk '{print "    size:", $5}'
if command -v isoinfo >/dev/null 2>&1; then
  isoinfo -d -i "$FINAL_ISO" 2>/dev/null | head -8
elif command -v xorriso >/dev/null 2>&1; then
  xorriso -indev "$FINAL_ISO" -toc 2>/dev/null | head -8
else
  echo "    (install xorriso/genisoimage on the host for a full table dump)"
fi
echo "OK - $FINAL_ISO is ready for USB burning or QEMU/VirtualBox."
#!/usr/bin/env bash
# Distribution-independent tuning to reduce disk I/O and prevent swap freezes on slow HDDs
set -euo pipefail

DRY_RUN=0
[[ "${1:-}" == "--dry-run" ]] && DRY_RUN=1

run() {
    if [[ $DRY_RUN == 1 ]]; then
        echo "[dry-run] $*"
    else
        echo "[run] $*"
        "$@"
    fi
}

SYSCTL_FILE=/etc/sysctl.d/99-zde.conf
ZRAM_FILE=/etc/systemd/zram-generator.conf

echo "==> sysctl: reduce batched writes and keep the inode cache"
if [[ $DRY_RUN == 1 ]]; then
    cat <<'EOF'
[dry-run] /etc/sysctl.d/99-zde.conf
vm.swappiness = 1
vm.vfs_cache_pressure = 50
vm.dirty_background_ratio = 2
vm.dirty_ratio = 5
EOF
else
    tee "$SYSCTL_FILE" >/dev/null <<'EOF'
# zde: tuned for 6GB RAM + 5900 RPM HDD
vm.swappiness = 1
vm.vfs_cache_pressure = 50
vm.dirty_background_ratio = 2
vm.dirty_ratio = 5
EOF
    sysctl --system >/dev/null
fi

if command -v systemctl >/dev/null 2>&1; then
    echo "==> Disabling background indexing services (if present)"
    for unit in \
        tracker-miner-fs-3.service tracker-extract-3.service \
        tracker-miner-fs.service tracker-extract.service \
        updatedb.timer man-db.timer pkgfile-update.timer \
        packagekit.service; do
        if systemctl list-unit-files "$unit" >/dev/null 2>&1; then
            run systemctl mask --now "$unit" || true
        fi
    done

    echo "==> zram (lz4) if zram-generator is installed"
    if systemctl list-unit-files zram-generator.target >/dev/null 2>&1 || [[ -x /usr/lib/systemd/system-generators/zram-generator ]]; then
        if [[ $DRY_RUN == 1 ]]; then
            cat <<'EOF'
[dry-run] /etc/systemd/zram-generator.conf
[zram0]
zram-size = min(ram / 3, 2048)
compression-algorithm = lz4
EOF
        else
            tee "$ZRAM_FILE" >/dev/null <<'EOF'
[zram0]
zram-size = min(ram / 3, 2048)
compression-algorithm = lz4
EOF
            run systemctl daemon-reexec
            run systemctl start zram0.swap || true
        fi
    else
        echo "    zram-generator is not installed: sudo dnf install zram-generator (or pacman -S zram-generator)"
    fi

    echo "==> Keep system logs in memory only (reduce HDD writes)"
    if [[ -d /etc/systemd/journald.conf.d ]]; then
        if [[ $DRY_RUN == 1 ]]; then
            echo "[dry-run] /etc/systemd/journald.conf.d/99-zde.conf : Storage=volatile"
        else
            tee /etc/systemd/journald.conf.d/99-zde.conf >/dev/null <<'EOF'
[Journal]
Storage=volatile
RateLimitIntervalSec=10s
RateLimitBurst=50
EOF
            run systemctl restart systemd-journald
        fi
    fi
fi

echo "Done. Review changes before applying with: $0 --dry-run"

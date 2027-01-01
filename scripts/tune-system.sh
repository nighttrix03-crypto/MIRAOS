#!/usr/bin/env bash
# ضبط مستقل عن التوزيعة لتقليل Disk I/O ومنع تجميد الـ Swap على HDD بطيء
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

echo "==> sysctl: تقليل الكتابة المتجمّعة والإبقاء على كاش الـ inodes"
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
# zde: مخصّص لـ 6GB RAM + HDD 5900 RPM
vm.swappiness = 1
vm.vfs_cache_pressure = 50
vm.dirty_background_ratio = 2
vm.dirty_ratio = 5
EOF
    sysctl --system >/dev/null
fi

if command -v systemctl >/dev/null 2>&1; then
    echo "==> تعطيل خدمات الفهرسة الخلفية (إن وُجدت)"
    for unit in \
        tracker-miner-fs-3.service tracker-extract-3.service \
        tracker-miner-fs.service tracker-extract.service \
        updatedb.timer man-db.timer pkgfile-update.timer \
        packagekit.service; do
        if systemctl list-unit-files "$unit" >/dev/null 2>&1; then
            run systemctl mask --now "$unit" || true
        fi
    done

    echo "==> zram (lz4) إن كان zram-generator مثبّتاً"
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
        echo "    zram-generator غير مثبّت: sudo dnf install zram-generator (أو pacman -S zram-generator)"
    fi

    echo "==> سجلات النظام في الذاكرة فقط (تقليل كتابات HDD)"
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

echo "تم. راجع التغييرات قبل التطبيق بـ: $0 --dry-run"

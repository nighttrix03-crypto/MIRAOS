"""Mira Smart Guard — lightweight system health monitor and smart cleaner.

Checks RAM/ZRAM pressure, disk usage and pending updates, and offers one
tap memory freeing when pressure is high. All strings go through the
shared i18n engine; the process exits fully when the window closes.
"""

from __future__ import annotations

import shutil
import subprocess
import threading

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import GLib, Gtk  # noqa: E402

from .common import blood_metrics, init_i18n, settings


def _read_meminfo() -> dict[str, int]:
    data: dict[str, int] = {}
    try:
        for line in open("/proc/meminfo", encoding="utf-8"):
            parts = line.split(":", 1)
            if len(parts) == 2:
                try:
                    data[parts[0].strip()] = int(parts[1].split()[0])
                except ValueError:
                    pass
    except OSError:
        pass
    return data


def _zram_total_kb() -> int:
    """Total size of zram block devices in KiB (0 when no ZRAM is present)."""
    import os

    total = 0
    try:
        for dev in os.listdir("/sys/block"):
            if dev.startswith("zram"):
                size = open(f"/sys/block/{dev}/size", encoding="utf-8").read().strip()
                try:
                    total += int(size) * 512 // 1024  # sectors (512B) to KiB
                except ValueError:
                    pass
    except OSError:
        pass
    return total


def _detect_manager() -> tuple[str, list[str]]:
    """(manager id, check-update command) for the host distro."""
    if shutil.which("dnf"):
        return "dnf", ["dnf", "-q", "check-update"]
    if shutil.which("pacman"):
        return "pacman", ["pacman", "-Sy", "--quiet"]
    if shutil.which("apt-get"):
        return "apt", ["apt-get", "-s", "upgrade"]
    return "", []


def build_guard(win: Gtk.ApplicationWindow, _app) -> None:
    i18n = init_i18n(settings())

    def tr(key: str) -> str:
        return i18n.tr(key)

    root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
    root.set_margin_top(20); root.set_margin_bottom(18)
    root.set_margin_start(22); root.set_margin_end(22)
    win.set_child(root)

    head = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
    logo = Gtk.Image.new_from_icon_name("zde-guard")
    logo.set_pixel_size(44)
    head.append(logo)
    titles = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
    h = Gtk.Label(label=tr("Smart Guard")); h.add_css_class("h1"); h.set_xalign(0)
    s = Gtk.Label(label=tr("System health, memory pressure and updates"))
    s.add_css_class("muted"); s.set_xalign(0)
    titles.append(h); titles.append(s)
    head.append(titles)
    root.append(head)

    # ---- Memory card ----
    mem_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
    mem_card.add_css_class("card")
    mem_title = Gtk.Label(label=tr("Memory")); mem_title.set_xalign(0)
    mem_title.add_css_class("chip")
    mem_card.append(mem_title)
    mem_bar = Gtk.ProgressBar(); mem_bar.set_show_text(True)
    mem_card.append(mem_bar)
    mem_detail = Gtk.Label(xalign=0); mem_detail.add_css_class("muted")
    mem_card.append(mem_detail)
    zram_label = Gtk.Label(xalign=0); zram_label.add_css_class("muted")
    mem_card.append(zram_label)
    vitals_label = Gtk.Label(xalign=0); vitals_label.add_css_class("muted")
    mem_card.append(vitals_label)
    free_btn = Gtk.Button(label=tr("Free memory")); free_btn.add_css_class("primary")
    free_btn.connect("clicked", lambda _b: free_memory(status_label))
    mem_card.append(free_btn)
    root.append(mem_card)

    # ---- Disk card ----
    disk_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
    disk_card.add_css_class("card")
    disk_title = Gtk.Label(label=tr("Disk")); disk_title.set_xalign(0)
    disk_title.add_css_class("chip")
    disk_card.append(disk_title)
    disk_bar = Gtk.ProgressBar(); disk_bar.set_show_text(True)
    disk_card.append(disk_bar)
    disk_detail = Gtk.Label(xalign=0); disk_detail.add_css_class("muted")
    disk_card.append(disk_detail)
    root.append(disk_card)

    # ---- Updates card ----
    upd_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
    upd_card.add_css_class("card")
    upd_title = Gtk.Label(label=tr("Check for updates")); upd_title.set_xalign(0)
    upd_title.add_css_class("chip")
    upd_card.append(upd_title)
    mgr_id, mgr_cmd = _detect_manager()
    mgr_label = Gtk.Label(xalign=0); mgr_label.add_css_class("muted")
    mgr_label.set_text(tr("Package manager") + ": " + (mgr_id or tr("missing")))
    upd_card.append(mgr_label)
    check_btn = Gtk.Button(label=tr("Check for updates")); check_btn.add_css_class("ghost")
    # MiraOS cloud updates (OTA) straight from the official repository.
    ota_btn = Gtk.Button(label=tr("Check MiraOS updates"))
    ota_btn.add_css_class("ghost")
    def launch_ota(_b):
        updater = shutil.which("mira-update")
        if updater:
            subprocess.Popen([updater], stdin=subprocess.DEVNULL,
                             stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, start_new_session=True)
    ota_btn.connect("clicked", launch_ota)
    upd_btn_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
    upd_btn_row.append(check_btn); upd_btn_row.append(ota_btn)
    upd_list = Gtk.ListBox(); upd_list.add_css_class("card")
    upd_card.append(upd_btn_row)
    upd_card.append(upd_list)
    root.append(upd_card)

    status_label = Gtk.Label(xalign=0); status_label.add_css_class("muted")
    root.append(status_label)

    def refresh():
        info = _read_meminfo()
        total = info.get("MemTotal", 0) or 1
        avail = info.get("MemAvailable", total // 2)
        used_pct = 1.0 - avail / total
        mem_bar.set_fraction(used_pct)
        mem_bar.set_text(f"{used_pct * 100:.0f}%")
        mem_detail.set_text(
            f"{avail / 1048576:.1f} GiB " + tr("available") +
            f" / {total / 1048576:.1f} GiB")
        zram = _zram_total_kb()
        zram_label.set_text(
            ("ZRAM: " + f"{zram / 1024:.1f} MiB") if zram else tr("ZRAM") + ": " + tr("missing"))
        if used_pct > 0.85:
            status_label.set_text(tr("Memory pressure is high — consider freeing memory"))
        else:
            status_label.set_text(tr("System health") + ": " + tr("available"))

        usage = shutil.disk_usage("/")
        disk_bar.set_fraction(usage.used / max(usage.total, 1))
        disk_bar.set_text(f"{usage.used / usage.total * 100:.0f}%")
        disk_detail.set_text(
            f"{usage.free / 1073741824:.1f} GiB " + tr("available") +
            f" / {usage.total / 1073741824:.1f} GiB")

    def free_memory(label: Gtk.Label) -> None:
        label.set_text(tr("Free memory") + "…")

        def work():
            try:
                rc = subprocess.run(
                    ["pkexec", "sh", "-c",
                     "sync && echo 3 > /proc/sys/vm/drop_caches"],
                    capture_output=True, text=True, timeout=60).returncode
            except (OSError, subprocess.SubprocessError):
                rc = 1
            GLib.idle_add(lambda: (
                label.set_text(tr("Free memory") + ": " +
                               (tr("available") if rc == 0 else tr("missing"))),
                refresh(), False)[2])

        import threading
        threading.Thread(target=work, daemon=True).start()

    def on_check(_b):
        if not mgr_cmd:
            return
        while True:
            row = upd_list.get_first_child()
            if row is None:
                break
            upd_list.remove(row)
        check_btn.set_sensitive(False)

        def work():
            try:
                proc = subprocess.run(mgr_cmd, capture_output=True,
                                      text=True, timeout=90)
                lines = [l for l in (proc.stdout + proc.stderr).splitlines()
                         if l.strip()][:12]
            except (OSError, subprocess.SubprocessError):
                lines = [tr("Check for updates") + ": " + tr("missing")]
            def fill():
                check_btn.set_sensitive(True)
                if not lines:
                    row = Gtk.ListBoxRow()
                    lab = Gtk.Label(label=tr("System health") + ": OK")
                    lab.set_margin_top(6); lab.set_margin_bottom(6)
                    row.set_child(lab)
                    upd_list.append(row)
                for text in lines:
                    row = Gtk.ListBoxRow()
                    lab = Gtk.Label(label=text, xalign=0)
                    lab.set_ellipsize(3)  # Pango.EllipsizeMode.END
                    lab.set_margin_top(4); lab.set_margin_bottom(4)
                    row.set_child(lab)
                    upd_list.append(row)
            GLib.idle_add(fill)

        import threading
        threading.Thread(target=work, daemon=True).start()

    check_btn.connect("clicked", on_check)
    refresh()
    GLib.timeout_add_seconds(10, lambda: (refresh(), True)[1])

    # CPU load and temperature come from the Blood metrics engine on a
    # worker thread, so the 150 ms sampling window never stalls the UI.
    def apply_vitals(cpu_pct, temp_x10) -> bool:
        parts = []
        if cpu_pct is not None:
            parts.append(f"CPU: {cpu_pct}%")
        if temp_x10 is not None:
            parts.append(f"{tr('Temperature')}: {temp_x10 / 10:.1f}°C")
        vitals_label.set_text("  ·  ".join(parts) if parts
                              else tr("Temperature") + ": —")
        return False

    def refresh_vitals() -> bool:
        def work():
            data = blood_metrics()
            if not data:
                GLib.idle_add(apply_vitals, None, None)
                return
            GLib.idle_add(apply_vitals, data.get("cpu_pct"),
                          data.get("temp_x10"))
        threading.Thread(target=work, daemon=True).start()
        return True

    refresh_vitals()
    GLib.timeout_add_seconds(15, refresh_vitals)
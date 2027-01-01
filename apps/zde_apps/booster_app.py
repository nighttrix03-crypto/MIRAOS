"""Mira Performance Booster — on-demand tuning for games and heavy apps.

The system deliberately runs no background tuning daemon (zero-freeze /
zero-idle-cost rule). This tool applies a profile only while the user asks:

* Game Mode: performance power profile, low swappiness, dropped page cache.
* Balanced: restores conservative defaults.
* Live RAM/swap and top-memory-process view.

Privileged operations go through pkexec with a visible authentication
dialog; everything else runs as the normal user.
"""

from __future__ import annotations

import subprocess
import threading

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import GLib, Gtk  # noqa: E402

from .common import get_i18n  # noqa: E402


def read_mem() -> tuple[int, int, int]:
    """Return (total_mb, available_mb, swap_total_mb)."""
    info: dict[str, int] = {}
    try:
        for line in open("/proc/meminfo", encoding="utf-8"):
            key, _, rest = line.partition(":")
            parts = rest.strip().split()
            if parts:
                info[key] = int(parts[0]) // 1024  # kB -> MB
    except OSError:
        pass
    return info.get("MemTotal", 0), info.get("MemAvailable", 0), info.get("SwapTotal", 0)


def top_processes(limit: int = 8) -> list[tuple[str, float]]:
    """Return (command, rss_mb) for the largest resident processes."""
    try:
        out = subprocess.run(
            ["ps", "-eo", "comm,rss", "--sort=-rss"],
            capture_output=True, text=True, timeout=5,
        ).stdout.splitlines()[1:]
    except (OSError, subprocess.SubprocessError):
        return []
    rows: list[tuple[str, float]] = []
    for line in out[:limit]:
        parts = line.split(None, 1)
        if len(parts) == 2:
            try:
                rows.append((parts[0], int(parts[1]) / 1024.0))
            except ValueError:
                continue
    return rows


def current_profile() -> str:
    try:
        p = subprocess.run(["powerprofilesctl", "get"], capture_output=True, text=True, timeout=4)
        return p.stdout.strip() or "unknown"
    except (OSError, subprocess.SubprocessError):
        return "unavailable"


def run_privileged(script: str, on_done) -> None:
    """Run a root shell script via pkexec on a worker thread."""
    def worker():
        try:
            proc = subprocess.run(
                ["pkexec", "bash", "-c", script],
                capture_output=True, text=True, timeout=300,
            )
            ok = proc.returncode == 0
            msg = (proc.stderr or proc.stdout or "").strip()[-300:]
        except (OSError, subprocess.SubprocessError) as exc:
            ok, msg = False, str(exc)
        GLib.idle_add(lambda: (on_done(ok, msg), False)[1])
    threading.Thread(target=worker, daemon=True).start()


def build_booster(win: Gtk.ApplicationWindow, _app) -> None:
    win.set_default_size(640, 620)
    root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
    root.set_margin_top(18); root.set_margin_bottom(18)
    root.set_margin_start(20); root.set_margin_end(20)
    win.set_child(root)

    title = Gtk.Label(label=get_i18n().tr("Mira Performance Booster"))
    title.add_css_class("h1"); title.set_xalign(0)
    root.append(title)
    sub = Gtk.Label(label=get_i18n().tr(
        "On-demand tuning — no background service is installed."))
    sub.add_css_class("muted"); sub.set_xalign(0)
    root.append(sub)

    # ---- Live stats card ------------------------------------------------- #
    stats_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
    stats_card.add_css_class("card")
    stats_card.set_margin_top(6)
    root.append(stats_card)

    mem_lbl = Gtk.Label(xalign=0)
    mem_lbl.set_markup("<b>Memory</b>")
    stats_card.append(mem_lbl)
    mem_value = Gtk.Label(xalign=0)
    stats_card.append(mem_value)
    swap_bar = Gtk.ProgressBar(); swap_bar.set_show_text(True)
    stats_card.append(swap_bar)
    profile_lbl = Gtk.Label(xalign=0)
    stats_card.append(profile_lbl)

    proc_lbl = Gtk.Label(xalign=0)
    proc_lbl.set_markup("<b>Top memory processes</b>")
    proc_lbl.set_margin_top(8)
    stats_card.append(proc_lbl)
    proc_list = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
    stats_card.append(proc_list)

    def refresh_stats() -> bool:
        total, avail, swap_total = read_mem()
        used = total - avail
        mem_value.set_text(f"{used} / {total} MB used · {avail} MB available")
        # Swap usage is read separately for the fraction.
        swap_used = 0
        try:
            for line in open("/proc/meminfo", encoding="utf-8"):
                if line.startswith("SwapTotal:"):
                    swap_total = int(line.split()[1]) // 1024
                if line.startswith("SwapFree:"):
                    swap_free = int(line.split()[1]) // 1024
                    swap_used = max(0, swap_total - swap_free)
        except OSError:
            pass
        frac = (swap_used / swap_total) if swap_total else 0.0
        swap_bar.set_fraction(min(1.0, frac))
        swap_bar.set_text(f"Swap {swap_used} / {swap_total} MB")
        profile_lbl.set_text(f"Power profile: {current_profile()}")

        child = proc_list.get_first_child()
        while child is not None:
            nxt = child.get_next_sibling()
            proc_list.remove(child)
            child = nxt
        for name, mb in top_processes():
            row = Gtk.Label(xalign=0)
            row.set_text(f"{name:24s} {mb:7.1f} MB")
            row.add_css_class("mono")
            proc_list.append(row)
        return True

    refresh_stats()
    GLib.timeout_add_seconds(3, refresh_stats)

    # ---- Actions -------------------------------------------------------- #
    actions = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
    actions.set_margin_top(8)
    root.append(actions)

    status = Gtk.Label(xalign=0); status.add_css_class("muted")
    root.append(status)

    def set_status(ok: bool, msg: str) -> None:
        status.set_text(("Done. " if ok else "Note: ") + (msg or ""))
        refresh_stats()

    def game_mode(_b):
        status.set_text("Applying Game Mode…")
        # User-level power profile first (no auth).
        try:
            subprocess.run(["powerprofilesctl", "set", "performance"], timeout=6)
        except (OSError, subprocess.SubprocessError):
            pass
        # Root-level memory tuning.
        run_privileged(
            "sysctl -w vm.swappiness=10; "
            "sh -c 'echo 3 > /proc/sys/vm/drop_caches'; "
            "echo game-mode-applied",
            set_status,
        )

    def balanced(_b):
        status.set_text("Restoring balanced profile…")
        try:
            subprocess.run(["powerprofilesctl", "set", "balanced"], timeout=6)
        except (OSError, subprocess.SubprocessError):
            pass
        run_privileged("sysctl -w vm.swappiness=60; echo balanced-restored", set_status)

    def launch(_b, cmd: str):
        subprocess.Popen(cmd, start_new_session=True,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    game_btn = Gtk.Button(label="Game Mode")
    game_btn.add_css_class("primary")
    game_btn.connect("clicked", game_mode)
    actions.append(game_btn)

    bal_btn = Gtk.Button(label="Balanced")
    bal_btn.add_css_class("ghost")
    bal_btn.connect("clicked", balanced)
    actions.append(bal_btn)

    steam_btn = Gtk.Button(label="Open Steam")
    steam_btn.add_css_class("ghost")
    steam_btn.connect("clicked", lambda b: launch(b, ["steam"]))
    actions.append(steam_btn)

    lutris_btn = Gtk.Button(label="Open Lutris")
    lutris_btn.add_css_class("ghost")
    lutris_btn.connect("clicked", lambda b: launch(b, ["lutris"]))
    actions.append(lutris_btn)

    tip = Gtk.Label(xalign=0)
    tip.add_css_class("muted")
    tip.set_wrap(True)
    tip.set_text(
        "Game Mode lowers swap tendency and frees cached memory, then switches "
        "the power profile to performance. Re-run Balanced afterwards. "
        "ZDE itself already renders on demand and keeps the dock lightweight."
    )
    root.append(tip)

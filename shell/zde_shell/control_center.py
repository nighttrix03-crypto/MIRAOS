"""Unified Control Center in the style of GNOME Quick Settings / Material 3.

A single status capsule in the bar opens a modern control card:
Wi-Fi, Bluetooth, Power profile, Keyboard layout, Notifications/DND,
Volume, Network status, Clock/Date, and the Settings button.

All operations go through system tools (wpctl/nmcli/bluetoothctl/powerprofilesctl/localectl)
or via IPC to the compositor (XKB layout switching). There are no background
services; a single lightweight refresh timer runs only while the panel is alive.
"""

from __future__ import annotations

import json
import os
import subprocess
from datetime import datetime

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import GLib, Gtk  # noqa: E402

from . import preferences  # noqa: E402
from .icons import resolve as _resolve  # noqa: E402

COMMON_LAYOUTS = ["us", "ara", "fr", "de", "es", "it", "ru", "tr", "gb"]


def _run(argv: list[str], timeout: float = 2.0) -> str:
    try:
        p = subprocess.run(argv, capture_output=True, text=True, timeout=timeout)
        return p.stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        return ""


def _have(cmd: str) -> bool:
    return bool(_run(["sh", "-c", f"command -v {cmd}"]))


def build_control_center(panel) -> Gtk.MenuButton:
    app = panel.get_application()
    prefs = preferences.load()

    btn = Gtk.MenuButton()
    btn.add_css_class("zde-cc-capsule")
    btn.set_tooltip_text("Control Center")

    cap = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=7)
    icons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=5)
    # Professional Papirus artwork first; the hand-made marks stay only as
    # last-resort fallbacks on systems without the theme.
    net_ic = Gtk.Image.new_from_icon_name(_resolve(
        ["network-wireless", "zde-ic-wifi"], "zde-ic-wifi"))
    vol_ic = Gtk.Image.new_from_icon_name(_resolve(
        ["audio-volume-high", "audio-volume-high-symbolic"],
        "audio-volume-high-symbolic"))
    power_ic = Gtk.Image.new_from_icon_name(_resolve(
        ["battery", "zde-ic-power"], "zde-ic-power"))
    kb_lbl = Gtk.Label(label=str(prefs.get("keyboard_layout", "us")).upper())
    kb_lbl.add_css_class("zde-cc-kb")
    clock = Gtk.Label(label=datetime.now().strftime("%H:%M"))
    clock.add_css_class("zde-clock")
    for w in (net_ic, vol_ic, power_ic, kb_lbl, clock):
        icons.append(w)
    cap.append(icons)
    btn.set_child(cap)

    pop = Gtk.Popover()
    pop.add_css_class("zde-popover")
    # Dark glass backdrop for the quick-settings card (white tile text).
    pop.add_css_class("zde-cc-pop")
    card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
    card.set_size_request(340, -1)
    pop.set_child(card)
    btn.set_popover(pop)

    # ---- Clock and date ----
    big_clock = Gtk.Label(label=datetime.now().strftime("%H:%M"))
    big_clock.add_css_class("zde-cc-bigclock")
    date_lbl = Gtk.Label(label=datetime.now().strftime("%A, %d %B"))
    date_lbl.add_css_class("muted")
    head = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
    head.append(big_clock); head.append(date_lbl)
    card.append(head)

    # ---- Quick toggles (capsules) ----
    tiles = Gtk.FlowBox()
    tiles.set_selection_mode(Gtk.SelectionMode.NONE)
    tiles.set_max_children_per_line(3)
    tiles.set_min_children_per_line(3)
    tiles.set_column_spacing(8); tiles.set_row_spacing(8)
    card.append(tiles)

    def tile(icon_name: str, label: str, active: bool, on_click) -> Gtk.Button:
        b = Gtk.Button()
        b.add_css_class("zde-cc-tile")
        if active:
            b.add_css_class("zde-cc-tile-on")
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        ic = Gtk.Image.new_from_icon_name(icon_name); ic.set_pixel_size(20)
        lb = Gtk.Label(label=label); lb.add_css_class("zde-cc-tile-label")
        box.append(ic); box.append(lb)
        b.set_child(box)
        b.connect("clicked", lambda _b: on_click(b))
        tiles.insert(b, -1)
        return b

    def refresh_tile_style(b: Gtk.Button, on: bool):
        if on:
            b.add_css_class("zde-cc-tile-on")
        else:
            b.remove_css_class("zde-cc-tile-on")

    wifi_on = {"v": _run(["nmcli", "radio", "wifi"]) == "enabled"}
    bt_on = {"v": _run(["bluetoothctl", "show"]).find("Powered: yes") != -1}
    dnd = {"v": bool(prefs.get("dnd", False))}

    def toggle_wifi(b):
        wifi_on["v"] = not wifi_on["v"]
        _run(["nmcli", "radio", "wifi", "on" if wifi_on["v"] else "off"])
        refresh_tile_style(b, wifi_on["v"]); refresh()

    def toggle_bt(b):
        bt_on["v"] = not bt_on["v"]
        _run(["bluetoothctl", "power", "on" if bt_on["v"] else "off"])
        refresh_tile_style(b, bt_on["v"])

    def toggle_dnd(b):
        dnd["v"] = not dnd["v"]
        preferences.save({"dnd": dnd["v"]})
        refresh_tile_style(b, dnd["v"])

    wifi_t = tile(_resolve(["network-wireless", "zde-ic-wifi"], "zde-ic-wifi"),
                  "Wi-Fi", wifi_on["v"], toggle_wifi)
    bt_t = tile(_resolve(["bluetooth", "zde-ic-bluetooth"], "zde-ic-bluetooth"),
                "Bluetooth", bt_on["v"], toggle_bt)
    dnd_t = tile(_resolve(["notifications-disabled", "zde-ic-dnd"], "zde-ic-dnd"),
                 "Silent", dnd["v"], toggle_dnd)

    # ---- Audio ----
    vol_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
    vol_ic2 = Gtk.Image.new_from_icon_name(_resolve(
        ["audio-volume-high", "audio-volume-high-symbolic"],
        "audio-volume-high-symbolic"))
    vol = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0, 100, 1)
    vol.set_hexpand(True); vol.set_draw_value(False)
    mute_b = Gtk.Button()
    mute_b.set_icon_name(_resolve(
        ["audio-volume-muted", "audio-volume-muted-symbolic"],
        "audio-volume-muted-symbolic"))
    mute_b.add_css_class("zde-icon-btn")
    vol_row.append(vol_ic2); vol_row.append(vol); vol_row.append(mute_b)
    card.append(vol_row)

    def audio_state() -> tuple[bool, int]:
        out = _run(["wpctl", "get-volume", "@DEFAULT_AUDIO_SINK@"])
        import re
        m = re.search(r"([0-9.]+)", out)
        v = int(round(float(m.group(1)) * 100)) if m else 0
        return ("MUTED" in out.upper(), max(0, min(100, v)))

    syncing = {"v": False}

    def sync_audio():
        muted, v = audio_state()
        syncing["v"] = True
        vol.set_value(v)
        syncing["v"] = False
        # Colored Papirus volume marks with symbolic fallbacks.
        if muted or v == 0:
            vol_ic2.set_from_icon_name(_resolve(
                ["audio-volume-muted", "audio-volume-muted-symbolic"],
                "audio-volume-muted-symbolic"))
        elif v < 35:
            vol_ic2.set_from_icon_name(_resolve(
                ["audio-volume-low", "audio-volume-low-symbolic"],
                "audio-volume-low-symbolic"))
        elif v < 70:
            vol_ic2.set_from_icon_name(_resolve(
                ["audio-volume-medium", "audio-volume-medium-symbolic"],
                "audio-volume-medium-symbolic"))
        else:
            vol_ic2.set_from_icon_name(_resolve(
                ["audio-volume-high", "audio-volume-high-symbolic"],
                "audio-volume-high-symbolic"))
        mute_b.set_icon_name(_resolve(
            ["audio-volume-high", "audio-volume-high-symbolic"],
            "audio-volume-high-symbolic") if muted else _resolve(
            ["audio-volume-muted", "audio-volume-muted-symbolic"],
            "audio-volume-muted-symbolic"))

    def on_vol(_s):
        if syncing["v"]:
            return
        _run(["wpctl", "set-volume", "@DEFAULT_AUDIO_SINK@", f"{int(vol.get_value())/100:.2f}"])

    def on_mute():
        _run(["wpctl", "set-mute", "@DEFAULT_AUDIO_SINK@", "toggle"])
        GLib.timeout_add(120, sync_audio)

    vol.connect("value-changed", on_vol)
    mute_b.connect("clicked", lambda _b: on_mute())

    # ---- Current network ----
    net_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
    net_lbl = Gtk.Label(xalign=0.0); net_lbl.set_hexpand(True)
    net_lbl.add_css_class("zde-cc-net")
    net_set = Gtk.Button(label="Network Settings")
    net_set.add_css_class("zde-cc-link")
    net_row.append(net_lbl); net_row.append(net_set)
    card.append(net_row)

    def open_settings(page: str = "network"):
        opener = getattr(panel, "_open_settings_page", None)
        if callable(opener):
            opener(page)
        else:
            a = panel.get_application()
            if hasattr(a, "open_settings"):
                a.open_settings()

    net_set.connect("clicked", lambda _b: open_settings("network"))

    def network_text() -> str:
        out = _run(["nmcli", "-t", "-o", "TYPE,NAME"])
        for line in out.splitlines():
            low = line.lower()
            if "wifi" in low or "wireless" in low:
                return "Wi-Fi · " + line.split(":")[-1]
            if "ether" in low:
                return "Ethernet · " + line.split(":")[-1]
        return "Offline"

    # ---- Power profiles ----
    # The row is hidden entirely when power-profiles-daemon is not
    # installed, so the UI never shows a "missing" placeholder.
    if _have("powerprofilesctl"):
        power_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        power_lbl = Gtk.Label(label="Power"); power_lbl.add_css_class("muted")
        power_row.append(power_lbl)
        profiles = [("power-saver", "Saver"), ("balanced", "Balanced"),
                    ("performance", "Perf")]
        profile_btns: dict[str, Gtk.Button] = {}
        current_profile = {"v": _run(["powerprofilesctl", "get"]) or "balanced"}
        for pid, label in profiles:
            b = Gtk.Button(label=label)
            b.add_css_class("zde-cc-seg")
            if pid == current_profile["v"]:
                b.add_css_class("zde-cc-seg-on")
            def set_profile(_b, p=pid):
                _run(["powerprofilesctl", "set", p])
                current_profile["v"] = p
                for k, bb in profile_btns.items():
                    bb.remove_css_class("zde-cc-seg-on")
                profile_btns[p].add_css_class("zde-cc-seg-on")
            b.connect("clicked", set_profile)
            profile_btns[pid] = b
            power_row.append(b)
        card.append(power_row)

    # ---- Keyboard layout ----
    kb_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
    kb_lbl2 = Gtk.Label(label="Keyboard"); kb_lbl2.add_css_class("muted")
    kb_value = Gtk.Label(label=str(prefs.get("keyboard_layout", "us")).upper())
    kb_value.set_hexpand(True); kb_value.set_xalign(1.0)
    kb_cycle = Gtk.Button(label="Cycle Layout")
    kb_cycle.add_css_class("zde-cc-link")
    kb_row.append(kb_lbl2); kb_row.append(kb_value); kb_row.append(kb_cycle)
    card.append(kb_row)

    layouts = list(dict.fromkeys(
        [x for x in (_run(["localectl", "list-x11-keymap-layouts"]).split()) if len(x) <= 4]
    )) or COMMON_LAYOUTS
    # Ensure common layouts come first
    ordered = [x for x in COMMON_LAYOUTS if x in layouts] + [x for x in layouts if x not in COMMON_LAYOUTS]
    state = {"layout": str(prefs.get("keyboard_layout", "us"))}

    def apply_layout(layout: str):
        state["layout"] = layout
        kb_value.set_label(layout.upper())
        kb_lbl.set_label(layout.upper())
        preferences.save({"keyboard_layout": layout})
        ipc = getattr(app, "ipc", None)
        if ipc is not None:
            ipc.send_command("set_keyboard_layout", layout)

    def cycle_layout(_b):
        try:
            idx = ordered.index(state["layout"])
        except ValueError:
            idx = -1
        apply_layout(ordered[(idx + 1) % len(ordered)])

    kb_cycle.connect("clicked", cycle_layout)

    # ---- Bottom button row: settings + lock + power ----
    bottom = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
    settings_b = Gtk.Button(label="All Settings")
    settings_b.add_css_class("primary"); settings_b.set_hexpand(True)
    settings_b.connect("clicked", lambda _b: open_settings("appearance"))
    lock_b = Gtk.Button(); lock_b.set_icon_name("zde-ic-lock")
    lock_b.add_css_class("zde-icon-btn")
    def launch_lock(_b):
        lock_bin = os.path.expanduser("~/.local/bin/zde-lock")
        try:
            subprocess.Popen([lock_bin], start_new_session=True,
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL)
        except OSError:
            pass
    lock_b.connect("clicked", launch_lock)
    off_b = Gtk.Button(); off_b.set_icon_name("zde-ic-shutdown")
    off_b.add_css_class("zde-icon-btn")
    off_b.connect("clicked", lambda _b: _run(["systemctl", "poweroff"]))
    restart_b = Gtk.Button(); restart_b.set_icon_name("zde-ic-restart")
    restart_b.add_css_class("zde-icon-btn")
    restart_b.connect("clicked", lambda _b: _run(["systemctl", "reboot"]))
    bottom.append(settings_b); bottom.append(lock_b); bottom.append(restart_b); bottom.append(off_b)
    card.append(bottom)

    def refresh():
        now = datetime.now()
        clock.set_label(now.strftime("%H:%M"))
        big_clock.set_label(now.strftime("%H:%M"))
        date_lbl.set_label(now.strftime("%A, %d %B"))
        net_lbl.set_label(network_text())
        sync_audio()
        return True

    refresh()
    GLib.timeout_add_seconds(2, refresh)
    return btn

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
gi.require_version("Gdk", "4.0")
from gi.repository import GLib, Gdk, Gtk  # noqa: E402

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


def _icon_available(name: str) -> bool:
    """True when the live icon theme ships the requested icon."""
    if not name:
        return False
    try:
        display = Gdk.Display.get_default()
        theme = Gtk.IconTheme.get_for_display(display) if display else None
        return bool(theme is not None and theme.has_icon(name))
    except Exception:
        return False


def build_control_center(panel) -> Gtk.Widget:
    app = panel.get_application()
    prefs = preferences.load()

    pop = Gtk.Popover()
    pop.add_css_class("zde-popover")
    # Dark glass backdrop for the quick-settings card (white tile text).
    pop.add_css_class("zde-cc-pop")
    card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
    card.set_size_request(340, -1)
    pop.set_child(card)

    # ---- Clean monochrome system tray (KDE / Windows 11 style) -------------
    # 16px white symbolic icons, no coloured boxes: volume, night light,
    # input-language indicator, Wi-Fi, the Control Center arrow and a
    # two-line clock/date block at the far right.
    tray = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=2)
    tray.add_css_class("zde-tray")

    def tray_icon_button(icon_name: str, tooltip: str):
        b = Gtk.Button()
        b.add_css_class("zde-tray-btn")
        img = Gtk.Image.new_from_icon_name(icon_name)
        img.set_pixel_size(16)
        b.set_child(img)
        b.set_tooltip_text(tooltip)
        tray.append(b)
        return b, img

    vol_btn, vol_tray_ic = tray_icon_button(
        "audio-volume-high-symbolic", "Sound — click to mute or unmute")
    vol_btn.connect("clicked", lambda _b: _run(
        ["wpctl", "set-mute", "@DEFAULT_AUDIO_SINK@", "toggle"]))

    nl_btn, _nl_ic = tray_icon_button(
        "weather-clear-night-symbolic", "Night Light & display settings")
    nl_btn.connect("clicked", lambda _b: open_settings("display"))

    lang_btn = Gtk.Button()
    lang_btn.add_css_class("zde-tray-btn")
    lang_btn.add_css_class("zde-lang-btn")
    lang_value = Gtk.Label(label=str(prefs.get("keyboard_layout", "us")).upper())
    lang_btn.set_child(lang_value)
    lang_btn.set_tooltip_text("Input language — click to switch")
    lang_btn.connect("clicked", lambda _b: cycle_layout(_b))
    tray.append(lang_btn)

    wifi_btn, wifi_tray_ic = tray_icon_button(
        "network-wireless-signal-excellent-symbolic", "Network settings")
    wifi_btn.connect("clicked", lambda _b: open_settings("network"))

    cc_btn = Gtk.MenuButton()
    cc_btn.add_css_class("zde-tray-btn")
    cc_btn.set_tooltip_text("Control Center")
    cc_arrow = Gtk.Image.new_from_icon_name(
        "pan-up-symbolic" if _icon_available("pan-up-symbolic")
        else "go-up-symbolic")
    cc_arrow.set_pixel_size(16)
    cc_btn.set_child(cc_arrow)
    cc_btn.set_popover(pop)
    tray.append(cc_btn)

    clock_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
    clock_box.add_css_class("zde-tray-clock")
    tray_time = Gtk.Label(label="--:--")
    tray_time.add_css_class("zde-clock-time")
    tray_time.set_xalign(1.0)
    tray_date = Gtk.Label(label="")
    tray_date.add_css_class("zde-clock-date")
    tray_date.set_xalign(1.0)
    clock_box.append(tray_time)
    clock_box.append(tray_date)
    tray.append(clock_box)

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
        # Tray volume mark stays monochrome symbolic (white via CSS).
        tray_vol = ("audio-volume-muted-symbolic" if muted or v == 0
                    else "audio-volume-low-symbolic" if v < 35
                    else "audio-volume-medium-symbolic" if v < 70
                    else "audio-volume-high-symbolic")
        vol_tray_ic.set_from_icon_name(tray_vol)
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
        lang_value.set_label(layout.upper())
        preferences.save({"keyboard_layout": layout})
        ipc = getattr(app, "ipc", None)
        if ipc is not None:
            ipc.send_command("set_keyboard_layout", layout)

    def cycle_layout(_b):
        # Prefer the configured input sources (Settings > Keyboard, Mouse &
        # Input); fall back to every known layout when none are configured.
        try:
            sources = [str(x) for x in
                       preferences.load().get("keyboard_layouts", [])]
        except Exception:
            sources = []
        if not sources:
            sources = ordered
        cur = str(preferences.load().get("keyboard_layout", state["layout"]))
        try:
            idx = sources.index(cur)
        except ValueError:
            idx = -1
        apply_layout(sources[(idx + 1) % len(sources)])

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
        big_clock.set_label(now.strftime("%H:%M"))
        date_lbl.set_label(now.strftime("%A, %d %B"))
        # Two-line tray clock: 12-hour time over a compact date.
        tray_time.set_label(now.strftime("%I:%M %p").lstrip("0"))
        tray_date.set_label(f"{now.month}/{now.day}/{now.year % 100:02d}")
        net_txt = network_text()
        net_lbl.set_label(net_txt)
        # Wi-Fi tray mark follows the connection state.
        if net_txt.startswith("Offline"):
            wifi_tray_ic.set_from_icon_name("network-offline-symbolic")
        elif net_txt.startswith("Wi-Fi"):
            wifi_tray_ic.set_from_icon_name(
                "network-wireless-signal-excellent-symbolic"
                if _icon_available("network-wireless-signal-excellent-symbolic")
                else "network-wireless-symbolic")
        else:
            wifi_tray_ic.set_from_icon_name(
                "network-wired-symbolic"
                if _icon_available("network-wired-symbolic")
                else "network-wireless-symbolic")
        sync_audio()
        return True

    refresh()
    GLib.timeout_add_seconds(2, refresh)
    return tray

"""Top bar — native layer-shell, or standalone fallback via the zde-panel title.

All system operations (wpctl/nmcli) are either fast and timeout-bounded, or run
in a short worker thread with UI updates through GLib.idle_add, so the GTK
interface never freezes.
"""

from __future__ import annotations

import os
import re
import subprocess
import threading
import time

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("GLib", "2.0")
gi.require_version("Pango", "1.0")
from gi.repository import Gdk, GLib, Gtk, Pango  # noqa: E402

from ..control_center import build_control_center  # noqa: E402
from ..icons import resolve as _resolve  # noqa: E402

PANEL_HEIGHT = 46
MAX_WORKSPACES = 5

HAS_LAYER_SHELL = False
# This variable is set by the entry point when the gtk4-layer-shell LD_PRELOAD is unavailable.
if os.environ.get("ZDE_NO_LAYER_SHELL") != "1":
    try:
        gi.require_version("Gtk4LayerShell", "1.0")
        from gi.repository import Gtk4LayerShell  # noqa: E402

        HAS_LAYER_SHELL = True
    except (ValueError, ImportError):
        HAS_LAYER_SHELL = False


# --------------------------------------------------------------------------- #
# System queries (as pure as possible)
# --------------------------------------------------------------------------- #
def _run(argv: list[str], timeout: float = 2.0) -> tuple[int, str, str]:
    try:
        p = subprocess.run(argv, capture_output=True, text=True, timeout=timeout)
        return p.returncode, p.stdout.strip(), p.stderr.strip()
    except (OSError, subprocess.TimeoutExpired) as exc:
        return 127, "", str(exc)


def query_audio() -> tuple[bool, int, str]:
    """Return (muted, volume_percent, detail). A lightweight command suitable for periodic polling."""
    rc, out, err = _run(["wpctl", "get-volume", "@DEFAULT_AUDIO_SINK@"], timeout=1.0)
    if rc != 0:
        # Fall back to amixer if wpctl is missing.
        rc2, out2, _ = _run(["amixer", "sget", "Master"], timeout=1.0)
        if rc2 == 0:
            m = re.search(r"\[(\d+)%\]", out2)
            vol = int(m.group(1)) if m else 0
            muted = "[off]" in out2
            return muted, vol, out2.splitlines()[0] if out2 else ""
        return False, 0, err or "audio unavailable"
    m = re.search(r"Volume:\s*([0-9.]+)", out)
    vol = int(round(float(m.group(1)) * 100)) if m else 0
    muted = "MUTED" in out.upper()
    return muted, max(0, min(100, vol)), out


def set_audio_volume(fraction: float) -> None:
    fraction = max(0.0, min(1.0, fraction))
    _run(["wpctl", "set-volume", "@DEFAULT_AUDIO_SINK@", f"{fraction:.2f}"], timeout=1.0)


def change_audio_volume(delta: float) -> None:
    sign = "+" if delta >= 0 else "-"
    _run(
        ["wpctl", "set-volume", "@DEFAULT_AUDIO_SINK@", f"{abs(delta):.2f}{sign}"],
        timeout=1.0,
    )


def toggle_audio_mute() -> None:
    _run(["wpctl", "set-mute", "@DEFAULT_AUDIO_SINK@", "toggle"], timeout=1.0)


def query_network() -> tuple[str, str]:
    """Return (kind, label) where kind is one of wifi/ethernet/none/unknown."""
    rc, out, _ = _run(["nmcli", "-t", "-o", "TYPE,NAME"], timeout=1.2)
    if rc == 0 and out:
        for line in out.splitlines():
            low = line.lower()
            if "wifi" in low or "wireless" in low:
                return "wifi", "Wi-Fi"
            if "ethernet" in low or "ether" in low:
                return "ethernet", "Ethernet"
    # Compact radio/connection status
    rc2, out2, _ = _run(["nmcli", "-t", "-f", "DEVICE,TYPE,STATE", "device"], timeout=1.2)
    if rc2 == 0:
        for line in out2.splitlines():
            parts = line.split(":")
            if len(parts) >= 3 and parts[2] == "connected":
                kind = "wifi" if parts[1] == "wifi" else "ethernet"
                return kind, ("Wi-Fi" if kind == "wifi" else "Ethernet")
    return "none", "—"


def query_wifi_networks() -> list[tuple[str, int, bool]]:
    """List of (SSID, signal, secured). Only call from a worker thread."""
    rc, out, _ = _run(
        ["nmcli", "-t", "-f", "SSID,SIGNAL,SECURITY", "device", "wifi", "list"],
        timeout=4.0,
    )
    nets: list[tuple[str, int, bool]] = []
    if rc != 0:
        return nets
    for line in out.splitlines():
        # nmcli -t escapes literal colons with '\'
        parts = line.split(":")
        if len(parts) < 3:
            continue
        ssid = parts[0].replace("\\:", ":").strip()
        if not ssid:
            continue
        try:
            signal = int(parts[1])
        except ValueError:
            signal = 0
        secured = bool(parts[2].strip())
        if not any(n[0] == ssid for n in nets):
            nets.append((ssid, signal, secured))
    nets.sort(key=lambda n: n[1], reverse=True)
    return nets


def wifi_radio(enable: bool) -> None:
    _run(["nmcli", "radio", "wifi", "on" if enable else "off"], timeout=2.0)


def connect_wifi(ssid: str, password: str | None) -> tuple[bool, str]:
    argv = ["nmcli", "device", "wifi", "connect", ssid]
    if password:
        argv += ["password", password]
    rc, out, err = _run(argv, timeout=12.0)
    return rc == 0, (out or err)


# --------------------------------------------------------------------------- #
# Panel
# --------------------------------------------------------------------------- #
class Panel(Gtk.ApplicationWindow):
    def __init__(
        self,
        app: Gtk.Application,
        on_open_launcher,
        on_close_window,
        on_workspace,
        on_toggle_layout=None,
        on_screenshot=None,
        on_open_ai=None,
        max_workspaces: int = MAX_WORKSPACES,
    ):
        super().__init__(application=app)
        self.on_open_launcher = on_open_launcher
        self.on_close_window = on_close_window
        self.on_workspace = on_workspace
        self.on_toggle_layout = on_toggle_layout
        self.on_screenshot = on_screenshot
        self.on_open_ai = on_open_ai
        self.max_workspaces = max_workspaces
        self._dock_height = PANEL_HEIGHT
        self._dock_opacity = 1.0
        self._panel_position = "bottom"

        self._muted = False
        self._volume = 0
        self._layout_mode = "tiling"
        self._syncing_scale = False
        self._volume_source = 0
        self._pending_volume = 0.0
        self._selected_ssid: str | None = None

        self.set_decorated(False)
        self.set_resizable(False)
        # The window is transparent; the inner capsule carries the glass background.
        self.add_css_class("zde-panel-window")
        self.add_css_class("zde-panel")

        root = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        root.add_css_class("zde-pill")
        self.set_child(root)

        # Start button: official MiraOS logo mark (large and commanding).
        menu_btn = Gtk.Button()
        menu_btn.add_css_class("zde-start")
        start_logo = Gtk.Image.new_from_icon_name("miraos-logo")
        start_logo.set_pixel_size(32)
        menu_btn.set_child(start_logo)
        menu_btn.set_tooltip_text("Start Menu / App Launcher (Mod+D)")
        menu_btn.connect("clicked", lambda _b: self.on_open_launcher())
        root.append(menu_btn)

        # Workspace pill
        self.ws_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=2)
        self.ws_box.add_css_class("zde-ws-pill")
        root.append(self.ws_box)
        self.ws_buttons: list[Gtk.Button] = []
        for i in range(max_workspaces):
            btn = Gtk.Button(label=str(i + 1))
            btn.add_css_class("zde-ws")
            btn.set_tooltip_text(f"Workspace {i + 1} (Mod+{i + 1})")
            btn.connect("clicked", lambda _b, idx=i: self.on_workspace(idx))
            self.ws_buttons.append(btn)
            self.ws_box.append(btn)
        self._set_active_ws(0)

        # Layout toggle button
        self.layout_btn = Gtk.Button()
        self.layout_btn.add_css_class("zde-icon-btn")
        self.layout_btn.set_icon_name("zde-layout-master")
        self.layout_btn.set_tooltip_text("Cycle window layout (Mod+Space)")
        if self.on_toggle_layout is not None:
            self.layout_btn.connect("clicked", lambda _b: self.on_toggle_layout())
        root.append(self.layout_btn)

        # Compatibility title (updated by events) but not displayed; the taskbar replaces it.
        self.title_label = Gtk.Label(label="zde")
        self.title_label.add_css_class("zde-title")

        # Interactive taskbar: buttons for open windows (M3 active-pill).
        task_scroll = Gtk.ScrolledWindow()
        task_scroll.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.NEVER)
        task_scroll.set_hexpand(True)
        task_scroll.set_min_content_height(34)
        self.taskbar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        self.taskbar.add_css_class("zde-taskbar")
        self.taskbar.set_halign(Gtk.Align.CENTER)
        task_scroll.set_child(self.taskbar)
        root.append(task_scroll)

        # Compatibility clock updated by the timer (not shown; the Control Center displays the clock).
        self.clock_label = Gtk.Label(label="")
        self.clock_label.add_css_class("zde-clock")

        # The legacy audio/network widgets are created only to keep the timers
        # working, without showing their buttons; the unified Control Center replaces them.
        self.audio_btn = Gtk.MenuButton()
        self.audio_btn.add_css_class("zde-icon-btn")
        self.audio_popover = self._build_audio_popover()
        self.audio_btn.set_popover(self.audio_popover)

        self.net_btn = Gtk.MenuButton()
        self.net_btn.add_css_class("zde-icon-btn")
        self.net_btn.set_icon_name(_resolve(
            ["network-wireless", "network-offline-symbolic",
             "network-offline"], "network-offline-symbolic"))
        self.net_popover = self._build_network_popover()
        self.net_btn.set_popover(self.net_popover)

        # Unified Control Center capsule (network/audio/power/language/notifications/clock).
        self.control_center = build_control_center(self)
        root.append(self.control_center)

        # Quick settings button
        settings_btn = Gtk.Button()
        settings_btn.set_icon_name(_resolve(
            ["preferences-system", "preferences-system-symbolic",
             "emblem-system"], "preferences-system-symbolic"))
        settings_btn.add_css_class("zde-icon-btn")
        settings_btn.set_tooltip_text("Settings")
        settings_btn.connect("clicked", self._open_settings)
        root.append(settings_btn)

        # Close the active window
        close_btn = Gtk.Button()
        close_btn.set_icon_name(_resolve(
            ["window-close", "window-close-symbolic"],
            "window-close-symbolic"))
        close_btn.add_css_class("zde-icon-btn")
        close_btn.set_tooltip_text("Close active window (Mod+Q)")
        close_btn.connect("clicked", lambda _b: self.on_close_window())
        root.append(close_btn)

        # ---- Mira AI button (opens the AI assistant; Mod+A) ----
        ai_btn = Gtk.Button()
        ai_btn.add_css_class("zde-icon-btn")
        ai_icon = Gtk.Image.new_from_icon_name(
            _resolve(["mira-ai", "applications-science"], "mira-ai"))
        ai_icon.set_pixel_size(24)
        ai_btn.set_child(ai_icon)
        ai_btn.set_tooltip_text("Mira AI — smart assistant (Mod+A)")
        ai_btn.connect("clicked", lambda _b: (
            self.on_open_ai() if self.on_open_ai else None
        ))

        # ---- Reorganize the bar: left (Start) | center (workspaces+layout+tasks) | right (status) ----
        left_cluster = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        center_cluster = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        right_cluster = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)

        # Pinned apps: right-click any app in the launcher or taskbar to pin it.
        self.pins_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        self.pins_box.add_css_class("zde-pins")
        self.refresh_pins()

        for w in (menu_btn, self.pins_box, ai_btn):
            root.remove(w); left_cluster.append(w)
        for w in (self.ws_box, self.layout_btn, task_scroll):
            root.remove(w); center_cluster.append(w)
        for w in (self.control_center, settings_btn, close_btn):
            root.remove(w); right_cluster.append(w)

        # Workspaces and the layout button are optional ("Show Workspaces on Panel" key);
        # by default they are hidden so the center of the bar stays icons-only.
        try:
            from .. import preferences
            _show_ws = bool(preferences.load().get("show_workspaces", False))
        except Exception:
            _show_ws = False
        self.set_show_workspaces(_show_ws)

        # Cap the task area width so it does not crowd the two end clusters; horizontal scrolling when needed.
        task_scroll.set_hexpand(True)
        task_scroll.set_size_request(380, 34)
        center_cluster.set_hexpand(True)

        dock = Gtk.CenterBox()
        dock.add_css_class("zde-pill")
        dock.set_hexpand(True)
        dock.set_start_widget(left_cluster)
        dock.set_center_widget(center_cluster)
        dock.set_end_widget(right_cluster)
        self.set_child(dock)
        self._dock = dock

        # Force the bar surface width to the full screen width (inner margins are 12px).
        mon_w = 1280
        try:
            display = Gdk.Display.get_default()
            if display is not None:
                monitors = display.get_monitors()
                mon = monitors.get_item(0)
                if mon is not None:
                    mon_w = max(mon_w, int(mon.get_geometry().width))
        except Exception:
            pass
        self.set_default_size(mon_w, PANEL_HEIGHT)
        self.set_size_request(mon_w, -1)
        self._mon_w = mon_w

        # Restore saved dock density/appearance after the surface is sized.
        try:
            _prefs = preferences.load()
            self.apply_dock_height(int(_prefs.get("dock_height", PANEL_HEIGHT)))
            self.apply_dock_opacity(int(_prefs.get("dock_opacity", 100)) / 100.0)
        except Exception:
            pass

        if HAS_LAYER_SHELL:
            Gtk4LayerShell.init_for_window(self)
            Gtk4LayerShell.set_layer(self, Gtk4LayerShell.Layer.TOP)
            # Floating bottom bar (Material 3 Floating Dock): anchor bottom/right/left.
            for edge in (
                Gtk4LayerShell.Edge.BOTTOM,
                Gtk4LayerShell.Edge.LEFT,
                Gtk4LayerShell.Edge.RIGHT,
            ):
                Gtk4LayerShell.set_anchor(self, edge, True)
            Gtk4LayerShell.set_exclusive_zone(self, PANEL_HEIGHT)
            Gtk4LayerShell.set_namespace(self, "zde-panel")
            # Do not take focus away from regular windows.
            try:
                Gtk4LayerShell.set_keyboard_mode(
                    self, Gtk4LayerShell.KeyboardMode.NONE
                )
            except (AttributeError, TypeError):
                pass
        else:
            self.set_title("zde-panel")
            self.set_default_size(-1, PANEL_HEIGHT)

        # Apply the saved bar position (top bar or bottom dock) after the
        # layer surface is initialized.
        try:
            from .. import preferences as _prefs_mod
            _pos = _prefs_mod.load().get("panel_position", "bottom")
        except Exception:
            _pos = "bottom"
        self.apply_position(str(_pos))

        # Lightweight timers: clock every second, audio every 2 seconds, network every 5 seconds.
        self._tick_clock()
        GLib.timeout_add_seconds(1, self._tick_clock)
        self._refresh_audio()
        GLib.timeout_add_seconds(2, self._refresh_audio)
        self._refresh_network()
        GLib.timeout_add_seconds(5, self._refresh_network)

    # ------------------------- Workspaces -------------------------------- #
    def _set_active_ws(self, active: int) -> None:
        for i, btn in enumerate(self.ws_buttons):
            if i == active:
                btn.add_css_class("zde-ws-active")
            else:
                btn.remove_css_class("zde-ws-active")

    def _open_settings(self, _btn=None) -> None:
        self._open_settings_page("appearance")

    def _open_settings_page(self, page: str = "appearance") -> None:
        app = self.get_application()
        opener = getattr(app, "open_settings", None)
        if callable(opener):
            opener(page)

    def set_workspaces(self, n: int) -> None:
        """Rebuild the workspace buttons if the count changes (rare)."""
        n = max(1, min(n, MAX_WORKSPACES))
        while len(self.ws_buttons) < n:
            i = len(self.ws_buttons)
            btn = Gtk.Button(label=str(i + 1))
            btn.add_css_class("zde-ws")
            btn.connect("clicked", lambda _b, idx=i: self.on_workspace(idx))
            self.ws_buttons.append(btn)
            self.ws_box.append(btn)
        while len(self.ws_buttons) > n:
            btn = self.ws_buttons.pop()
            self.ws_box.remove(btn)

    def set_show_workspaces(self, visible: bool) -> None:
        """Show/hide the workspace buttons and layout button in the center of the bar.

        Bound to the "Show Workspaces on Panel" key in Desktop & Dock settings;
        when off (the default), the center is reserved for window icons only.
        """
        visible = bool(visible)
        self.ws_box.set_visible(visible)
        self.layout_btn.set_visible(visible)

    # ------------------------- Dock pins ----------------------------------- #
    def refresh_pins(self) -> None:
        """Rebuild the pinned-app buttons from settings.json (pinned_apps)."""
        try:
            from .. import preferences
            pins = list(preferences.load().get("pinned_apps", []))
        except Exception:
            pins = []
        while True:
            child = self.pins_box.get_first_child()
            if child is None:
                break
            self.pins_box.remove(child)
        for pin in pins[:12]:
            btn = Gtk.Button()
            btn.add_css_class("zde-icon-btn")
            icon = Gtk.Image.new_from_icon_name(str(pin.get("icon") or "application-x-executable"))
            icon.set_pixel_size(22)
            btn.set_child(icon)
            btn.set_tooltip_text(str(pin.get("name") or "Pinned app"))
            cmd = str(pin.get("cmd") or "")
            btn.connect("clicked", lambda _b, c=cmd: self._launch_pinned(c))
            gesture = Gtk.GestureClick.new()
            gesture.set_button(3)
            gesture.connect("pressed", lambda _g, _n, _x, _y, p=pin: self._toggle_pin(p))
            btn.add_controller(gesture)
            self.pins_box.append(btn)

    def _launch_pinned(self, cmd: str) -> None:
        if not cmd:
            return
        app = self.get_application()
        ipc = getattr(app, "ipc", None)
        if ipc is not None:
            ipc.send_command("exec", cmd)

    def _toggle_pin(self, pin: dict) -> None:
        """Add or remove a pin in settings.json and refresh the bar."""
        try:
            from .. import preferences
            prefs = preferences.load()
            pins = [p for p in prefs.get("pinned_apps", [])
                    if p.get("cmd") != pin.get("cmd")]
            if not any(p.get("cmd") == pin.get("cmd") for p in prefs.get("pinned_apps", [])):
                pins.append(pin)
            prefs["pinned_apps"] = pins[:12]
            preferences.save(prefs)
        except Exception:
            pass
        self.refresh_pins()

    def apply_dock_height(self, height: int) -> None:
        """Resize the layer surface and its exclusive zone live."""
        h = max(38, min(64, int(height)))
        self._dock_height = h
        mon_w = getattr(self, "_mon_w", 1280)
        self.set_default_size(mon_w, h)
        self.set_size_request(mon_w, h)
        try:
            if HAS_LAYER_SHELL:
                Gtk4LayerShell.set_exclusive_zone(self, h)
        except (TypeError, ValueError):
            pass

    def apply_dock_opacity(self, fraction: float) -> None:
        """Window-level opacity (the pill keeps its own glass background)."""
        value = max(0.55, min(1.0, float(fraction)))
        self._dock_opacity = value
        try:
            self.set_opacity(value)
        except Exception:
            pass

    # ------------------------- Position ----------------------------------- #
    def apply_position(self, pos: str) -> None:
        """Move the bar between the top (macOS/GNOME style) and the bottom.

        Re-anchors the layer-shell surface and flips the floating gap of the
        pill so the bar keeps its hover clearance on either edge.
        """
        top = str(pos) == "top"
        self._panel_position = "top" if top else "bottom"
        try:
            if HAS_LAYER_SHELL:
                # gtk4-layer-shell has no set_edge: placement is driven
                # purely by anchors. Set the new vertical anchor first and
                # only then drop the opposite one, so the surface is never
                # left anchorless (an anchorless layer surface gets centered
                # by the compositor, which would strand the bar mid-screen).
                main_edge = (Gtk4LayerShell.Edge.TOP if top
                             else Gtk4LayerShell.Edge.BOTTOM)
                other_edge = (Gtk4LayerShell.Edge.BOTTOM if top
                              else Gtk4LayerShell.Edge.TOP)
                Gtk4LayerShell.set_anchor(self, main_edge, True)
                Gtk4LayerShell.set_anchor(self, other_edge, False)
                Gtk4LayerShell.set_anchor(self, Gtk4LayerShell.Edge.LEFT, True)
                Gtk4LayerShell.set_anchor(self, Gtk4LayerShell.Edge.RIGHT, True)
                Gtk4LayerShell.set_exclusive_zone(self, self._dock_height)
        except (TypeError, ValueError, AttributeError):
            pass
        # Flip the floating gap from the pill's bottom edge to its top edge.
        try:
            root = self.get_child()
            if root is not None:
                if top:
                    root.add_css_class("zde-pill-top")
                else:
                    root.remove_css_class("zde-pill-top")
        except Exception:
            pass

    def set_panel_position(self, pos: str) -> None:
        """Apply, persist and broadcast a new bar position."""
        pos = "top" if str(pos) == "top" else "bottom"
        self.apply_position(pos)
        try:
            from .. import preferences
            prefs = preferences.load()
            prefs["panel_position"] = pos
            preferences.save(prefs)
        except Exception:
            pass
        app = self.get_application()
        ipc = getattr(app, "ipc", None)
        if ipc is not None:
            ipc.send_command("set_panel_position", pos)

    # ------------------------- Layout ------------------------------------- #
    # Layout strategy metadata: mode id -> (icon, human label).
    LAYOUT_MODES = {
        "master_stack": ("zde-layout-master", "Master-Stack"),
        "floating": ("zde-layout-floating", "Floating (macOS style)"),
        "columns": ("zde-layout-columns", "Columns (Niri style)"),
        "grid": ("zde-layout-grid", "Grid (bspwm style)"),
        "monocle": ("zde-layout-monocle", "Monocle (maximized)"),
    }

    def set_layout_mode(self, mode: str) -> None:
        # Accept the legacy "tiling" name from older broadcasts.
        if mode == "tiling":
            mode = "master_stack"
        self._layout_mode = mode if mode in self.LAYOUT_MODES else "master_stack"
        icon, label = self.LAYOUT_MODES[self._layout_mode]
        self.layout_btn.set_icon_name(icon)
        self.layout_btn.set_tooltip_text(f"{label} layout — click to cycle (Mod+Space)")

    # ------------------------- Clock -------------------------------------- #
    def _tick_clock(self) -> bool:
        self.clock_label.set_label(time.strftime("%H:%M"))
        return GLib.SOURCE_CONTINUE

    # ------------------------- Audio -------------------------------------- #
    def _build_audio_popover(self) -> Gtk.Popover:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        box.set_margin_top(8)
        box.set_margin_bottom(8)
        box.set_margin_start(10)
        box.set_margin_end(10)

        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.mute_btn = Gtk.Button(label="Mute")
        self.mute_btn.connect("clicked", lambda _b: self._on_mute_clicked())
        row.append(self.mute_btn)
        self.vol_value = Gtk.Label(label="")
        self.vol_value.set_xalign(1.0)
        self.vol_value.set_hexpand(True)
        row.append(self.vol_value)
        box.append(row)

        self.vol_scale = Gtk.Scale.new_with_range(
            Gtk.Orientation.HORIZONTAL, 0.0, 100.0, 1.0
        )
        self.vol_scale.set_size_request(180, -1)
        self.vol_scale.set_draw_value(False)
        self.vol_scale.connect("value-changed", self._on_scale_changed)
        box.append(self.vol_scale)

        pop = Gtk.Popover()
        pop.set_child(box)
        return pop

    def _on_mute_clicked(self) -> None:
        toggle_audio_mute()
        # Optimistic update, then poll the real state a moment later.
        GLib.timeout_add(120, self._refresh_audio)

    def _on_scale_changed(self, scale: Gtk.Scale) -> None:
        if self._syncing_scale:
            return
        value = scale.get_value()
        self.vol_value.set_label(f"{int(value)}%")
        self._pending_volume = value / 100.0
        if self._volume_source:
            GLib.source_remove(self._volume_source)
        self._volume_source = GLib.timeout_add(120, self._flush_volume)

    def _flush_volume(self) -> bool:
        self._volume_source = 0
        set_audio_volume(self._pending_volume)
        GLib.timeout_add(120, self._refresh_audio)
        return GLib.SOURCE_REMOVE

    def _refresh_audio(self) -> bool:
        muted, vol, detail = query_audio()
        self._muted, self._volume = muted, vol
        icon = (
            "audio-volume-muted-symbolic"
            if muted or vol == 0
            else "audio-volume-low-symbolic"
            if vol < 35
            else "audio-volume-medium-symbolic"
            if vol < 70
            else "audio-volume-high-symbolic"
        )
        self.audio_btn.set_icon_name(icon)
        self.audio_btn.set_tooltip_text(detail or f"Volume {vol}%")
        if hasattr(self, "mute_btn"):
            self.mute_btn.set_label("Unmute" if muted else "Mute")
            self.vol_value.set_label(f"{vol}%")
            self._syncing_scale = True
            self.vol_scale.set_value(float(vol))
            self._syncing_scale = False
        return GLib.SOURCE_CONTINUE

    def handle_media(self, action: str) -> None:
        """Immediate callback when an XF86 key arrives from the compositor."""
        if action == "mute":
            toggle_audio_mute()
        elif action == "volume_up":
            change_audio_volume(0.05)
        elif action == "volume_down":
            change_audio_volume(-0.05)
        GLib.timeout_add(80, self._refresh_audio)

    # ------------------------- Network ------------------------------------ #
    def _build_network_popover(self) -> Gtk.Popover:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        box.set_margin_top(8)
        box.set_margin_bottom(8)
        box.set_margin_start(10)
        box.set_margin_end(10)
        box.set_size_request(260, -1)

        self.net_status = Gtk.Label(label="…")
        self.net_status.set_xalign(0.0)
        box.append(self.net_status)

        actions = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.wifi_toggle_btn = Gtk.Button(label="Turn Off Wi-Fi")
        self.wifi_toggle_btn.connect("clicked", self._on_toggle_wifi)
        actions.append(self.wifi_toggle_btn)
        refresh_btn = Gtk.Button(label="Refresh")
        refresh_btn.connect("clicked", lambda _b: self._scan_wifi())
        actions.append(refresh_btn)
        box.append(actions)

        self.net_list = Gtk.ListBox()
        self.net_list.set_selection_mode(Gtk.SelectionMode.SINGLE)
        self.net_list.connect("row-activated", self._on_network_row)
        scroll = Gtk.ScrolledWindow()
        scroll.set_min_content_height(150)
        scroll.set_child(self.net_list)
        box.append(scroll)

        pwd_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        # Gtk.Entry with hidden text is more compatible than Gtk.PasswordEntry across GTK4 versions.
        self.pwd_entry = Gtk.Entry()
        self.pwd_entry.set_visibility(False)
        self.pwd_entry.set_input_purpose(Gtk.InputPurpose.PASSWORD)
        self.pwd_entry.set_placeholder_text("Password for the selected network")
        self.pwd_entry.set_hexpand(True)
        pwd_row.append(self.pwd_entry)
        connect_btn = Gtk.Button(label="Connect")
        connect_btn.connect("clicked", self._on_connect_clicked)
        pwd_row.append(connect_btn)
        box.append(pwd_row)

        pop = Gtk.Popover()
        pop.set_child(box)
        pop.connect("show", lambda _p: self._scan_wifi())
        return pop

    def _refresh_network(self) -> bool:
        kind, label = query_network()
        # Papirus colored icons first, symbolic fallbacks for bare systems.
        icon = {
            "wifi": _resolve(["network-wireless",
                              "network-wireless-symbolic"],
                             "network-wireless-symbolic"),
            "ethernet": _resolve(["network-wired",
                                  "network-wired-symbolic"],
                                 "network-wired-symbolic"),
        }.get(kind, _resolve(["network-offline", "network-offline-symbolic"],
                             "network-offline-symbolic"))
        self.net_btn.set_icon_name(icon)
        self.net_btn.set_tooltip_text(f"Network: {label}")
        if hasattr(self, "net_status"):
            self.net_status.set_label(f"Status: {label}")
        return GLib.SOURCE_CONTINUE

    def _on_toggle_wifi(self, _btn: Gtk.Button) -> None:
        # Optimistic toggle; the subsequent read corrects the state.
        label = self.wifi_toggle_btn.get_label()
        enable = label.startswith("Turn On")
        self.wifi_toggle_btn.set_label("Working…")

        def work() -> None:
            wifi_radio(enable)
            GLib.idle_add(self._after_wifi_action)

        threading.Thread(target=work, daemon=True).start()

    def _after_wifi_action(self) -> bool:
        self.wifi_toggle_btn.set_label("Turn Off Wi-Fi")
        self._refresh_network()
        self._scan_wifi()
        return GLib.SOURCE_REMOVE

    def _scan_wifi(self) -> None:
        # Show an immediate loading state.
        while True:
            row = self.net_list.get_first_child()
            if row is None:
                break
            self.net_list.remove(row)
        loading = Gtk.Label(label="Searching for networks…")
        loading.set_xalign(0.0)
        self.net_list.append(loading)

        def work() -> None:
            nets = query_wifi_networks()
            GLib.idle_add(self._populate_wifi, nets)

        threading.Thread(target=work, daemon=True).start()

    def _populate_wifi(self, nets: list[tuple[str, int, bool]]) -> bool:
        while True:
            row = self.net_list.get_first_child()
            if row is None:
                break
            self.net_list.remove(row)
        if not nets:
            empty = Gtk.Label(label="No Wi-Fi networks found (or Wi-Fi is turned off)")
            empty.set_xalign(0.0)
            self.net_list.append(empty)
            self.wifi_toggle_btn.set_label("Turn On Wi-Fi")
            return GLib.SOURCE_REMOVE
        self.wifi_toggle_btn.set_label("Turn Off Wi-Fi")
        for ssid, signal, secured in nets:
            lock = "" if secured else ""
            row = Gtk.ListBoxRow()
            row._zde_ssid = ssid  # type: ignore[attr-defined]
            box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            name = Gtk.Label(label=ssid)
            name.set_xalign(0.0)
            name.set_hexpand(True)
            sig = Gtk.Label(label=f"{signal}% {lock}")
            box.append(name)
            box.append(sig)
            row.set_child(box)
            self.net_list.append(row)
        return GLib.SOURCE_REMOVE

    def _on_network_row(self, _listbox, row) -> None:
        ssid = getattr(row, "_zde_ssid", None)
        if ssid:
            self._selected_ssid = ssid
            self.net_status.set_label(f"Selected network: {ssid}")

    def _on_connect_clicked(self, _btn: Gtk.Button) -> None:
        ssid = self._selected_ssid
        if not ssid:
            self.net_status.set_label("Select a network from the list first.")
            return
        password = self.pwd_entry.get_text() or None
        self.net_status.set_label(f"Connecting to {ssid}…")

        def work() -> None:
            ok, msg = connect_wifi(ssid, password)
            GLib.idle_add(self._after_connect, ok, msg)

        threading.Thread(target=work, daemon=True).start()

    def _after_connect(self, ok: bool, msg: str) -> bool:
        if ok:
            self.net_status.set_label("Connected.")
            self.pwd_entry.set_text("")
        else:
            short = (msg or "Connection failed").splitlines()[-1][:120]
            self.net_status.set_label(f"Connection failed: {short}")
        self._refresh_network()
        return GLib.SOURCE_REMOVE

    # ------------------------- Taskbar ----------------------------------- #
    @staticmethod
    def _theme_has(icon_name: str) -> bool:
        """True when the active icon theme actually ships this icon."""
        if not icon_name:
            return False
        try:
            display = Gdk.Display.get_default()
            if display is None:
                return False
            theme = Gtk.IconTheme.get_for_display(display)
            return theme is not None and theme.has_icon(icon_name)
        except Exception:
            return False

    @staticmethod
    def _icon_for(app_id: str | None) -> str:
        aid = (app_id or "").strip()
        low = aid.lower()
        if low.startswith("zde-"):
            return low  # Multi-layer custom ZDE icons

        # Firefox family (firefox, Firefox, org.mozilla.firefox, firefox_esr,
        # flatpak-wrapped ids...): prefer the real firefox icon from the
        # system theme so the taskbar shows the brand icon, not a generic
        # symbolic placeholder.
        if "firefox" in low:
            for cand in ("firefox", "firefox-esr", "org.mozilla.firefox",
                         "web-browser-symbolic",
                         "internet-web-browser-symbolic"):
                if Panel._theme_has(cand):
                    return cand

        # Many apps ship an icon named exactly after their app id
        # (org.gnome.TextEditor, code, unityhub, ...); try the full id, then
        # its last dotted segment, against the live theme.
        for cand in (aid, low.rsplit(".", 1)[-1]):
            if cand and Panel._theme_has(cand):
                return cand

        # Mapped candidates for well-known apps: crisp Papirus artwork
        # first, symbolic names as fallback on systems without Papirus.
        table = {
            "foot": ["utilities-terminal", "utilities-terminal-symbolic"],
            "footclient": ["utilities-terminal", "utilities-terminal-symbolic"],
            "org.gnome.nautilus": ["system-file-manager",
                                   "system-file-manager-symbolic"],
            "nautilus": ["system-file-manager", "system-file-manager-symbolic"],
            "thunar": ["system-file-manager", "system-file-manager-symbolic"],
            "dolphin": ["system-file-manager", "system-file-manager-symbolic"],
            "chromium": ["web-browser", "web-browser-symbolic",
                         "chromium"],
            "google-chrome": ["web-browser", "web-browser-symbolic",
                              "google-chrome"],
            "org.gnome.texteditor": ["text-editor", "text-editor-symbolic",
                                     "org.gnome.TextEditor"],
            "code": ["visual-studio-code", "text-editor",
                     "text-editor-symbolic"],
            "codium": ["vscodium", "text-editor", "text-editor-symbolic"],
            "org.gnome.settings": ["preferences-system",
                                   "preferences-system-symbolic"],
            "pavucontrol": ["multimedia-volume-control",
                            "audio-volume-high-symbolic"],
            "org.gnome.eog": ["image-viewer", "image-viewer-symbolic",
                              "org.gnome.eog"],
            "eog": ["image-viewer", "image-viewer-symbolic"],
            "vlc": ["vlc", "video-player-symbolic"],
            "mpv": ["mpv", "video-player-symbolic"],
        }
        for cand in table.get(low, []):
            if Panel._theme_has(cand):
                return cand
        return "application-x-executable-symbolic"

    def update_windows(self, items: list[dict]) -> None:
        # Safely clear the taskbar container.
        while True:
            child = self.taskbar.get_first_child()
            if child is None:
                break
            self.taskbar.remove(child)

        current_ws = getattr(self, "_active_ws", 0)
        for item in items:
            wid = item.get("id")
            title = item.get("title") or item.get("app_id") or "Window"
            app_id = item.get("app_id")
            ws = int(item.get("workspace", 0))
            active = bool(item.get("active"))

            btn = Gtk.Button()
            btn.add_css_class("zde-task")
            if active:
                btn.add_css_class("zde-task-active")
            if ws != current_ws:
                btn.add_css_class("zde-task-other")
            btn.set_tooltip_text(f"{title}  ·  Workspace {ws + 1}")

            box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
            img = Gtk.Image.new_from_icon_name(self._icon_for(app_id))
            img.set_pixel_size(18)
            label = Gtk.Label(label=title)
            label.set_max_width_chars(18)
            label.set_ellipsize(Pango.EllipsizeMode.END)
            box.append(img)
            box.append(label)
            btn.set_child(box)

            def focus(_b, window_id=wid):
                app = self.get_application()
                ipc = getattr(app, "ipc", None)
                if ipc is not None and window_id:
                    ipc.send_command("focus_window", int(window_id))

            def close_middle(_gesture, _n, _x, _y, window_id=wid):
                app = self.get_application()
                ipc = getattr(app, "ipc", None)
                if ipc is not None and window_id:
                    ipc.send_command("close_window", int(window_id))

            btn.connect("clicked", focus)
            middle = Gtk.GestureClick.new()
            middle.set_button(2)  # Middle mouse button
            middle.connect("pressed", close_middle)
            btn.add_controller(middle)

            # Right-click (button 3): pin this running app to the dock.
            right = Gtk.GestureClick.new()
            right.set_button(3)
            right.connect("pressed", lambda _g, _n, _x, _y, t=title, a=app_id:
                          self._toggle_pin({"name": t, "icon": self._icon_for(a),
                                            "cmd": a or t}))
            btn.add_controller(right)
            self.taskbar.append(btn)

    # ------------------------- General update ----------------------------- #
    def update(
        self,
        active_ws: int | None = None,
        title: str | None = None,
        app_id: str | None = None,
    ) -> None:
        if active_ws is not None:
            self._active_ws = active_ws
            self._set_active_ws(active_ws)
        if title:
            self.title_label.set_label(title)
        elif app_id:
            self.title_label.set_label(app_id)
        else:
            self.title_label.set_label("zde")

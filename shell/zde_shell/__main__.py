"""Entry point for the unified Shell process (Panel + Start Menu + Settings + Background)."""

from __future__ import annotations

import argparse
import glob
import os
import sys
import time
from pathlib import Path


def _bootstrap_layer_shell_preload() -> None:
    """Load gtk4-layer-shell via LD_PRELOAD before libwayland-client.

    When the library is imported through GObject-Introspection inside Python,
    gtk4-layer-shell intercepts wayland-client symbols, so it must be loaded
    first. We re-exec the process once with the correct LD_PRELOAD. If it
    cannot be found, we tell the panel to run in xdg fallback mode via
    ZDE_NO_LAYER_SHELL.
    """
    # Haswell hardware: GLES3 only and Vulkan is missing/slow; force the GTK renderer to GL.
    os.environ.setdefault("GSK_RENDERER", "gl")
    if os.environ.get("ZDE_NO_LAYER_SHELL") == "1":
        return
    if "gtk4-layer-shell" in os.environ.get("LD_PRELOAD", ""):
        return

    lib = None
    try:
        import ctypes.util

        lib = ctypes.util.find_library("gtk4-layer-shell")
    except Exception:
        lib = None
    if not lib:
        hits = sorted(
            glob.glob("/usr/lib*/libgtk4-layer-shell.so*")
            + glob.glob("/usr/local/lib*/libgtk4-layer-shell.so*")
        )
        lib = hits[0] if hits else None

    if not lib:
        os.environ["ZDE_NO_LAYER_SHELL"] = "1"
        return

    existing = os.environ.get("LD_PRELOAD", "")
    os.environ["LD_PRELOAD"] = lib + (":" + existing if existing else "")
    try:
        with open("/proc/self/cmdline", "rb") as handle:
            argv = [p.decode(errors="replace") for p in handle.read().split(b"\0") if p]
        if argv:
            os.execvpe(argv[0], argv, os.environ)
    except OSError:
        os.environ["ZDE_NO_LAYER_SHELL"] = "1"


_bootstrap_layer_shell_preload()

import gi  # noqa: E402

gi.require_version("Gtk", "4.0")
gi.require_version("Gio", "2.0")
gi.require_version("Gdk", "4.0")
from gi.repository import Gdk, Gio, Gtk  # noqa: E402

from . import preferences, theme as theme_mod  # noqa: E402
from .ipc import IpcClient  # noqa: E402
from .protocol import bootstrap_ready  # noqa: E402
from .widgets import Launcher, Panel  # noqa: E402
from .widgets.palette import PaletteWindow  # noqa: E402
from .widgets.clipboard import ClipboardWindow  # noqa: E402
from .settings_app import SettingsWindow  # noqa: E402
from .background import BackgroundWindow  # noqa: E402


def default_ipc_path() -> Path:
    if env := os.environ.get("ZDE_IPC_SOCKET"):
        return Path(env)
    runtime = os.environ.get("XDG_RUNTIME_DIR") or "/tmp"
    return Path(runtime) / "zde" / "ipc.sock"


class ZdeApp(Gtk.Application):
    def __init__(self, ipc_path: Path):
        super().__init__(
            application_id="org.zde.Shell",
            flags=Gio.ApplicationFlags.FLAGS_NONE,
        )
        self.ipc_path = ipc_path
        self.ipc: IpcClient | None = None
        self.panel: Panel | None = None
        self.launcher: Launcher | None = None
        self.palette: PaletteWindow | None = None
        self.clipboard: ClipboardWindow | None = None
        self.settings_window: SettingsWindow | None = None
        self.background_window: BackgroundWindow | None = None
        self.css_provider: Gtk.CssProvider | None = None
        self.prefs = preferences.load()
        self._gap_synced = False

    # ------------------------------ Lifecycle ------------------------------- #
    def do_startup(self) -> None:
        Gtk.Application.do_startup(self)
        # Activate the saved interface language before any widget is built.
        from . import i18n as _i18n
        _i18n.set_language(str(self.prefs.get("language", "en")))
        # Prefer the professional Papirus icon theme when installed.
        from . import icons as _icons
        _icons.activate_preferred_theme()
        self.css_provider = Gtk.CssProvider()
        try:
            theme_mod.apply_to_provider(self.css_provider, self.prefs.get("theme"))
        except (OSError, ValueError) as exc:
            print(f"[zde] theme load failed: {exc}", flush=True)
        display = Gdk.Display.get_default()
        if display is not None and self.css_provider is not None:
            Gtk.StyleContext.add_provider_for_display(
                display, self.css_provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
            )

    def do_activate(self) -> None:
        if self.panel is not None:
            return
        self.ipc = IpcClient(self.ipc_path, self.on_event, self.on_connection)
        self.launcher = Launcher(self, on_exec=self.exec_app,
                                 on_pins_changed=self.refresh_pins)
        self.panel = Panel(
            self,
            on_open_launcher=self.toggle_launcher,
            on_close_window=lambda: self.ipc and self.ipc.send_command("close"),
            on_workspace=lambda idx: self.ipc and self.ipc.send_command("workspace", idx),
            on_toggle_layout=self.toggle_layout,
            on_screenshot=self.screenshot,
            on_open_ai=self.open_mira_ai,
            max_workspaces=5,
        )
        # The compositor starts in tiling mode; set the bar button accordingly.
        self.panel.set_layout_mode("tiling")
        self.panel.present()
        # Apply the saved wallpaper if one exists.
        if self.prefs.get("wallpaper"):
            self.apply_wallpaper(self.prefs["wallpaper"])

    # ------------------------------ Theme ----------------------------------- #
    def apply_theme(self, theme_id: str) -> None:
        self.prefs["theme"] = theme_id
        if self.css_provider is not None:
            theme_mod.apply_to_provider(self.css_provider, theme_id)

    def apply_wallpaper(self, path: str) -> None:
        if self.background_window is not None:
            self.background_window.destroy()
            self.background_window = None
        if path:
            try:
                win = BackgroundWindow(self, path)
                win.present()
                self.background_window = win
            except Exception as exc:  # Never break the shell because of the background
                print(f"[zde] wallpaper failed: {exc}", flush=True)

    def open_settings(self, page: str = "appearance") -> None:
        if self.settings_window is not None:
            self.settings_window.present()
            # If the window already exists, navigate to the requested page.
            try:
                self.settings_window.show(page)
            except Exception:
                pass
            return
        win = SettingsWindow(self, self.prefs, page)
        win.connect("close-request", self._on_settings_closed)
        self.settings_window = win
        win.present()

    def _on_settings_closed(self, win) -> bool:
        self.settings_window = None
        return False

    # ------------------------------ Events ---------------------------------- #
    def on_connection(self, ok: bool) -> None:
        if self.panel is not None:
            self.panel.title_label.set_label("zde" if ok else "zde (disconnected)")

    def on_event(self, event: dict) -> None:
        name = event.get("event")
        if name == "ready":
            if self.panel is not None:
                count = int(event.get("workspaces", 5))
                self.panel.set_workspaces(count)
                self.panel.update(active_ws=int(event.get("active", 0)))
            # Request the window list to build the taskbar.
            if self.ipc is not None:
                self.ipc.send_command("list_windows")
        elif name == "windows":
            if self.panel is not None:
                self.panel.update_windows(event.get("items", []))
            # Sync the saved gap with the compositor once after readiness.
            if not self._gap_synced and self.ipc is not None:
                self._gap_synced = True
                self.ipc.send_command("set_gap", int(self.prefs.get("gap", 6)))
                # Restore the saved window layout strategy and master ratio.
                self.ipc.send_command("layout",
                                      str(self.prefs.get("layout_mode", "master_stack")))
                self.ipc.send_command("set_split_ratio",
                                      float(self.prefs.get("split_ratio", 0.55)))
                # Restore the saved bar position (top bar / bottom dock).
                self.ipc.send_command("set_panel_position",
                                      str(self.prefs.get("panel_position", "bottom")))
                # Restore input sources, the switch shortcut and key repeat.
                layouts = self.prefs.get("keyboard_layouts")
                if isinstance(layouts, list) and layouts:
                    self.ipc.send_command("set_keyboard_layouts",
                                          [str(x) for x in layouts])
                else:
                    self.ipc.send_command("set_keyboard_layout",
                                          str(self.prefs.get("keyboard_layout", "us")))
                self.ipc.send_command("set_layout_switch",
                                      str(self.prefs.get("layout_switch", "none")))
                self.ipc.send_command("set_key_repeat", {
                    "rate": int(self.prefs.get("key_repeat_rate", 25)),
                    "delay": int(self.prefs.get("key_repeat_delay", 200)),
                })
                # Push the saved idle policy (screen blank / auto suspend).
                self.ipc.send_command("set_idle_policy", {
                    "blank": int(self.prefs.get("screen_blank_timeout", 300)),
                    "suspend": int(self.prefs.get("auto_suspend_timeout", 900)),
                })
        elif name == "focus":
            if self.panel is not None:
                self.panel.update(title=event.get("title"), app_id=event.get("app_id"))
        elif name == "workspace":
            if self.panel is not None:
                self.panel.update(active_ws=int(event.get("active", 0)))
        elif name == "layout":
            mode = str(event.get("mode", "tiling"))
            if self.panel is not None:
                self.panel.set_layout_mode(mode)
        elif name == "media":
            if self.panel is not None:
                self.panel.handle_media(str(event.get("action", "")))
        elif name == "toggle_launcher":
            self.toggle_launcher()
        elif name == "palette":
            self.toggle_palette()
        elif name == "clipboard":
            self.toggle_clipboard()
        elif name == "screenshot":
            path = event.get("path")
            if path:
                print(f"[zde] screenshot saved: {path}", flush=True)

    # ------------------------------ Commands ------------------------------- #
    def toggle_layout(self) -> None:
        if self.ipc is not None:
            self.ipc.send_command("toggle_layout")

    def screenshot(self) -> None:
        if self.ipc is not None:
            self.ipc.send_command("screenshot")

    def toggle_launcher(self) -> None:
        if self.launcher is None:
            return
        if self.launcher.get_visible():
            self.launcher.hide()
        else:
            self.launcher.show_launcher()

    def toggle_palette(self) -> None:
        if self.palette is None:
            self.palette = PaletteWindow(
                self, on_exec=self.exec_app, on_action=self.palette_action)
        self.palette.toggle()

    def toggle_clipboard(self) -> None:
        if self.clipboard is None:
            self.clipboard = ClipboardWindow(self)
        if self.clipboard.get_visible():
            self.clipboard.hide()
        else:
            self.clipboard.show_clipboard()

    def refresh_pins(self) -> None:
        """Rebuild the dock pinned-app buttons after a pin/unpin action."""
        if self.panel is not None:
            self.panel.refresh_pins()

    def palette_action(self, action: str) -> None:
        if action == "lock":
            self.exec_app(os.path.expanduser("~/.local/bin/zde-lock"))
        elif action == "screenshot":
            self.screenshot()
        elif action == "layout":
            self.toggle_layout()
        elif action.startswith("app:"):
            name = action.split(":", 1)[1]
            self.exec_app(os.path.expanduser(f"~/.local/bin/{name}"))
        elif action.startswith("settings:"):
            self.open_settings(action.split(":", 1)[1])

    def exec_app(self, cmd: str) -> None:
        if self.ipc is not None:
            self.ipc.send_command("exec", cmd)

    def open_mira_ai(self) -> None:
        """Open the Mira AI assistant via IPC so the compositor resolves session variables."""
        if self.ipc is not None:
            self.ipc.send_command("exec", os.path.expanduser("~/.local/bin/mira-ai"))


def main() -> int:
    parser = argparse.ArgumentParser(description="zde unified shell")
    parser.add_argument("--ipc", type=Path, default=None, help="Path to the IPC socket")
    args = parser.parse_args()

    ipc_path = args.ipc or default_ipc_path()

    # Discover the Wayland socket name before Gtk.init(), retrying on slow disks.
    ready: dict = {}
    for _attempt in range(40):
        ready = bootstrap_ready(ipc_path, timeout=1.0)
        if ready.get("wayland_socket"):
            break
        time.sleep(0.5)
    wayland_socket = ready.get("wayland_socket")
    if wayland_socket:
        os.environ["WAYLAND_DISPLAY"] = str(wayland_socket)
        os.environ["GDK_BACKEND"] = "wayland"
    else:
        print("[zde] warning: could not discover the Wayland socket via IPC", flush=True)

    app = ZdeApp(ipc_path)
    return app.run([])


if __name__ == "__main__":
    raise SystemExit(main())

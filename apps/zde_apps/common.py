"""Shared foundation for ZDE apps: active-theme loading, a unified window, and lifecycle.

Each app is a standalone process opened on demand and exits completely on close
(no background services).
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
from gi.repository import Gdk, Gtk  # noqa: E402

APP_ID_PREFIX = "org.zde.app"


def config_dir() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME")
    return Path(base) if base else Path.home() / ".config"


def settings() -> dict:
    try:
        data = json.loads((config_dir() / "zde" / "settings.json").read_text("utf-8"))
        if isinstance(data, dict):
            return data
    except (OSError, ValueError):
        pass
    return {"theme": "catppuccin-mocha", "gap": 6}


def shell_pkg_dir() -> Path | None:
    """Locate the shell package directory (installed or source tree) to reuse themes and app.css."""
    candidates = [
        Path.home() / ".local/share/zde/shell/zde_shell",
        Path("/usr/local/share/zde/shell/zde_shell"),
        Path("/usr/share/zde/shell/zde_shell"),
        Path(__file__).resolve().parents[2] / "shell" / "zde_shell",
    ]
    for c in candidates:
        if (c / "themes").is_dir():
            return c
    return None


_EXTRA_CSS = b"""
.zde-app { background-color: @base; color: @text; }
.zde-app .card { background:@solid_surface; border:1px solid @border; border-radius:16px; padding:14px; }
.zde-app .h1 { font-size:20px; font-weight:900; color:@text; }
.zde-app .muted { color:@subtext; font-size:12px; }
.zde-app .big { font-size:30px; font-weight:900; color:@accent; font-variant-numeric:tabular-nums; }
.zde-app button { border-radius:11px; }
.zde-app .primary { background:linear-gradient(135deg,@accent,@accent_strong); color:@accent_fg; font-weight:800; padding:8px 16px; }
.zde-app .ghost { background:@surface_alt; color:@text; padding:7px 14px; font-weight:700; }
.zde-app .danger { background:@danger; color:@base; font-weight:800; padding:8px 16px; }
.zde-app entry, .zde-app .entry { background:alpha(@base,.55); border:1px solid @border; border-radius:10px; padding:7px 10px; color:@text; }
.zde-app list, .zde-app list row { background:transparent; color:@text; }
.zde-app list row { border-radius:10px; margin:1px 2px; }
.zde-app list row:hover, .zde-app list row:selected { background:@surface_alt; }
.zde-app textview, .zde-app text { background:@mantle; color:@text; }
.zde-app .mono { font-family: monospace; }
.zde-app .chip { background:alpha(@accent,.16); color:@accent; border-radius:999px; padding:2px 10px; font-weight:800; font-size:11px; }
.zde-app .ok { color:@success; font-weight:800; } .zde-app .warn { color:@warning; font-weight:800; } .zde-app .bad { color:@danger; font-weight:800; }
.zde-app grid { border-radius:14px; }
.zde-app .calc-key { font-size:18px; font-weight:800; min-height:46px; border-radius:14px; background:@surface_alt; color:@text; }
.zde-app .calc-op { background:alpha(@accent,.2); color:@accent; }
.zde-app .calc-eq { background:linear-gradient(135deg,@accent,@accent_strong); color:@accent_fg; }
.zde-app .calc-screen { background:@mantle; border:1px solid @border; border-radius:16px; padding:14px; font-size:30px; font-weight:800; font-variant-numeric:tabular-nums; }
"""


def build_css(theme_id: str) -> bytes:
    pkg = shell_pkg_dir()
    parts: list[bytes] = []
    if pkg is not None:
        tf = pkg / "themes" / f"{theme_id}.css"
        if not tf.is_file():
            tf = pkg / "themes" / "catppuccin-mocha.css"
        if tf.is_file():
            parts.append(tf.read_bytes())
        app_css = pkg / "app.css"
        if app_css.is_file():
            parts.append(app_css.read_bytes())
    parts.append(_EXTRA_CSS)
    return b"\n".join(parts)


def launch(key: str, title: str, width: int, height: int, build) -> int:
    """Create a single GTK4 application and run build(window, app)."""
    prefs = settings()
    theme_id = str(prefs.get("theme", "catppuccin-mocha"))

    class _App(Gtk.Application):
        def __init__(self):
            super().__init__(application_id=f"{APP_ID_PREFIX}.{key}")
            self.win: Gtk.ApplicationWindow | None = None

        def do_activate(self):
            if self.win is not None:
                self.win.present()
                return
            win = Gtk.ApplicationWindow(application=self)
            win.set_title(title)
            win.set_default_size(width, height)
            win.add_css_class("zde-app")
            try:
                win.set_icon_name(f"zde-{key}")
            except Exception:
                pass
            provider = Gtk.CssProvider()
            provider.load_from_data(build_css(theme_id))
            display = Gdk.Display.get_default()
            if display is not None:
                Gtk.StyleContext.add_provider_for_display(
                    display, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
                )
            build(win, self)
            # Closing the window terminates the whole process (no background services).
            win.connect("close-request", lambda *_a: (self.quit(), False)[1])
            win.present()
            self.win = win

    # Do not pass full sys.argv: the app key (calc/…) is not a file to open,
    # and GApplication would treat it as a file argument and reject it.
    return _App().run([sys.argv[0]])


def run_foot(command: str) -> None:
    """Run an interactive command in a foot terminal that closes after completion."""
    import shlex
    import subprocess

    inner = f"{command}; echo; echo ' Done'; sleep 2"
    line = "foot -e sh -c " + shlex.quote(inner)
    subprocess.Popen(["/bin/sh", "-c", line], stdin=subprocess.DEVNULL,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     start_new_session=True)

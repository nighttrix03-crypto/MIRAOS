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


def activate_icon_theme() -> None:
    """Prefer the Papirus icon theme (via the shell helper when available)."""
    pkg = shell_pkg_dir()
    if pkg is not None:
        parent = str(pkg.parent)
        if parent not in sys.path:
            sys.path.insert(0, parent)
    try:
        from zde_shell import icons  # type: ignore
        icons.activate_preferred_theme()
    except ImportError:
        pass


def resolve_icon(candidates, fallback: str = "application-x-executable") -> str:
    """Theme-aware icon resolution (shell helper when available)."""
    pkg = shell_pkg_dir()
    if pkg is not None:
        parent = str(pkg.parent)
        if parent not in sys.path:
            sys.path.insert(0, parent)
    try:
        from zde_shell import icons  # type: ignore
        return icons.resolve(candidates, fallback)
    except ImportError:
        return list(candidates)[0] if candidates else fallback


def init_i18n(prefs: dict):
    """Load the shared shell i18n engine and activate the saved language.

    Every app therefore translates through exactly the same engine as the
    shell (zde_shell.i18n). If the shell package cannot be found, a safe
    pass-through translator is returned so apps never break.
    """
    pkg = shell_pkg_dir()
    if pkg is not None:
        parent = str(pkg.parent)
        if parent not in sys.path:
            sys.path.insert(0, parent)
    try:
        from zde_shell import i18n  # type: ignore
        i18n.set_language(str(prefs.get("language", "en")))
        return i18n
    except ImportError:
        class _Fallback:
            @staticmethod
            def tr(key: str) -> str:
                return key

            @staticmethod
            def is_rtl() -> bool:
                return False

        return _Fallback()


_i18n_module = None


def get_i18n():
    """Cached access to the shared i18n engine (initialized from settings.json)."""
    global _i18n_module
    if _i18n_module is None:
        _i18n_module = init_i18n(settings())
    return _i18n_module


_metrics_cache: dict = {"at": 0.0, "data": None}


def blood_metrics(ttl: float = 10.0) -> dict | None:
    """System vitals from the mira-blood-metrics engine (None if absent).

    Results are cached for `ttl` seconds so continuous UIs never pay the
    engine's 150 ms sampling window more often than needed.
    """
    import json
    import shutil
    import subprocess
    import time

    now = time.monotonic()
    cached = _metrics_cache.get("data")
    if cached is not None and now - float(_metrics_cache.get("at", 0.0)) < ttl:
        return cached
    engine = shutil.which("mira-blood-metrics")
    if engine is None:
        return None
    try:
        proc = subprocess.run([engine], capture_output=True, text=True, timeout=5)
        if proc.returncode == 0 and proc.stdout.strip():
            data = json.loads(proc.stdout)
            _metrics_cache["at"] = now
            _metrics_cache["data"] = data
            return data
    except (OSError, subprocess.SubprocessError, ValueError):
        pass
    return None


def blood_scan_apps() -> list[dict] | None:
    """Application index from the mira-blood-scan engine (None if absent).

    Returns [{"name", "exec", "icon", "cats"}] parsed from the engine's TSV
    output, plus the hardware header under the "hardware" key when present.
    """
    import shutil
    import subprocess

    engine = shutil.which("mira-blood-scan")
    if engine is None:
        return None
    try:
        proc = subprocess.run([engine], capture_output=True, text=True, timeout=10)
        if proc.returncode != 0:
            return None
        apps: list[dict] = []
        hardware: dict = {}
        for line in proc.stdout.splitlines():
            if line.startswith("#H\t"):
                parts = line.split("\t")
                if len(parts) >= 3:
                    hardware = {"cpu": parts[1], "ram_mb": parts[2]}
                continue
            parts = line.split("\t")
            if len(parts) >= 2 and parts[0] and parts[1]:
                apps.append({
                    "name": parts[0],
                    "exec": parts[1],
                    "icon": parts[2] if len(parts) > 2 else "",
                    "cats": parts[3] if len(parts) > 3 else "",
                })
        if not apps:
            return None
        return [{"apps": apps, "hardware": hardware}]
    except (OSError, subprocess.SubprocessError):
        return None


def play_system_sound(name: str) -> None:
    """Play a short system sound effect if a sound server helper exists.

    Uses canberra-gtk-play (standard on most distros) and fails silently so
    the zero-freeze policy is never affected by missing audio assets.
    """
    import shutil
    import subprocess

    if shutil.which("canberra-gtk-play") is None:
        return
    try:
        subprocess.Popen(
            ["canberra-gtk-play", "-i", name],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    except OSError:
        pass


_EXTRA_CSS = b"""
.zde-app { background-color: @base; color: @text; }
.zde-app .card { background:@solid_surface; border:1px solid @border; border-radius:16px; padding:14px; box-shadow:0 6px 18px alpha(@shadow,.30); transition:border-color 160ms ease, box-shadow 200ms ease; }
.zde-app .card:hover { border-color:alpha(@accent,.35); box-shadow:0 8px 24px alpha(@shadow,.42); }
.zde-app .h1 { font-size:20px; font-weight:900; color:@text; }
.zde-app .muted { color:@subtext; font-size:12px; }
.zde-app .big { font-size:30px; font-weight:900; color:@accent; font-variant-numeric:tabular-nums; }
.zde-app button { border-radius:11px; transition:background-color 150ms ease, box-shadow 160ms ease, border-color 150ms ease; }
.zde-app button:focus-visible { outline:none; box-shadow:0 0 0 2px alpha(@accent,.55); }
.zde-app .primary { background:linear-gradient(135deg,@accent,@accent_strong); color:@accent_fg; font-weight:800; padding:8px 16px; }
.zde-app .primary:hover { filter:brightness(1.07); }
.zde-app .ghost { background:@surface_alt; color:@text; padding:7px 14px; font-weight:700; }
.zde-app .ghost:hover { background:@overlay; }
.zde-app .danger { background:@danger; color:@base; font-weight:800; padding:8px 16px; }
.zde-app .danger:hover { filter:brightness(1.06); }
.zde-app entry, .zde-app .entry { background:alpha(@base,.55); border:1px solid @border; border-radius:10px; padding:7px 10px; color:@text; transition:border-color 160ms ease, box-shadow 160ms ease; }
.zde-app entry:focus, .zde-app .entry:focus { border-color:@accent; box-shadow:0 0 0 3px alpha(@accent,.18); }
.zde-app list, .zde-app list row { background:transparent; color:@text; }
.zde-app list row { border-radius:10px; margin:1px 2px; transition:background-color 140ms ease; }
.zde-app list row:hover, .zde-app list row:selected { background:@surface_alt; }
.zde-app textview, .zde-app text { background:@mantle; color:@text; }
.zde-app .mono { font-family: monospace; }
.zde-app .chip { background:alpha(@accent,.16); color:@accent; border-radius:999px; padding:2px 10px; font-weight:800; font-size:11px; }
.zde-app .ok { color:@success; font-weight:800; } .zde-app .warn { color:@warning; font-weight:800; } .zde-app .bad { color:@danger; font-weight:800; }
.zde-app grid { border-radius:14px; }
.zde-app .calc-key { font-size:18px; font-weight:800; min-height:46px; border-radius:14px; background:@surface_alt; color:@text; transition:background-color 130ms ease; }
.zde-app .calc-key:hover { background:@overlay; }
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
    i18n = init_i18n(prefs)
    activate_icon_theme()
    rtl = bool(i18n.is_rtl())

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
            if rtl:
                win.set_default_direction(Gtk.TextDirection.RTL)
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

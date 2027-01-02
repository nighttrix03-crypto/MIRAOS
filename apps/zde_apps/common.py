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
.zde-app {
  background-color: @base;
  color: @text;
  font-family: "Inter", "Cantarell", "Noto Sans", "DejaVu Sans", sans-serif;
  font-size: 9pt;
}
.zde-app label { font-size: 9pt; }
.zde-app .mono, .zde-app monospace { font-family: "JetBrains Mono", "Fira Code", "DejaVu Sans Mono", monospace; }

/* ---- Surfaces and cards ---- */
.zde-app .card {
  background: @solid_surface;
  border: 1px solid @border;
  border-radius: 12px;
  padding: 10px 12px;
  box-shadow: 0 3px 10px alpha(@shadow, .18);
  transition: border-color 150ms ease, box-shadow 180ms ease;
}
.zde-app .card:hover { border-color: alpha(@accent, .30); box-shadow: 0 5px 16px alpha(@shadow, .28); }
.zde-app .view { background: @mantle; border: 1px solid @border; border-radius: 10px; }

/* ---- Typography scale (compact, OS-native micro-copy) ---- */
.zde-app .h1 { font-size: 12pt; font-weight: 800; color: @text; letter-spacing: -0.01em; }
.zde-app .h2 { font-size: 10pt; font-weight: 800; color: @text; }
.zde-app .muted, .zde-app .dim-label { color: @subtext; font-size: 8.5pt; }
.zde-app .section-title { font-size: 8pt; font-weight: 800; color: @subtext; letter-spacing: .07em; text-transform: uppercase; }
.zde-app .row-title { font-weight: 700; font-size: 9pt; }
.zde-app .row-sub { color: @subtext; font-size: 8.5pt; }
.zde-app .big { font-size: 16pt; font-weight: 900; color: @accent; font-variant-numeric: tabular-nums; }
.zde-app .stat-value { font-size: 14pt; font-weight: 850; color: @text; font-variant-numeric: tabular-nums; }
.zde-app .stat-label { font-size: 7.5pt; color: @subtext; font-weight: 800; letter-spacing: .06em; text-transform: uppercase; }

/* ---- Buttons: compact GNOME/macOS-grade controls ---- */
.zde-app button {
  min-height: 28px;
  padding: 4px 10px;
  border-radius: 8px;
  font-size: 9pt;
  font-weight: 650;
  transition: background-color 130ms ease, box-shadow 140ms ease, border-color 130ms ease, filter 130ms ease;
}
.zde-app button image { -gtk-icon-size: 16px; }
.zde-app button:focus-visible { outline: none; box-shadow: 0 0 0 2px alpha(@accent, .55); }
.zde-app .primary {
  background: linear-gradient(135deg, @accent, @accent_strong);
  color: @accent_fg; font-weight: 800; padding: 5px 14px;
}
.zde-app .primary:hover { filter: brightness(1.08); }
.zde-app .primary:active { filter: brightness(.95); }
.zde-app .ghost { background: @surface_alt; color: @text; padding: 4px 11px; }
.zde-app .ghost:hover { background: @overlay; }
.zde-app .flat { background: transparent; box-shadow: none; border-color: transparent; }
.zde-app .flat:hover { background: @surface_alt; }
.zde-app .danger { background: @danger; color: @base; font-weight: 800; padding: 5px 14px; }
.zde-app .danger:hover { filter: brightness(1.07); }
/* Icon-only square buttons */
.zde-app .icon-btn, .zde-app button.image-button {
  min-width: 28px; min-height: 28px; padding: 0;
}
.zde-app .toolbar-btn { padding: 4px 8px; min-height: 28px; }
.zde-app .toolbar-btn image { -gtk-icon-size: 16px; }

/* ---- Entries / spin / dropdown / scales ---- */
.zde-app entry, .zde-app .entry, .zde-app spinbutton, .zde-app dropdown > button {
  background: alpha(@base, .55);
  border: 1px solid @border;
  border-radius: 8px;
  padding: 3px 9px;
  min-height: 28px;
  font-size: 9pt;
  color: @text;
  transition: border-color 150ms ease, box-shadow 150ms ease;
}
.zde-app entry:focus, .zde-app .entry:focus { border-color: @accent; box-shadow: 0 0 0 2px alpha(@accent, .16); }
.zde-app dropdown > button { padding: 2px 8px; }
.zde-app scale trough { min-height: 4px; }
.zde-app scale highlight { min-height: 4px; }
.zde-app scale slider { min-width: 14px; min-height: 14px; }

/* ---- Lists / rows ---- */
.zde-app list, .zde-app list row { background: transparent; color: @text; }
.zde-app list row { border-radius: 8px; margin: 0 2px; padding: 2px 4px; transition: background-color 120ms ease; }
.zde-app list row:hover, .zde-app list row:selected { background: @surface_alt; }
.zde-app .compact-list row { min-height: 28px; padding: 3px 8px; }
.zde-app .menu-btn-row { padding: 6px 11px; border-radius: 8px; font-weight: 650; min-height: 28px; }
.zde-app .menu-btn-row:hover { background: @surface_alt; }
.zde-app .sidebar-row { padding: 7px 10px; border-radius: 8px; font-weight: 650; }
.zde-app .sidebar-row.active { background: alpha(@accent, .16); color: @accent; }
.zde-app .popover-list { padding: 5px; }

/* ---- Tab strips and notebooks ---- */
.zde-app .tabstrip { background: @mantle; border: 1px solid @border; border-radius: 9px; padding: 2px; }
.zde-app .tabbtn {
  background: transparent; border: 1px solid transparent; border-radius: 7px;
  padding: 2px 8px; min-height: 26px; font-weight: 700; color: @subtext; font-size: 9.5pt;
}
.zde-app .tabbtn:hover { background: @surface_alt; color: @text; }
.zde-app .tabbtn.active { background: @solid_surface; color: @text; border-color: @border; box-shadow: 0 1px 4px alpha(@shadow, .22); }
.zde-app .tabbtn .tab-dot { min-width: 6px; min-height: 6px; border-radius: 999px; background: @accent; }
.zde-app notebook > header { background: transparent; border: none; }
.zde-app notebook tab { padding: 4px 12px; min-height: 26px; border-radius: 8px 8px 0 0; font-weight: 750; font-size: 8.5pt; color: @subtext; }
.zde-app notebook tab:checked { background: @solid_surface; color: @text; border: 1px solid @border; border-bottom: none; }

/* ---- Segmented control ---- */
.zde-app .seg { background: @mantle; border: 1px solid @border; border-radius: 9px; padding: 2px; }
.zde-app .seg button { background: transparent; border-radius: 7px; padding: 3px 12px; min-height: 24px; font-weight: 750; color: @subtext; }
.zde-app .seg button.active { background: linear-gradient(135deg, @accent, @accent_strong); color: @accent_fg; }

/* ---- Find bar / preferences / status ---- */
.zde-app .findbar { background: @solid_surface; border: 1px solid @border; border-radius: 10px; padding: 6px 9px; box-shadow: 0 6px 18px alpha(@shadow, .28); }
.zde-app .pref-row { padding: 7px 2px; border-bottom: 1px solid alpha(@border, .5); }
.zde-app .pref-row:last-child { border-bottom: none; }
.zde-app .statusbar { color: @subtext; font-size: 9pt; padding: 2px 4px; }
.zde-app .count-badge { background: alpha(@accent, .18); color: @accent; border-radius: 999px; padding: 0 8px; font-size: 8.5pt; font-weight: 850; }
.zde-app .chip { background: alpha(@accent, .15); color: @accent; border-radius: 999px; padding: 1px 9px; font-weight: 800; font-size: 8.5pt; }
.zde-app .ok { color: @success; font-weight: 800; }
.zde-app .warn { color: @warning; font-weight: 800; }
.zde-app .bad { color: @danger; font-weight: 800; }
.zde-app .kbd { font-family: "JetBrains Mono", "DejaVu Sans Mono", monospace; font-weight: 700; background: @surface_alt; border: 1px solid @border; border-bottom-width: 2px; border-radius: 5px; padding: 0 5px; font-size: 8.5pt; }

/* ---- Scrollbars ---- */
.zde-app scrollbar { background: transparent; }
.zde-app scrollbar slider { min-width: 8px; min-height: 8px; border-radius: 999px; background: alpha(@subtext, .4); }
.zde-app scrollbar slider:hover { background: alpha(@subtext, .7); }

/* ---- Progress bars ---- */
.zde-app .progress-thin { min-height: 5px; border-radius: 999px; }
.zde-app progressbar trough { min-height: 6px; border-radius: 999px; }
.zde-app progressbar progress { border-radius: 999px; }

/* ---- Filmstrip ---- */
.zde-app .filmstrip { background: @mantle; border-top: 1px solid @border; }
.zde-app .film-thumb { border-radius: 7px; border: 2px solid transparent; background: @surface_alt; padding: 1px; }
.zde-app .film-thumb.active { border-color: @accent; box-shadow: 0 0 0 2px alpha(@accent, .22); }

/* ---- Stat tiles ---- */
.zde-app .stat-tile { background: @solid_surface; border: 1px solid @border; border-radius: 12px; padding: 9px 11px; }

/* ---- Calculator (compact keys, still generous enough for touch) ---- */
.zde-app .calc-key { font-size: 14pt; font-weight: 800; min-height: 40px; border-radius: 11px; background: @surface_alt; color: @text; }
.zde-app .calc-key:hover { background: @overlay; }
.zde-app .calc-op { background: alpha(@accent, .18); color: @accent; }
.zde-app .calc-eq { background: linear-gradient(135deg, @accent, @accent_strong); color: @accent_fg; }
.zde-app .calc-screen { background: @mantle; border: 1px solid @border; border-radius: 13px; padding: 10px 14px; font-size: 22pt; font-weight: 800; font-variant-numeric: tabular-nums; }

/* ---- Terminal: 34px chrome, edge-to-edge workspace ---- */
.zde-app .term-chrome { min-height: 34px; }
.zde-app .term-tabstrip { background: @mantle; border-radius: 8px; padding: 1px; min-height: 30px; }
.zde-app .term-tab { padding: 1px 7px; min-height: 26px; border-radius: 6px; font-size: 9.5pt; }
.zde-app .term-console { background: #0b0e17; border-radius: 10px; }
.zde-app .term-pane frame { border-radius: 10px; }
.zde-app .pane-separator { background: transparent; min-width: 4px; min-height: 4px; }

/* ---- Misc ---- */
.zde-app .dim-label { color: @subtext; }
.zde-app separator { background: alpha(@border, .6); }
.zde-app .title-actions > * { margin-left: 2px; }
"""


# --------------------------------------------------------------------------- #
# Shared per-application preferences (~/.config/zde/<app>.json)
# --------------------------------------------------------------------------- #
def app_settings_path(app: str) -> Path:
    return config_dir() / "zde" / f"{app}.json"


def load_app_settings(app: str, defaults: dict | None = None) -> dict:
    """Load an app's JSON preferences merged over `defaults` (never raises)."""
    data: dict = dict(defaults or {})
    try:
        raw = json.loads(app_settings_path(app).read_text("utf-8"))
        if isinstance(raw, dict):
            for key, value in raw.items():
                data[key] = value
    except (OSError, ValueError):
        pass
    return data


def save_app_settings(app: str, data: dict) -> bool:
    """Persist an app's preferences atomically. Returns True on success."""
    path = app_settings_path(app)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), "utf-8")
        os.replace(tmp, path)
        return True
    except OSError:
        return False


# --------------------------------------------------------------------------- #
# Small widget/UX helpers shared by every pro app
# --------------------------------------------------------------------------- #
def icon_button(icon_name: str, tooltip: str = "", style: str = "ghost") -> Gtk.Button:
    """A square-ish button showing a theme symbolic icon (no emoji anywhere)."""
    btn = Gtk.Button()
    img = Gtk.Image.new_from_icon_name(icon_name)
    img.set_pixel_size(16)
    btn.set_child(img)
    btn.add_css_class("icon-btn")
    if style:
        btn.add_css_class(style)
    if tooltip:
        btn.set_tooltip_text(tooltip)
    btn.set_focus_on_click(False)
    return btn


def text_icon_button(text: str, icon_name: str = "", tooltip: str = "", style: str = "ghost") -> Gtk.Button:
    """Button with an optional leading symbolic icon plus a text label."""
    btn = Gtk.Button()
    box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
    if icon_name:
        img = Gtk.Image.new_from_icon_name(icon_name)
        img.set_pixel_size(15)
        box.append(img)
    box.append(Gtk.Label(label=text))
    btn.set_child(box)
    if style:
        btn.add_css_class(style)
    if tooltip:
        btn.set_tooltip_text(tooltip)
    btn.set_focus_on_click(False)
    return btn


def parse_accelerator(spec: str):
    """Parse a tiny accelerator syntax ('<Ctrl><Shift>t', 'F3', 'Escape').

    Returns (keyval, modifier_mask) or None. Kept local to avoid GTK version
    differences in Gtk.accelerator_parse return shapes.
    """
    mods = 0
    rest = spec
    tokens = (
        ("<Ctrl>", Gdk.ModifierType.CONTROL_MASK),
        ("<Primary>", Gdk.ModifierType.CONTROL_MASK),
        ("<Shift>", Gdk.ModifierType.SHIFT_MASK),
        ("<Alt>", Gdk.ModifierType.ALT_MASK),
        ("<Super>", Gdk.ModifierType.SUPER_MASK),
        ("<Meta>", Gdk.ModifierType.SUPER_MASK),
    )
    changed = True
    while changed:
        changed = False
        for token, mask in tokens:
            if rest.startswith(token):
                mods |= int(mask)
                rest = rest[len(token):]
                changed = True
    rest = rest.strip()
    if not rest:
        return None
    if len(rest) == 1:
        keyval = Gdk.unicode_to_keyval(ord(rest.lower()))
    else:
        keyval = getattr(Gdk, f"KEY_{rest}", 0)
        if not keyval:
            return None
    return keyval, Gdk.ModifierType(mods)


_ACCEL_IGNORE = int(
    Gdk.ModifierType.LOCK_MASK
    | Gdk.ModifierType.BUTTON1_MASK | Gdk.ModifierType.BUTTON2_MASK
    | Gdk.ModifierType.BUTTON3_MASK | Gdk.ModifierType.BUTTON4_MASK
    | Gdk.ModifierType.BUTTON5_MASK
)


def bind_keys(widget: Gtk.Widget, bindings: list[tuple[str, object]]) -> Gtk.EventControllerKey:
    """Bind (accelerator, callback) pairs on a widget/window.

    Callbacks receive no arguments and should return None/False. Matching is
    layout-independent for letters (keyvals are lower-cased before compare).
    """
    parsed = []
    for spec, cb in bindings:
        got = parse_accelerator(spec)
        if got:
            parsed.append((got[0], got[1], cb))
    controller = Gtk.EventControllerKey()

    def on_pressed(_ctrl, keyval, _keycode, state):
        state_i = int(state) & ~_ACCEL_IGNORE
        if 0x41 <= keyval <= 0x5A:
            keyval = Gdk.keyval_to_lower(keyval)
        for want_key, want_mods, cb in parsed:
            if keyval == want_key and state_i == int(want_mods):
                cb()
                return Gdk.EVENT_STOP
        return Gdk.EVENT_PROPAGATE

    controller.connect("key-pressed", on_pressed)
    widget.add_controller(controller)
    return controller


def confirm_dialog(parent: Gtk.Window, heading: str, body: str,
                    on_yes, yes_label: str = "Delete", destructive: bool = True) -> None:
    """Non-blocking confirmation using Gtk.AlertDialog (GTK 4.10+)."""
    dlg = Gtk.AlertDialog()
    dlg.set_message(heading)
    dlg.set_detail(body)
    dlg.set_buttons(["Cancel", yes_label])
    dlg.set_cancel_button(0)
    dlg.set_modal(True)

    def choose(_d, result):
        try:
            idx = dlg.choose_finish(result)
        except GLib.Error:
            return
        if idx == 1:
            on_yes()

    dlg.choose(parent, None, choose)


def info_dialog(parent: Gtk.Window, heading: str, body: str) -> None:
    dlg = Gtk.AlertDialog()
    dlg.set_message(heading)
    dlg.set_detail(body)
    dlg.set_buttons(["OK"])
    dlg.set_modal(True)
    dlg.show(parent)


def shortcuts_window(parent: Gtk.Window, title: str,
                     groups: list[tuple[str, list[tuple[str, str]]]]) -> Gtk.Window:
    """Build and present a pro keyboard-shortcuts cheat sheet."""
    win = Gtk.Window()
    win.set_title(title)
    win.set_transient_for(parent)
    win.set_modal(True)
    win.set_default_size(520, 560)
    win.add_css_class("zde-app")
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
    box.set_margin_top(18); box.set_margin_bottom(18)
    box.set_margin_start(20); box.set_margin_end(20)
    win.set_child(box)
    head = Gtk.Label(label=title); head.add_css_class("h1"); head.set_xalign(0)
    box.append(head)
    scroll = Gtk.ScrolledWindow(); scroll.set_vexpand(True)
    outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
    scroll.set_child(outer)
    for group_title, rows in groups:
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        card.add_css_class("card")
        gt = Gtk.Label(label=group_title); gt.add_css_class("section-title")
        gt.set_xalign(0); gt.set_margin_bottom(6)
        card.append(gt)
        for keys, desc in rows:
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
            d = Gtk.Label(label=desc); d.set_xalign(0); d.set_hexpand(True)
            k = Gtk.Label(label=keys); k.add_css_class("kbd")
            row.append(d); row.append(k)
            card.append(row)
        outer.append(card)
    box.append(scroll)
    close = Gtk.Button(label="Close"); close.add_css_class("primary")
    close.set_halign(Gtk.Align.END)
    close.connect("clicked", lambda _b: win.close())
    box.append(close)
    win.present()
    return win


def make_preferences_window(parent: Gtk.Window, title: str, content: Gtk.Widget,
                            width: int = 520, height: int = 600) -> Gtk.Window:
    """Wrap a preferences content widget in a consistent modal window."""
    win = Gtk.Window()
    win.set_title(title)
    win.set_transient_for(parent)
    win.set_modal(True)
    win.set_default_size(width, height)
    win.add_css_class("zde-app")
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
    box.set_margin_top(16); box.set_margin_bottom(16)
    box.set_margin_start(18); box.set_margin_end(18)
    head = Gtk.Label(label=title); head.add_css_class("h1"); head.set_xalign(0)
    box.append(head)
    scroll = Gtk.ScrolledWindow(); scroll.set_vexpand(True); scroll.set_child(content)
    box.append(scroll)
    done = Gtk.Button(label="Done"); done.add_css_class("primary")
    done.set_halign(Gtk.Align.END)
    done.connect("clicked", lambda _b: win.close())
    box.append(done)
    win.set_child(box)
    return win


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

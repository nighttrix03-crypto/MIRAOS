"""MiraOS 2.0 system applications.

This module contains five complete applications launched through
``zde_apps.__main__``:

* :func:`build_notes`   -- multi-tab code/notes editor (GtkSourceView 5)
* :func:`build_calc`    -- standard / scientific / programmer calculator
* :func:`build_monitor` -- live system monitor (processes, resources, fs, services)
* :func:`build_drivers` -- hardware and driver manager
* :func:`build_cleaner` -- disk cleaner with a systemd user schedule

All system data is read from ``/proc`` and standard library facilities.
Blocking work (process walks, package managers, systemctl, directory scans)
runs on worker threads and reports back through ``GLib.idle_add``.

The module is import-safe: importing it never creates a window.  In
particular :func:`auto_clean` is safe to invoke from a headless systemd user
service.
"""

from __future__ import annotations

import json
import math
import os
import pwd
import re
import shutil
import subprocess
import sys
import threading
import time
from collections import deque
from datetime import date, datetime
from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
gi.require_version("GtkSource", "5")

from gi.repository import Gdk, Gio, GLib, Gtk, GtkSource, Pango  # noqa: E402

from .common import (  # noqa: E402
    bind_keys,
    blood_metrics,
    confirm_dialog,
    get_i18n,
    icon_button,
    info_dialog,
    load_app_settings,
    make_preferences_window,
    run_foot,
    save_app_settings,
    shortcuts_window,
    text_icon_button,
)

# --------------------------------------------------------------------------- #
# Paths and constants
# --------------------------------------------------------------------------- #

DATA_DIR = Path.home() / ".local" / "share" / "zde"
NOTES_DIR = DATA_DIR / "notes"
LOGS_DIR = DATA_DIR / "logs"
CONFIG_DIR = Path.home() / ".config" / "systemd" / "user"

CLK_TCK = os.sysconf("SC_CLK_TCK") or 100

# Translation helper used by module-level (non-builder) logic.  Builders bind
# their own local ``_ = get_i18n().tr`` as required by the app convention.
def _t(text: str) -> str:
    return get_i18n().tr(text)


# --------------------------------------------------------------------------- #
# Generic helpers
# --------------------------------------------------------------------------- #

def human_size(num) -> str:
    """Return a compact human readable size (B/KB/MB/GB/TB)."""
    try:
        value = float(num)
    except (TypeError, ValueError):
        return "--"
    if value < 0 or math.isnan(value) or math.isinf(value):
        return "--"
    units = ("B", "KB", "MB", "GB", "TB", "PB")
    idx = 0
    while value >= 1024.0 and idx < len(units) - 1:
        value /= 1024.0
        idx += 1
    if idx == 0:
        return f"{int(value)} B"
    return f"{value:.1f} {units[idx]}"


def run_capture(argv: list[str], timeout: float = 5.0) -> tuple[int, str, str]:
    """Run a command capturing output, never raising.

    Returns ``(returncode, stdout, stderr)``; ``returncode`` is -1 when the
    binary is missing or the call times out.
    """
    try:
        proc = subprocess.run(
            argv, capture_output=True, text=True, timeout=timeout, check=False
        )
        return proc.returncode, proc.stdout or "", proc.stderr or ""
    except (OSError, subprocess.SubprocessError):
        return -1, "", ""


def atomic_write_text(path: Path, text: str) -> None:
    """Write text atomically (same-directory temp file + rename)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, path)


def read_text_lossy(path: Path) -> str:
    try:
        return path.read_bytes().decode("utf-8", errors="replace")
    except OSError:
        return ""


_OS_RELEASE_CACHE: dict | None = None


def os_release() -> dict:
    """Parse ``/etc/os-release`` once (never raises)."""
    global _OS_RELEASE_CACHE
    if _OS_RELEASE_CACHE is not None:
        return _OS_RELEASE_CACHE
    data: dict = {}
    try:
        for line in Path("/etc/os-release").read_text("utf-8").splitlines():
            if "=" not in line:
                continue
            key, _, value = line.partition("=")
            data[key.strip()] = value.strip().strip('"')
    except OSError:
        pass
    _OS_RELEASE_CACHE = data
    return data


def detect_package_manager() -> str | None:
    """Detect the preferred supported package manager."""
    for pm in ("dnf", "pacman", "apt-get", "zypper"):
        if shutil.which(pm):
            return pm
    ident = os_release().get("ID", "") + " " + os_release().get("ID_LIKE", "")
    if "fedora" in ident or "rhel" in ident or "centos" in ident:
        return "dnf"
    if "arch" in ident:
        return "pacman"
    if "debian" in ident or "ubuntu" in ident:
        return "apt-get"
    if "suse" in ident:
        return "zypper"
    return None


def package_install_command(pm: str, packages: list[str]) -> str | None:
    """Build the exact terminal command used to install packages."""
    if not packages:
        return None
    quoted = " ".join(shlex_quote(p) for p in packages)
    if pm == "dnf":
        return f"sudo dnf install -y {quoted}"
    if pm == "pacman":
        return f"sudo pacman -S --needed --noconfirm {quoted}"
    if pm == "apt-get":
        return f"sudo apt-get update && sudo apt-get install -y {quoted}"
    if pm == "zypper":
        return f"sudo zypper --non-interactive install -y {quoted}"
    return None


def shlex_quote(value: str) -> str:
    """Minimal shell quoting without importing shlex at module scope need."""
    import shlex

    return shlex.quote(value)


def copy_to_clipboard(text: str) -> bool:
    """Copy text to the default Gdk clipboard (False when unavailable)."""
    try:
        display = Gdk.Display.get_default()
        if display is None:
            return False
        clipboard = display.get_clipboard()
        if clipboard is None:
            return False
        clipboard.set(text)
        return True
    except (GLib.Error, AttributeError, TypeError):
        return False


def open_path_externally(path: Path) -> bool:
    """Open a file/folder with xdg-open in a detached process."""
    try:
        subprocess.Popen(
            ["xdg-open", str(path)],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
        return True
    except OSError:
        return False


# --------------------------------------------------------------------------- #
# Small shared widget factories
# --------------------------------------------------------------------------- #

def make_card(spacing: int = 10) -> Gtk.Box:
    card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=spacing)
    card.add_css_class("card")
    return card


def section_title(text: str) -> Gtk.Label:
    label = Gtk.Label(label=text)
    label.add_css_class("section-title")
    label.set_xalign(0.0)
    return label


def dim_label(text: str = "") -> Gtk.Label:
    label = Gtk.Label(label=text)
    label.add_css_class("dim-label")
    label.set_xalign(0.0)
    label.set_wrap(True)
    return label


def stat_tile(title: str) -> tuple[Gtk.Box, Gtk.Label, Gtk.Label]:
    """A dashboard tile: uppercase caption, big value, optional sub-line."""
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
    box.add_css_class("stat-tile")
    box.set_hexpand(True)
    caption = Gtk.Label(label=title)
    caption.add_css_class("stat-label")
    caption.set_xalign(0.0)
    value = Gtk.Label(label="--")
    value.add_css_class("stat-value")
    value.set_xalign(0.0)
    value.set_ellipsize(Pango.EllipsizeMode.END)
    sub = Gtk.Label(label="")
    sub.add_css_class("dim-label")
    sub.set_xalign(0.0)
    sub.set_ellipsize(Pango.EllipsizeMode.END)
    box.append(caption)
    box.append(value)
    box.append(sub)
    return box, value, sub


def make_segmented(
    options: list[tuple[str, str]],
    active: str,
    on_change,
) -> tuple[Gtk.Box, object]:
    """Build a segmented control.

    Returns the container and a ``set_active(key, notify=False)`` callable.
    """
    box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=2)
    box.add_css_class("seg")
    buttons: dict[str, Gtk.Button] = {}

    def set_active(key: str, notify: bool = False) -> None:
        for item_key, btn in buttons.items():
            if item_key == key:
                btn.add_css_class("active")
            else:
                btn.remove_css_class("active")
        if notify:
            on_change(key)

    for key, label in options:
        btn = Gtk.Button(label=label)
        btn.set_focus_on_click(False)
        btn.connect("clicked", lambda _b, k=key: set_active(k, True))
        buttons[key] = btn
        box.append(btn)
    set_active(active)
    return box, set_active


def clear_container(widget: Gtk.Widget) -> None:
    """Remove every child of a Box/ListBox-like container."""
    child = widget.get_first_child()
    while child is not None:
        nxt = child.get_next_sibling()
        widget.remove(child)
        child = nxt


def new_icon_button(icon: str, tooltip: str, clicked, *, size: int = 17) -> Gtk.Button:
    btn = icon_button(icon, tooltip, "ghost")
    image = btn.get_child()
    if isinstance(image, Gtk.Image):
        image.set_pixel_size(size)
    btn.connect("clicked", clicked)
    return btn


def graph_grid(cr, width: int, height: int, pad: int = 10, rows: int = 4) -> tuple[int, int, int, int]:
    """Paint a translucent grid and return the plot rectangle (x,y,w,h)."""
    x0, y0 = pad, pad
    iw = max(10, width - pad * 2)
    ih = max(10, height - pad * 2)
    cr.set_source_rgba(1.0, 1.0, 1.0, 0.07)
    cr.set_line_width(1.0)
    for i in range(rows + 1):
        y = y0 + ih * i / rows
        cr.move_to(x0, y)
        cr.line_to(x0 + iw, y)
        cr.stroke()
    return x0, y0, iw, ih


def plot_line(
    cr,
    data,
    rgb: tuple[float, float, float],
    x: int,
    y: int,
    w: int,
    h: int,
    y_max: float,
    *,
    fill: bool = False,
    line_width: float = 2.0,
) -> None:
    """Plot one samples sequence inside the given rectangle."""
    if not data or y_max <= 0:
        return
    values = list(data)
    n = len(values)
    if n == 1:
        values = [values[0], values[0]]
        n = 2
    cr.set_line_width(line_width)
    cr.set_source_rgb(*rgb)

    def point(i: int) -> tuple[float, float]:
        px = x + w * i / (n - 1)
        frac = max(0.0, min(1.0, float(values[i]) / y_max))
        py = y + h * (1.0 - frac)
        return px, py

    px, py = point(0)
    cr.move_to(px, py)
    for i in range(1, n):
        px, py = point(i)
        cr.line_to(px, py)
    if fill:
        cr.save()
        cr.line_to(x + w, y + h)
        cr.line_to(x, y + h)
        cr.close_path()
        cr.set_source_rgba(rgb[0], rgb[1], rgb[2], 0.14)
        cr.fill_preserve()
        cr.restore()
        cr.set_source_rgb(*rgb)
        cr.stroke()
    else:
        cr.stroke()


# =========================================================================== #
# APP 1 -- NOTES & CODE EDITOR
# =========================================================================== #

NOTES_DEFAULTS: dict = {
    "font_family": "Monospace",
    "font_size": 12,
    "tab_width": 4,
    "auto_save": True,
    "word_wrap": True,
    "line_numbers": True,
    "highlight": True,
    "last_files": [],
    "active": 0,
}

FONT_FAMILIES = (
    "Monospace",
    "JetBrains Mono",
    "Fira Code",
    "Cascadia Code",
    "Source Code Pro",
    "DejaVu Sans Mono",
)

NOTES_FILTERS = (
    (_t("Markdown"), ("*.md", "*.markdown")),
    (_t("Text"), ("*.txt",)),
    (_t("Python"), ("*.py", "*.pyi")),
    (_t("Rust"), ("*.rs",)),
    (_t("Shell"), ("*.sh", "*.bash")),
    (_t("HTML"), ("*.html", "*.htm")),
    (_t("JSON"), ("*.json",)),
)


def _pick_source_scheme() -> GtkSource.StyleScheme | None:
    manager = GtkSource.StyleSchemeManager.get_default()
    if manager is None:
        return None
    ids = manager.get_scheme_ids() or []
    for wanted in ("Adwaita-dark", "oblivion", "cobalt", "classic", "kate-dark"):
        if wanted in ids:
            scheme = manager.get_scheme(wanted)
            if scheme is not None:
                return scheme
    for sid in ids:
        if "dark" in sid.lower():
            scheme = manager.get_scheme(sid)
            if scheme is not None:
                return scheme
    return None


def _migrate_legacy_notes() -> None:
    """One-time import of the old single-file notes into the notes directory."""
    try:
        NOTES_DIR.mkdir(parents=True, exist_ok=True)
        has_files = any(p.is_file() for p in NOTES_DIR.rglob("*"))
        legacy = DATA_DIR / "notes.md"
        if not has_files and legacy.is_file():
            shutil.copyfile(legacy, NOTES_DIR / "welcome.md")
    except OSError:
        pass


class NotesApp:
    """State and widgets for the multi-tab code editor."""

    def __init__(self, win: Gtk.ApplicationWindow) -> None:
        self.win = win
        self._ = get_i18n().tr
        self.prefs = load_app_settings("notes", NOTES_DEFAULTS)
        # Defensive type normalization for hand-edited JSON.
        self.prefs["font_size"] = self._clamp_int(self.prefs.get("font_size"), 8, 28, 12)
        self.prefs["tab_width"] = self._clamp_int(self.prefs.get("tab_width"), 2, 8, 4)
        if self.prefs["tab_width"] not in (2, 4, 8):
            self.prefs["tab_width"] = 4
        for key in ("auto_save", "word_wrap", "line_numbers", "highlight"):
            self.prefs[key] = bool(self.prefs.get(key, True))
        if not isinstance(self.prefs.get("last_files"), list):
            self.prefs["last_files"] = []

        self.tabs: list[dict] = []
        self.page_tab: dict[Gtk.Widget, dict] = {}
        self.untitled_count = 0
        self.alive = True
        self.find_text = ""
        self.replace_text = ""
        self.match_case = False
        self.font_provider: Gtk.CssProvider | None = None
        self.scheme = _pick_source_scheme()

        win.set_default_size(980, 680)
        self._build_ui()
        self._apply_font_css()
        self._restore_session()
        win.connect("close-request", self._on_close)

    # ------------------------------ utilities ------------------------------ #
    @staticmethod
    def _clamp_int(value, lo: int, hi: int, default: int) -> int:
        try:
            out = int(value)
        except (TypeError, ValueError):
            return default
        return max(lo, min(hi, out))

    def _save_prefs(self) -> None:
        self.prefs["last_files"] = [
            str(tab["path"]) for tab in self.tabs if tab.get("path") is not None
        ]
        try:
            self.prefs["active"] = max(0, self.notebook.get_current_page())
        except (AttributeError, GLib.Error):
            self.prefs["active"] = 0
        save_app_settings("notes", self.prefs)

    # ------------------------------- UI build ------------------------------ #
    def _build_ui(self) -> None:
        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        root.set_margin_top(12)
        root.set_margin_bottom(10)
        root.set_margin_start(12)
        root.set_margin_end(12)
        self.win.set_child(root)

        toolbar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=5)
        root.append(toolbar)

        def tbtn(text: str, icon: str, tip: str, cb) -> Gtk.Button:
            b = text_icon_button(text, icon, tip, "ghost")
            b.connect("clicked", cb)
            return b

        toolbar.append(tbtn(self._("New"), "document-new-symbolic",
                            self._("New tab (Ctrl+N)"), lambda _b: self.new_tab()))
        toolbar.append(tbtn(self._("Open"), "document-open-symbolic",
                            self._("Open file (Ctrl+O)"), self.on_open_clicked))
        toolbar.append(tbtn(self._("Save"), "document-save-symbolic",
                            self._("Save (Ctrl+S)"), lambda _b: self.save_current(False)))
        toolbar.append(tbtn(self._("Save As"), "document-save-as-symbolic",
                            self._("Save As (Ctrl+Shift+S)"),
                            lambda _b: self.save_current(True)))

        toolbar.append(Gtk.Separator(orientation=Gtk.Orientation.VERTICAL))
        self.find_toggle = text_icon_button(
            self._("Find"), "edit-find-symbolic",
            self._("Find and replace (Ctrl+F / Ctrl+H)"), "ghost")
        self.find_toggle.connect("clicked", lambda _b: self.open_find(False))
        toolbar.append(self.find_toggle)
        toolbar.append(Gtk.Separator(orientation=Gtk.Orientation.VERTICAL))

        self.word_count = Gtk.Label(label="")
        self.word_count.add_css_class("muted")
        self.word_count.set_xalign(1.0)
        self.word_count.set_hexpand(True)
        toolbar.append(self.word_count)

        pref_btn = icon_button("preferences-system-symbolic",
                               self._("Preferences"), "ghost")
        pref_btn.connect("clicked", self.open_preferences)
        toolbar.append(pref_btn)
        help_btn = icon_button("dialog-information-symbolic",
                               self._("Keyboard shortcuts"), "ghost")
        help_btn.connect("clicked", self.open_shortcuts)
        toolbar.append(help_btn)

        # Find / replace revealer.
        self.find_revealer = Gtk.Revealer()
        self.find_revealer.set_transition_type(Gtk.RevealerTransitionType.SLIDE_DOWN)
        root.append(self.find_revealer)
        find_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        find_box.add_css_class("findbar")
        self.find_revealer.set_child(find_box)

        row1 = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        find_box.append(row1)
        self.find_entry = Gtk.SearchEntry()
        self.find_entry.set_placeholder_text(self._("Find in document..."))
        self.find_entry.set_hexpand(True)
        self.find_entry.connect("search-changed", self._on_find_changed)
        self.find_entry.connect("stop-search", lambda _e: self.set_find_visible(False))
        row1.append(self.find_entry)

        self.case_check = Gtk.CheckButton(label=self._("Match case"))
        self.case_check.connect("toggled", self._on_find_changed)
        row1.append(self.case_check)

        self.prev_btn = icon_button("go-up-symbolic", self._("Previous match (Shift+F3)"), "ghost")
        self.prev_btn.connect("clicked", lambda _b: self.find_step(False))
        row1.append(self.prev_btn)
        self.next_btn = icon_button("go-down-symbolic", self._("Next match (F3)"), "ghost")
        self.next_btn.connect("clicked", lambda _b: self.find_step(True))
        row1.append(self.next_btn)
        close_find = icon_button("window-close-symbolic", self._("Close find bar (Esc)"), "ghost")
        close_find.connect("clicked", lambda _b: self.set_find_visible(False))
        row1.append(close_find)

        row2 = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        find_box.append(row2)
        self.replace_entry = Gtk.Entry()
        self.replace_entry.set_placeholder_text(self._("Replace with..."))
        self.replace_entry.set_hexpand(True)
        row2.append(self.replace_entry)
        self.replace_btn = text_icon_button(self._("Replace"), "edit-find-replace-symbolic",
                                            self._("Replace current match"), "ghost")
        self.replace_btn.connect("clicked", self.replace_one)
        row2.append(self.replace_btn)
        self.replace_all_btn = text_icon_button(self._("Replace All"), "edit-find-replace-symbolic",
                                                self._("Replace every match"), "ghost")
        self.replace_all_btn.connect("clicked", self.replace_all)
        row2.append(self.replace_all_btn)
        self.match_label = Gtk.Label(label="")
        self.match_label.add_css_class("muted")
        self.match_label.set_size_request(110, -1)
        row2.append(self.match_label)
        self.replace_row = row2

        # Notebook.
        self.notebook = Gtk.Notebook()
        self.notebook.set_scrollable(True)
        self.notebook.set_show_border(False)
        self.notebook.set_vexpand(True)
        self.notebook.connect("switch-page", self._on_switch_page)
        root.append(self.notebook)

        # Status bar.
        statusbar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=14)
        statusbar.add_css_class("card")
        statusbar.set_margin_top(2)
        statusbar.set_margin_bottom(0)
        root.append(statusbar)
        self.pos_label = Gtk.Label(label=self._("Ln 1, Col 1"))
        self.pos_label.add_css_class("mono")
        self.sel_label = Gtk.Label(label="")
        self.sel_label.add_css_class("muted")
        self.count_label = Gtk.Label(label="")
        self.count_label.add_css_class("muted")
        self.lang_label = Gtk.Label(label="")
        self.lang_label.add_css_class("chip")
        self.save_label = Gtk.Label(label="")
        self.save_label.add_css_class("muted")
        for w in (self.pos_label, self.sel_label, self.count_label, self.lang_label):
            statusbar.append(w)
        spacer = Gtk.Label()
        spacer.set_hexpand(True)
        statusbar.append(spacer)
        statusbar.append(self.save_label)

        self._bind_shortcuts()

    def _bind_shortcuts(self) -> None:
        bind_keys(self.win, [
            ("<Ctrl>n", lambda: self.new_tab()),
            ("<Ctrl>o", lambda: self.on_open_clicked(None)),
            ("<Ctrl>s", lambda: self.save_current(False)),
            ("<Ctrl><Shift>s", lambda: self.save_current(True)),
            ("<Ctrl>w", self.close_current),
            ("<Ctrl>f", lambda: self.open_find(False)),
            ("<Ctrl>h", lambda: self.open_find(True)),
            ("F3", lambda: self.find_step(True)),
            ("<Ctrl>g", lambda: self.find_step(True)),
            ("<Shift>F3", lambda: self.find_step(False)),
            ("Escape", lambda: self.set_find_visible(False)),
        ])
        # Escape must also work while focus lives inside the entries.
        bind_keys(self.find_entry, [("Escape", lambda: self.set_find_visible(False))])
        bind_keys(self.replace_entry, [("Escape", lambda: self.set_find_visible(False))])

    # ----------------------------- Fonts / CSS ----------------------------- #
    def _apply_font_css(self) -> None:
        family = str(self.prefs.get("font_family", "Monospace"))
        size = self._clamp_int(self.prefs.get("font_size"), 8, 28, 12)
        if family == "Monospace":
            family_stack = "Monospace"
        else:
            family_stack = f"'{family}', Monospace"
        # Pango point sizes convert to CSS pixels at the standard 96 DPI base.
        px = max(8, int(round(size * 96.0 / 72.0)))
        css = (
            ".mira-notes-view { font-family: " + family_stack + "; "
            f"font-size: {px}px; }}"
        ).encode("utf-8")
        try:
            if self.font_provider is None:
                self.font_provider = Gtk.CssProvider()
                display = Gdk.Display.get_default()
                if display is not None:
                    Gtk.StyleContext.add_provider_for_display(
                        display, self.font_provider,
                        Gtk.STYLE_PROVIDER_PRIORITY_USER)
            self.font_provider.load_from_data(css)
        except GLib.Error:
            pass
        for tab in self.tabs:
            try:
                tab["view"].queue_draw()
            except (AttributeError, GLib.Error):
                pass

    def _apply_view_prefs(self, tab: dict) -> None:
        view: GtkSource.View = tab["view"]
        buf: GtkSource.Buffer = tab["buffer"]
        view.set_tab_width(int(self.prefs["tab_width"]))
        view.set_show_line_numbers(bool(self.prefs["line_numbers"]))
        view.set_wrap_mode(
            Gtk.WrapMode.WORD_CHAR if self.prefs["word_wrap"] else Gtk.WrapMode.NONE
        )
        buf.set_highlight_syntax(bool(self.prefs["highlight"]))
        if self.scheme is not None:
            buf.set_style_scheme(self.scheme)

    # ------------------------------- Tabs ---------------------------------- #
    def _make_tab_label(self, tab: dict) -> Gtk.Widget:
        box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=7)
        title = Gtk.Label(label=tab["title"])
        title.set_xalign(0.0)
        title.set_max_width_chars(20)
        title.set_ellipsize(Pango.EllipsizeMode.MIDDLE)
        box.append(title)
        dot = Gtk.Box()
        dot.set_size_request(7, 7)
        dot.add_css_class("tab-dot")
        dot.set_valign(Gtk.Align.CENTER)
        dot.set_visible(False)
        box.append(dot)
        close = Gtk.Button()
        close.set_focus_on_click(False)
        close.add_css_class("flat")
        close.set_tooltip_text(self._("Close tab (Ctrl+W)"))
        img = Gtk.Image.new_from_icon_name("window-close-symbolic")
        img.set_pixel_size(12)
        close.set_child(img)
        close.connect("clicked", lambda _b: self.request_close_tab(tab))
        box.append(close)
        tab["title_label"] = title
        tab["dot"] = dot
        return box

    def new_tab(self, path: Path | None = None, content: str | None = None,
                select: bool = True) -> dict:
        if path is not None:
            title = path.name
        else:
            self.untitled_count += 1
            title = self._("Untitled-{0}").format(self.untitled_count)

        buf = GtkSource.Buffer()
        view = GtkSource.View.new_with_buffer(buf)
        view.add_css_class("mira-notes-view")
        view.set_monospace(True)
        view.set_highlight_current_line(True)
        view.set_auto_indent(True)
        view.set_insert_spaces_instead_of_tabs(True)
        view.set_left_margin(6)
        view.set_right_margin(6)
        view.set_top_margin(4)
        view.set_bottom_margin(4)

        initial = content if content is not None else ""
        if path is not None and content is None:
            initial = read_text_lossy(path)
        if initial:
            buf.set_text(initial, -1)

        tab: dict = {
            "path": path,
            "title": title,
            "buffer": buf,
            "view": view,
            "search_ctx": None,
            "search_settings": None,
            "save_id": 0,
            "saved_at": "",
            "save_kind": "",
            "title_label": None,
            "dot": None,
        }

        language = self._language_for(path)
        if language is not None:
            buf.set_language(language)
        self._apply_view_prefs(tab)
        buf.set_modified(False)

        buf.connect("changed", lambda _b, t=tab: self._on_buffer_changed(t))
        buf.connect("notify::cursor-position",
                    lambda _b, _p, t=tab: self._update_status(t))

        scroll = Gtk.ScrolledWindow()
        scroll.set_child(view)
        scroll.set_vexpand(True)
        scroll.set_hexpand(True)

        label = self._make_tab_label(tab)
        page_num = self.notebook.append_page(scroll, label)
        self.notebook.set_tab_reorderable(scroll, True)
        self.tabs.append(tab)
        self.page_tab[scroll] = tab
        if select:
            self.notebook.set_current_page(page_num)
            view.grab_focus()
        self._update_tab_indicator(tab)
        self._update_status(tab)
        self._update_word_count(tab)
        return tab

    @staticmethod
    def _language_for(path: Path | None) -> GtkSource.Language | None:
        manager = GtkSource.LanguageManager.get_default()
        if manager is None:
            return None
        try:
            if path is not None:
                lang = manager.guess_language(path.name, None)
                if lang is not None:
                    return lang
            return manager.guess_language(None, "text/plain")
        except GLib.Error:
            return None

    @staticmethod
    def _selection(buf: Gtk.TextBuffer):
        """Return (start, end) for the selection, or None.

        GTK4 GI returns an empty tuple without a selection and a plain
        ``(start, end)`` pair with one.
        """
        try:
            bounds = buf.get_selection_bounds()
        except GLib.Error:
            return None
        if not bounds:
            return None
        if len(bounds) == 2:
            return bounds[0], bounds[1]
        if len(bounds) >= 3 and bounds[0]:
            return bounds[1], bounds[2]
        return None

    def _current_tab(self) -> dict | None:
        page_num = self.notebook.get_current_page()
        if page_num < 0:
            return None
        page = self.notebook.get_nth_page(page_num)
        if page is None:
            return None
        return self.page_tab.get(page)

    def _select_tab(self, tab: dict) -> None:
        for page, candidate in self.page_tab.items():
            if candidate is tab:
                idx = self.notebook.page_num(page)
                if idx >= 0:
                    self.notebook.set_current_page(idx)
                return

    def _update_tab_indicator(self, tab: dict) -> None:
        modified = bool(tab["buffer"].get_modified())
        if tab.get("dot") is not None:
            tab["dot"].set_visible(modified)
        if tab.get("title_label") is not None:
            name = tab["path"].name if tab.get("path") is not None else tab["title"]
            tab["title_label"].set_text(name)
            tab["title_label"].set_tooltip_text(str(tab["path"]) if tab.get("path") else name)

    def _on_switch_page(self, _nb, _page, _num) -> None:
        tab = self._current_tab()
        if tab is not None:
            self._sync_find_to_tab(tab)
            self._update_status(tab)
            self._update_word_count(tab)

    def _on_buffer_changed(self, tab: dict) -> None:
        self._update_tab_indicator(tab)
        self._update_word_count(tab)
        self._update_status(tab)
        self._schedule_autosave(tab)
        # Live refresh of find highlights/results for the active tab.
        if tab is self._current_tab() and self.find_revealer.get_reveal_child():
            self._refresh_search_count()

    def close_current(self) -> None:
        tab = self._current_tab()
        if tab is not None:
            self.request_close_tab(tab)

    def request_close_tab(self, tab: dict) -> None:
        if tab["buffer"].get_modified():
            dialog = Gtk.AlertDialog()
            dialog.set_message(self._("Save changes to '{0}'?").format(tab["title"]))
            dialog.set_detail(self._("Your changes will be lost if you discard them."))
            dialog.set_buttons([self._("Cancel"), self._("Discard"), self._("Save")])
            dialog.set_cancel_button(0)
            dialog.set_modal(True)

            def choose(dlg, result):
                try:
                    idx = dlg.choose_finish(result)
                except GLib.Error:
                    return
                if idx == 1:
                    self.close_tab(tab)
                elif idx == 2:
                    self.save_tab(tab, then_close=True)

            dialog.choose(self.win, None, choose)
        else:
            self.close_tab(tab)

    def close_tab(self, tab: dict) -> None:
        if tab.get("save_id"):
            try:
                GLib.source_remove(tab["save_id"])
            except GLib.Error:
                pass
            tab["save_id"] = 0
        page = None
        for candidate_page, candidate in list(self.page_tab.items()):
            if candidate is tab:
                page = candidate_page
                del self.page_tab[candidate_page]
                break
        if tab in self.tabs:
            self.tabs.remove(tab)
        if page is not None:
            idx = self.notebook.page_num(page)
            if idx >= 0:
                self.notebook.remove_page(idx)
        self._save_prefs()
        # Always leave at least one editable tab.
        if not self.tabs:
            self.new_tab(content=self._WELCOME_TEXT)
        else:
            current = self._current_tab()
            if current is not None:
                self._sync_find_to_tab(current)
                self._update_status(current)
                self._update_word_count(current)

    _WELCOME_TEXT = "# MiraOS Notes\n\nStart typing...\n"

    # --------------------------- Open / Save ------------------------------- #
    def on_open_clicked(self, _button) -> None:
        dialog = Gtk.FileDialog()
        dialog.set_title(self._("Open File"))
        try:
            dialog.set_initial_folder(Gio.File.new_for_path(str(NOTES_DIR)))
        except (GLib.Error, TypeError):
            pass

        def opened(dlg, result):
            try:
                gfile = dlg.open_finish(result)
            except GLib.Error:
                return
            if gfile is None:
                return
            path_text = gfile.get_path()
            if not path_text:
                return
            self.open_path(Path(path_text))

        try:
            dialog.open(self.win, None, opened)
        except GLib.Error:
            info_dialog(self.win, self._("Cannot open file dialog"), "")

    def open_path(self, path: Path) -> dict | None:
        try:
            path = path.expanduser()
            if not path.is_file():
                info_dialog(self.win, self._("File not found"), str(path))
                return None
            resolved = path.resolve()
        except OSError as exc:
            info_dialog(self.win, self._("Cannot open file"), str(exc))
            return None
        for tab in self.tabs:
            if tab.get("path") is not None:
                try:
                    if tab["path"].resolve() == resolved:
                        self._select_tab(tab)
                        return tab
                except OSError:
                    continue
        try:
            tab = self.new_tab(path=path)
        except (OSError, UnicodeError) as exc:
            info_dialog(self.win, self._("Cannot read file"), str(exc))
            return None
        self._save_prefs()
        return tab

    def save_current(self, save_as: bool) -> None:
        tab = self._current_tab()
        if tab is not None:
            self.save_tab(tab, save_as=save_as, then_close=False)

    def save_tab(self, tab: dict, save_as: bool = False, then_close: bool = False) -> None:
        if tab.get("path") is None or save_as:
            self._save_as_dialog(tab, then_close)
        else:
            self._write_tab(tab, tab["path"], then_close, manual=True)

    def _save_as_dialog(self, tab: dict, then_close: bool) -> None:
        dialog = Gtk.FileDialog()
        dialog.set_title(self._("Save As"))
        try:
            dialog.set_initial_folder(Gio.File.new_for_path(str(NOTES_DIR)))
        except (GLib.Error, TypeError):
            pass
        store = Gio.ListStore.new(Gtk.FileFilter)
        for name, patterns in NOTES_FILTERS:
            filt = Gtk.FileFilter()
            filt.set_name(name)
            for pattern in patterns:
                filt.add_pattern(pattern)
            store.append(filt)
        all_filter = Gtk.FileFilter()
        all_filter.set_name(self._("All files"))
        all_filter.add_pattern("*")
        store.append(all_filter)
        dialog.set_filters(store)
        dialog.set_default_filter(store.get_item(0))
        suggested = tab["path"].name if tab.get("path") else tab["title"] + ".md"
        try:
            dialog.set_initial_name(suggested)
        except GLib.Error:
            pass

        def saved(dlg, result):
            try:
                gfile = dlg.save_finish(result)
            except GLib.Error:
                return
            if gfile is None:
                return
            path_text = gfile.get_path()
            if not path_text:
                return
            path = Path(path_text)
            if path.suffix == "":
                path = path.with_suffix(".md")
            self._write_tab(tab, path, then_close, manual=True)

        try:
            dialog.save(self.win, None, saved)
        except GLib.Error:
            info_dialog(self.win, self._("Cannot open save dialog"), "")

    def _write_tab(self, tab: dict, path: Path, then_close: bool,
                   manual: bool, autosave: bool = False) -> bool:
        buf = tab["buffer"]
        start, end = buf.get_bounds()
        text = buf.get_text(start, end, True)
        try:
            atomic_write_text(path, text)
        except OSError as exc:
            self.save_label.set_text(self._("Save failed: {0}").format(exc.strerror or exc))
            if manual:
                info_dialog(self.win, self._("Could not save file"), str(exc))
            return False
        tab["path"] = path
        tab["title"] = path.name
        tab["saved_at"] = datetime.now().strftime("%H:%M")
        tab["save_kind"] = "saved" if manual else "auto"
        buf.set_modified(False)
        language = self._language_for(path)
        if language is not None:
            buf.set_language(language)
        self._update_tab_indicator(tab)
        self._update_status(tab)
        self._save_prefs()
        if then_close:
            self.close_tab(tab)
        return True

    # ----------------------------- Auto-save ------------------------------- #
    def _schedule_autosave(self, tab: dict) -> None:
        if tab.get("save_id"):
            try:
                GLib.source_remove(tab["save_id"])
            except GLib.Error:
                pass
            tab["save_id"] = 0
        if not self.prefs.get("auto_save", True) or tab.get("path") is None:
            return
        tab["save_id"] = GLib.timeout_add(1500, self._autosave_tick, tab)

    def _autosave_tick(self, tab: dict) -> bool:
        tab["save_id"] = 0
        if not self.alive:
            return False
        if tab.get("path") is not None and tab["buffer"].get_modified():
            self.save_label.set_text(self._("Autosaving..."))
            ok = self._write_tab(tab, tab["path"], False, manual=False, autosave=True)
            if ok:
                tab["save_kind"] = "auto"
                self.save_label.set_text(
                    self._("Autosaved {0}").format(tab.get("saved_at", "")))
        return False

    # ----------------------------- Status bar ------------------------------ #
    def _update_word_count(self, tab: dict | None) -> None:
        if tab is None:
            self.word_count.set_text("")
            return
        buf = tab["buffer"]
        start, end = buf.get_bounds()
        text = buf.get_text(start, end, True)
        words = len(text.split())
        self.word_count.set_text(
            self._("{0} words  |  {1} chars").format(words, len(text)))

    def _update_status(self, tab: dict | None) -> None:
        if tab is None:
            self.pos_label.set_text(self._("Ln 1, Col 1"))
            self.sel_label.set_text("")
            self.count_label.set_text("")
            self.lang_label.set_text("")
            self.save_label.set_text("")
            return
        buf = tab["buffer"]
        insert = buf.get_insert()
        it = buf.get_iter_at_mark(insert)
        line = it.get_line() + 1
        col = it.get_line_offset() + 1
        self.pos_label.set_text(self._("Ln {0}, Col {1}").format(line, col))

        sel_chars = 0
        selection = self._selection(buf)
        if selection is not None:
            s_it, e_it = selection
            sel_chars = abs(e_it.get_offset() - s_it.get_offset())
        self.sel_label.set_text(
            self._("{0} selected").format(sel_chars) if sel_chars else "")

        start, end = buf.get_bounds()
        text = buf.get_text(start, end, True)
        words = len(text.split())
        self.count_label.set_text(
            self._("{0} words, {1} chars").format(words, len(text)))

        lang = buf.get_language()
        self.lang_label.set_text(lang.get_name() if lang is not None else self._("Plain Text"))

        if tab["buffer"].get_modified():
            self.save_label.set_text(self._("Unsaved changes"))
            self.save_label.remove_css_class("ok")
            self.save_label.add_css_class("warn")
        else:
            self.save_label.remove_css_class("warn")
            self.save_label.add_css_class("ok")
            if tab.get("saved_at"):
                prefix = self._("Autosaved") if tab.get("save_kind") == "auto" else self._("Saved")
                self.save_label.set_text(f"{prefix} {tab['saved_at']}")
            else:
                self.save_label.set_text(self._("No changes"))

    # ------------------------------ Search --------------------------------- #
    def set_find_visible(self, visible: bool) -> None:
        self.find_revealer.set_reveal_child(visible)
        if visible:
            tab = self._current_tab()
            if tab is not None:
                self._sync_find_to_tab(tab)
            self.find_entry.grab_focus()
            self.find_entry.select_region(0, -1)
        else:
            tab = self._current_tab()
            if tab is not None and tab.get("search_ctx") is not None:
                try:
                    tab["search_ctx"].set_highlight(False)
                except GLib.Error:
                    pass
            self.match_label.set_text("")

    def open_find(self, replace: bool) -> None:
        self.set_find_visible(True)
        self.replace_row.set_visible(replace)
        if replace:
            self.replace_entry.grab_focus()

    def _ensure_search(self, tab: dict) -> GtkSource.SearchContext:
        if tab.get("search_ctx") is None:
            settings = GtkSource.SearchSettings()
            settings.set_wrap_around(True)
            ctx = GtkSource.SearchContext.new(tab["buffer"], settings)
            ctx.set_highlight(True)
            tab["search_settings"] = settings
            tab["search_ctx"] = ctx
        return tab["search_ctx"]

    def _sync_find_to_tab(self, tab: dict) -> None:
        if not self.find_revealer.get_reveal_child():
            return
        ctx = self._ensure_search(tab)
        settings = tab["search_settings"]
        text = self.find_entry.get_text()
        settings.set_search_text(text if text else None)
        settings.set_case_sensitive(self.case_check.get_active())
        settings.set_wrap_around(True)
        try:
            ctx.set_highlight(True)
        except GLib.Error:
            pass
        self._refresh_search_count()

    def _on_find_changed(self, *_args) -> None:
        tab = self._current_tab()
        if tab is None or not self.find_revealer.get_reveal_child():
            return
        self.find_text = self.find_entry.get_text()
        self.match_case = self.case_check.get_active()
        ctx = self._ensure_search(tab)
        settings = tab["search_settings"]
        settings.set_search_text(self.find_text if self.find_text else None)
        settings.set_case_sensitive(self.match_case)
        self._refresh_search_count()

    def _refresh_search_count(self) -> None:
        tab = self._current_tab()
        if tab is None or not self.find_text:
            self.match_label.set_text("")
            return
        ctx = self._ensure_search(tab)
        buf = tab["buffer"]
        count = 0
        try:
            it = buf.get_start_iter()
            last_start = -1
            # SearchSettings wrap-around is on, so stop as soon as the matches
            # cycle back to (or before) the first match we already counted.
            while count < 100000:
                result = ctx.forward(it)
                if not result[0]:
                    break
                match_start = result[1]
                start_offset = match_start.get_offset()
                if start_offset <= last_start:
                    break
                last_start = start_offset
                count += 1
                it = result[2]
        except GLib.Error:
            count = 0
        if count == 0:
            self.match_label.set_text(self._("No matches"))
            self.match_label.add_css_class("bad")
        else:
            self.match_label.remove_css_class("bad")
            self.match_label.set_text(self._("{0} matches").format(count))

    def find_step(self, forward: bool) -> None:
        tab = self._current_tab()
        if tab is None or not self.find_text:
            return
        ctx = self._ensure_search(tab)
        self._on_find_changed()
        buf = tab["buffer"]
        try:
            cursor = buf.get_iter_at_mark(buf.get_insert())
            if forward:
                result = ctx.forward(cursor)
            else:
                result = ctx.backward(cursor)
        except GLib.Error:
            return
        # GTK4 GI returns (ok, match_start, match_end, wrapped).
        if result and result[0]:
            start_it, end_it = result[1], result[2]
            buf.select_range(start_it, end_it)
            tab["view"].scroll_to_iter(start_it, 0.2, True, 0.5, 0.5)
            self._update_status(tab)

    def replace_one(self, _button) -> None:
        tab = self._current_tab()
        if tab is None or not self.find_text:
            return
        ctx = self._ensure_search(tab)
        buf = tab["buffer"]
        self.replace_text = self.replace_entry.get_text()
        try:
            replaced = False
            selection = self._selection(buf)
            if selection is not None:
                start_it, end_it = selection
                replaced = ctx.replace(start_it, end_it, self.replace_text, -1)
            if not replaced:
                self.find_step(True)
                selection = self._selection(buf)
                if selection is not None:
                    start_it, end_it = selection
                    ctx.replace(start_it, end_it, self.replace_text, -1)
        except GLib.Error:
            return
        self._refresh_search_count()
        self._update_status(tab)

    def replace_all(self, _button) -> None:
        tab = self._current_tab()
        if tab is None or not self.find_text:
            return
        ctx = self._ensure_search(tab)
        self.replace_text = self.replace_entry.get_text()
        try:
            count = ctx.replace_all(self.replace_text, -1)
        except GLib.Error:
            count = 0
        self.match_label.set_text(self._("Replaced {0}").format(count))
        self._update_status(tab)

    # --------------------------- Preferences ------------------------------- #
    def open_preferences(self, _button) -> None:
        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)

        def row() -> tuple[Gtk.Box, Gtk.Box]:
            r = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
            r.add_css_class("pref-row")
            label = Gtk.Label(label="")
            label.set_xalign(0.0)
            label.set_hexpand(True)
            r.append(label)
            content.append(r)
            return r, label

        r, label = row()
        label.set_text(self._("Font family"))
        family_dd = Gtk.DropDown.new_from_strings(list(FONT_FAMILIES))
        try:
            family_idx = FONT_FAMILIES.index(self.prefs["font_family"])
        except ValueError:
            family_idx = 0
        family_dd.set_selected(family_idx)
        family_dd.connect("notify::selected",
                          lambda d, _p: self._set_pref(
                              "font_family", FONT_FAMILIES[d.get_selected()]))
        r.append(family_dd)

        r, label = row()
        label.set_text(self._("Font size"))
        size_spin = Gtk.SpinButton.new_with_range(8, 28, 1)
        size_spin.set_value(float(self.prefs["font_size"]))
        size_spin.connect("value-changed",
                          lambda s: self._set_pref("font_size", int(s.get_value())))
        r.append(size_spin)

        r, label = row()
        label.set_text(self._("Tab width (spaces)"))
        tab_dd = Gtk.DropDown.new_from_strings(["2", "4", "8"])
        tab_dd.set_selected(["2", "4", "8"].index(str(self.prefs["tab_width"])))
        tab_dd.connect("notify::selected",
                       lambda d, _p: self._set_pref(
                           "tab_width", int(["2", "4", "8"][d.get_selected()])))
        r.append(tab_dd)

        for key, text in (
            ("auto_save", self._("Auto-save modified files (1.5 s)")),
            ("word_wrap", self._("Wrap long lines")),
            ("line_numbers", self._("Show line numbers")),
            ("highlight", self._("Syntax highlighting")),
        ):
            r, label = row()
            label.set_text(text)
            switch = Gtk.Switch()
            switch.set_active(bool(self.prefs[key]))
            switch.set_valign(Gtk.Align.CENTER)
            switch.connect("notify::active",
                           lambda s, _p, k=key: self._set_pref(k, s.get_active()))
            r.append(switch)

        r = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        r.add_css_class("pref-row")
        content.append(r)
        open_folder = text_icon_button(self._("Open Notes Folder"), "folder-symbolic",
                                       self._("Open the notes directory"), "ghost")
        open_folder.connect("clicked", lambda _b: self._open_notes_folder())
        r.append(open_folder)
        reset_btn = text_icon_button(self._("Reset defaults"), "edit-clear-symbolic",
                                     self._("Restore editor defaults"), "ghost")
        reset_btn.connect("clicked", lambda _b: self.reset_preferences())
        r.append(reset_btn)

        window = make_preferences_window(
            self.win, self._("Notes Preferences"), content, 580, 560)
        window.present()

    def _set_pref(self, key: str, value) -> None:
        self.prefs[key] = value
        if key in ("font_family", "font_size"):
            self._apply_font_css()
        if key in ("tab_width", "word_wrap", "line_numbers", "highlight"):
            for tab in self.tabs:
                self._apply_view_prefs(tab)
        self._save_prefs()

    def reset_preferences(self) -> None:
        preserved_files = list(self.prefs.get("last_files", []))
        preserved_active = self.prefs.get("active", 0)
        self.prefs = dict(NOTES_DEFAULTS)
        self.prefs["last_files"] = preserved_files
        self.prefs["active"] = preserved_active
        self._apply_font_css()
        for tab in self.tabs:
            self._apply_view_prefs(tab)
        self._save_prefs()
        info_dialog(self.win, self._("Preferences reset"),
                    self._("Editor appearance and behaviour returned to defaults."))

    def _open_notes_folder(self) -> None:
        try:
            NOTES_DIR.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass
        if not open_path_externally(NOTES_DIR):
            info_dialog(self.win, self._("Cannot open folder"), str(NOTES_DIR))

    def open_shortcuts(self, _button) -> None:
        shortcuts_window(self.win, self._("Notes & Code Editor Shortcuts"), [
            (self._("Tabs and files"), [
                ("Ctrl+N", self._("New tab")),
                ("Ctrl+O", self._("Open file")),
                ("Ctrl+S", self._("Save")),
                ("Ctrl+Shift+S", self._("Save As")),
                ("Ctrl+W", self._("Close tab")),
            ]),
            (self._("Editing"), [
                ("Ctrl+F", self._("Find")),
                ("Ctrl+H", self._("Find and replace")),
                ("F3 / Ctrl+G", self._("Next match")),
                ("Shift+F3", self._("Previous match")),
                ("Esc", self._("Close find bar")),
            ]),
        ])

    # ------------------------------ Session -------------------------------- #
    def _restore_session(self) -> None:
        restored = 0
        for item in self.prefs.get("last_files", []):
            try:
                path = Path(item)
            except (TypeError, ValueError):
                continue
            if path.is_file():
                self.new_tab(path=path, select=False)
                restored += 1
            if restored >= 12:
                break
        if not self.tabs:
            welcome = NOTES_DIR / "welcome.md"
            if welcome.is_file():
                self.new_tab(path=welcome)
            else:
                self.new_tab(content=self._WELCOME_TEXT)
        try:
            active = int(self.prefs.get("active", 0))
        except (TypeError, ValueError):
            active = 0
        active = max(0, min(active, self.notebook.get_n_pages() - 1))
        self.notebook.set_current_page(active)
        tab = self._current_tab()
        if tab is not None:
            self._update_status(tab)
            self._update_word_count(tab)

    def _on_close(self, _win) -> bool:
        self.alive = False
        try:
            self._save_prefs()
        except (OSError, ValueError):
            pass
        return False


def build_notes(win: Gtk.ApplicationWindow, _app) -> None:
    """Build the MiraOS Notes & Code Editor."""
    _migrate_legacy_notes()
    NotesApp(win)


# =========================================================================== #
# APP 2 -- CALCULATOR (safe recursive-descent evaluator, no eval/exec)
# =========================================================================== #

CALC_DEFAULTS: dict = {
    "mode": "standard",
    "angle": "deg",
    "history": [],
    "memory": 0.0,
}

_CALC_FUNCS = {
    "sin": 1, "cos": 1, "tan": 1,
    "asin": 1, "acos": 1, "atan": 1,
    "sqrt": 1, "ln": 1, "log": 1, "abs": 1, "exp": 1,
}
_CALC_CONSTS = {"pi": math.pi, "e": math.e}


class CalcError(Exception):
    """Raised for any tokenizing / parsing / domain problem."""


def _calc_tokenize(text: str) -> list[tuple[str, object]]:
    """Tokenize calculator input.

    Tokens are ``(kind, value)`` with kind in num/name/op/lparen/rparen/comma.
    """
    tokens: list[tuple[str, object]] = []
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch.isspace():
            i += 1
            continue
        # Numbers, including 0x/0o/0b integer literals.
        if ch.isdigit() or (ch == "." and i + 1 < n and text[i + 1].isdigit()):
            if ch == "0" and i + 1 < n and text[i + 1] in "xXoObB":
                base_char = text[i + 1].lower()
                j = i + 2
                valid = "0123456789abcdef" if base_char == "x" else (
                    "01234567" if base_char == "o" else "01")
                while j < n and text[j].lower() in valid:
                    j += 1
                if j == i + 2:
                    raise CalcError("bad literal")
                try:
                    value = int(text[i:j], 0)
                except ValueError as exc:
                    raise CalcError("bad literal") from exc
                tokens.append(("num", value))
                i = j
                continue
            j = i
            while j < n and (text[j].isdigit() or text[j] == "."):
                j += 1
            if j < n and text[j] in "eE":
                k = j + 1
                if k < n and text[k] in "+-":
                    k += 1
                if k < n and text[k].isdigit():
                    j = k
                    while j < n and (text[j].isdigit() or text[j] == "."):
                        j += 1
            word = text[i:j]
            try:
                value = float(word) if ("." in word or "e" in word.lower()) else int(word)
            except ValueError as exc:
                raise CalcError("bad number") from exc
            tokens.append(("num", value))
            i = j
            continue
        if ch.isalpha() or ch == "_":
            j = i + 1
            while j < n and (text[j].isalnum() or text[j] == "_"):
                j += 1
            tokens.append(("name", text[i:j].lower()))
            i = j
            continue
        if ch == "(":
            tokens.append(("lparen", ch)); i += 1; continue
        if ch == ")":
            tokens.append(("rparen", ch)); i += 1; continue
        if ch == ",":
            tokens.append(("comma", ch)); i += 1; continue
        if ch == "*" and i + 1 < n and text[i + 1] == "*":
            tokens.append(("op", "^")); i += 2; continue
        if ch in "+-*/%^!~":
            tokens.append(("op", ch)); i += 1; continue
        raise CalcError(f"unexpected character {ch!r}")
    return tokens


class _CalcParser:
    """Recursive descent parser implementing the calculator grammar."""

    def __init__(self, tokens: list[tuple[str, object]], angle: str) -> None:
        self.tokens = tokens
        self.pos = 0
        self.angle = angle

    def _peek(self) -> tuple[str, object] | None:
        return self.tokens[self.pos] if self.pos < len(self.tokens) else None

    def _next(self) -> tuple[str, object]:
        if self.pos >= len(self.tokens):
            raise CalcError("unexpected end of expression")
        tok = self.tokens[self.pos]
        self.pos += 1
        return tok

    def parse(self):
        if not self.tokens:
            raise CalcError("empty")
        value = self._expr()
        if self.pos != len(self.tokens):
            raise CalcError("trailing input")
        return value

    def _expr(self):
        value = self._term()
        while True:
            tok = self._peek()
            if tok is not None and tok[0] == "op" and tok[1] in ("+", "-"):
                op = self._next()[1]
                rhs = self._term()
                value = value + rhs if op == "+" else value - rhs
            else:
                return value

    def _term(self):
        value = self._factor()
        while True:
            tok = self._peek()
            if tok is not None and tok[0] == "op" and tok[1] in ("*", "/", "%"):
                op = self._next()[1]
                rhs = self._factor()
                if op == "*":
                    value *= rhs
                elif op == "/":
                    if rhs == 0:
                        raise CalcError("division by zero")
                    value = value / rhs
                else:
                    if rhs == 0:
                        raise CalcError("modulo by zero")
                    value = value % rhs
            else:
                return value

    def _factor(self):
        tok = self._peek()
        if tok is not None and tok[0] == "op" and tok[1] in ("+", "-"):
            op = self._next()[1]
            value = self._factor()
            return value if op == "+" else -value
        return self._power()

    def _power(self):
        value = self._postfix()
        tok = self._peek()
        if tok is not None and tok[0] == "op" and tok[1] == "^":
            self._next()
            exponent = self._factor()  # right associative
            try:
                value = value ** exponent
            except (OverflowError, ValueError) as exc:
                raise CalcError("power error") from exc
        return value

    def _postfix(self):
        value = self._primary()
        while True:
            tok = self._peek()
            if tok is not None and tok[0] == "op" and tok[1] == "!":
                self._next()
                if isinstance(value, float):
                    if not value.is_integer():
                        raise CalcError("factorial of non-integer")
                    value = int(value)
                if value < 0 or value > 1700:
                    raise CalcError("factorial out of range")
                value = math.factorial(value)
            else:
                return value

    def _primary(self):
        tok = self._next()
        kind, value = tok
        if kind == "num":
            return value
        if kind == "lparen":
            result = self._expr()
            closing = self._next()
            if closing[0] != "rparen":
                raise CalcError("missing )")
            return result
        if kind == "name":
            name = str(value)
            if name in _CALC_CONSTS:
                return _CALC_CONSTS[name]
            if name in _CALC_FUNCS:
                opening = self._next()
                if opening[0] != "lparen":
                    raise CalcError("expected (")
                arg = self._expr()
                closing = self._next()
                if closing[0] != "rparen":
                    raise CalcError("missing )")
                return self._apply_func(name, arg)
            raise CalcError(f"unknown name {name}")
        raise CalcError("unexpected token")

    def _apply_func(self, name: str, x):
        try:
            if name in ("sin", "cos", "tan") and self.angle == "deg":
                x = math.radians(x)
            if name == "sin":
                result = math.sin(x)
            elif name == "cos":
                result = math.cos(x)
            elif name == "tan":
                result = math.tan(x)
            elif name == "asin":
                result = math.asin(x)
                if self.angle == "deg":
                    result = math.degrees(result)
            elif name == "acos":
                result = math.acos(x)
                if self.angle == "deg":
                    result = math.degrees(result)
            elif name == "atan":
                result = math.atan(x)
                if self.angle == "deg":
                    result = math.degrees(result)
            elif name == "sqrt":
                if x < 0:
                    raise CalcError("sqrt of negative")
                result = math.sqrt(x)
            elif name == "ln":
                if x <= 0:
                    raise CalcError("ln domain")
                result = math.log(x)
            elif name == "log":
                if x <= 0:
                    raise CalcError("log domain")
                result = math.log10(x)
            elif name == "abs":
                result = abs(x)
            elif name == "exp":
                result = math.exp(x)
            else:  # pragma: no cover - guarded by token names
                raise CalcError("unknown function")
        except ValueError as exc:
            raise CalcError("domain error") from exc
        # Round away tiny floating point noise (sin(pi) etc.).
        if isinstance(result, float) and abs(result) < 1e-12:
            result = 0.0
        return result


def calc_evaluate(text: str, angle: str = "deg"):
    """Evaluate a calculator expression, returning int or float."""
    normalized = (text.replace("×", "*").replace("÷", "/")
                 .replace("−", "-").replace("π", "pi"))
    tokens = _calc_tokenize(normalized)
    return _CalcParser(tokens, angle).parse()


def calc_format(value) -> str:
    """Format a numeric calculator result (integers have no .0)."""
    if isinstance(value, bool):
        return str(int(value))
    if isinstance(value, int):
        if abs(value) > 10 ** 15:
            return format(value, ".10g")
        return str(value)
    if isinstance(value, float):
        if not math.isfinite(value):
            return "Error"
        if abs(value - round(value)) < 1e-9 and abs(value) < 1e15:
            return str(int(round(value)))
        return f"{value:.10g}"
    return str(value)


def calc_pretty(text: str) -> str:
    """Render the internal ASCII expression with display glyphs."""
    out = text.replace("*", "×").replace("/", "÷").replace("-", "−")
    out = out.replace("pi", "π").replace("sqrt(", "√(")
    return out


_MASK64 = (1 << 64) - 1


def _mask64(value: int) -> int:
    return int(value) & _MASK64


class CalculatorApp:
    """Three-mode calculator with history, memory and programmer base views."""

    BASES = (("hex", "HEX", 16), ("dec", "DEC", 10),
             ("oct", "OCT", 8), ("bin", "BIN", 2))

    def __init__(self, win: Gtk.ApplicationWindow) -> None:
        self.win = win
        self._ = get_i18n().tr
        self.prefs = load_app_settings("calc", CALC_DEFAULTS)
        if self.prefs.get("mode") not in ("standard", "scientific", "programmer"):
            self.prefs["mode"] = "standard"
        if self.prefs.get("angle") not in ("deg", "rad"):
            self.prefs["angle"] = "deg"
        if not isinstance(self.prefs.get("history"), list):
            self.prefs["history"] = []
        try:
            self.memory = float(self.prefs.get("memory", 0.0))
        except (TypeError, ValueError):
            self.memory = 0.0

        self.mode = self.prefs["mode"]
        self.angle = self.prefs["angle"]
        self.history: list[dict] = list(self.prefs["history"])[-60:]

        # Standard / scientific state.
        self.expr = ""
        self.just_eq = False
        self.last_preview = "0"

        # Programmer state.
        self.p_base = 16
        self.p_entry = "0"
        self.p_acc: int | None = None
        self.p_op: str | None = None
        self.p_error = False

        self.base_value_labels: dict[str, Gtk.Label] = {}
        self.hex_buttons: list[Gtk.Button] = []
        self.panel_boxes: dict[str, Gtk.Widget] = {}
        self.history_rows: list[dict] = []

        win.set_default_size(420, 640)
        self._build_ui()
        self._bind_keyboard()
        self._render_all()
        win.connect("close-request", self._on_close)

    # ------------------------------ Persistence ---------------------------- #
    def _save(self) -> None:
        self.prefs["mode"] = self.mode
        self.prefs["angle"] = self.angle
        self.prefs["history"] = self.history[-60:]
        self.prefs["memory"] = self.memory
        save_app_settings("calc", self.prefs)

    # -------------------------------- UI ----------------------------------- #
    def _build_ui(self) -> None:
        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        root.set_margin_top(12)
        root.set_margin_bottom(12)
        root.set_margin_start(14)
        root.set_margin_end(14)
        self.win.set_child(root)

        top = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        root.append(top)
        seg, self.mode_set_active = make_segmented(
            [("standard", self._("Standard")),
             ("scientific", self._("Scientific")),
             ("programmer", self._("Programmer"))],
            self.mode, self._switch_mode)
        seg.set_hexpand(True)
        top.append(seg)
        self.history_btn = text_icon_button(
            self._("History"), "document-open-recent-symbolic",
            self._("Show calculation history"), "ghost")
        self.history_btn.connect("clicked", self.toggle_history)
        top.append(self.history_btn)

        # Display card.
        display = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        display.add_css_class("card")
        root.append(display)
        expr_scroll = Gtk.ScrolledWindow()
        expr_scroll.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.NEVER)
        expr_scroll.set_size_request(-1, 24)
        self.expr_label = Gtk.Label(label="")
        self.expr_label.add_css_class("muted")
        self.expr_label.set_xalign(1.0)
        self.expr_label.set_selectable(True)
        expr_scroll.set_child(self.expr_label)
        display.append(expr_scroll)
        self.screen = Gtk.Label(label="0")
        self.screen.add_css_class("calc-screen")
        self.screen.set_xalign(1.0)
        self.screen.set_selectable(True)
        self.screen.set_ellipsize(Pango.EllipsizeMode.START)
        display.append(self.screen)

        # Memory row.
        mem_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        root.append(mem_row)
        self.mem_label = Gtk.Label(label="")
        self.mem_label.add_css_class("chip")
        self.mem_label.set_hexpand(True)
        self.mem_label.set_xalign(0.0)
        mem_row.append(self.mem_label)
        for text, cb in (("MC", self.mem_clear), ("MR", self.mem_recall),
                         ("M+", self.mem_add), ("M-", self.mem_subtract)):
            b = self._small_key(text, "calc-key", cb)
            mem_row.append(b)

        # History revealer.
        self.history_revealer = Gtk.Revealer()
        self.history_revealer.set_reveal_child(False)
        root.append(self.history_revealer)
        hist_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        hist_card.add_css_class("card")
        self.history_revealer.set_child(hist_card)
        hist_head = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        hist_card.append(hist_head)
        ht = Gtk.Label(label=self._("History"))
        ht.add_css_class("section-title")
        ht.set_hexpand(True)
        ht.set_xalign(0.0)
        hist_head.append(ht)
        clear_hist = text_icon_button(self._("Clear"), "edit-clear-symbolic",
                                      self._("Clear all history"), "ghost")
        clear_hist.connect("clicked", self.clear_history)
        hist_head.append(clear_hist)
        hist_scroll = Gtk.ScrolledWindow()
        hist_scroll.set_min_content_height(130)
        hist_scroll.set_max_content_height(210)
        hist_scroll.set_propagate_natural_height(True)
        hist_card.append(hist_scroll)
        self.history_list = Gtk.ListBox()
        self.history_list.add_css_class("popover-list")
        self.history_list.connect("row-activated", self.on_history_activated)
        hist_scroll.set_child(self.history_list)
        self.empty_history = dim_label(self._("No calculations yet."))
        hist_card.append(self.empty_history)

        # Key area (scrollable for short windows).
        keys_scroll = Gtk.ScrolledWindow()
        keys_scroll.set_vexpand(True)
        keys_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        root.append(keys_scroll)
        keys_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        keys_scroll.set_child(keys_box)

        self.panel_boxes["standard"] = self._build_standard_panel(keys_box)
        self.panel_boxes["scientific"] = self._build_scientific_panel(keys_box)
        self.panel_boxes["programmer"] = self._build_programmer_panel(keys_box)

    def _key(self, label: str, css: str, cb, *, icon: bool = False) -> Gtk.Button:
        btn = Gtk.Button()
        if icon:
            btn.set_child(Gtk.Image.new_from_icon_name(label))
        else:
            btn.set_label(label)
        btn.add_css_class("calc-key")
        if css:
            btn.add_css_class(css)
        btn.set_focus_on_click(False)
        btn.set_focusable(False)
        btn.connect("clicked", cb)
        return btn

    def _small_key(self, label: str, css: str, cb) -> Gtk.Button:
        btn = self._key(label, css, cb)
        btn.set_size_request(52, 34)
        return btn

    def _grid(self, rows: int, cols: int) -> Gtk.Grid:
        grid = Gtk.Grid()
        grid.set_row_spacing(7)
        grid.set_column_spacing(7)
        for c in range(cols):
            grid.insert_column(c)
        return grid

    def _place(self, grid: Gtk.Grid, btn: Gtk.Widget, col: int, row: int,
               width: int = 1, height: int = 1) -> None:
        btn.set_hexpand(True)
        btn.set_vexpand(False)
        grid.attach(btn, col, row, width, height)

    def _build_standard_panel(self, parent: Gtk.Box) -> Gtk.Widget:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=7)
        parent.append(box)

        extra = self._grid(1, 5)
        box.append(extra)
        extras = [
            ("√", "sqrt("), ("x²", "^2"), ("1/x", "1/"),
            ("x!", "!"), ("xʸ", "^"),
        ]
        for col, (label, token) in enumerate(extras):
            self._place(extra, self._key(
                label, "calc-op", lambda _b, t=token: self.insert(t)), col, 0)

        grid = self._grid(5, 5)
        box.append(grid)

        def K(label, token=None, css=""):
            return self._key(label, css,
                             lambda _b, t=(token if token is not None else label): self.insert(t))

        self._place(grid, self._key("C", "calc-op", lambda _b: self.clear_all()), 0, 0, 2)
        back = self._key("edit-clear-symbolic", "calc-op",
                         lambda _b: self.backspace(), icon=True)
        back.set_tooltip_text(self._("Backspace"))
        self._place(grid, back, 2, 0)
        self._place(grid, K("%", "%", "calc-op"), 3, 0)
        self._place(grid, K("÷", "/", "calc-op"), 4, 0)

        for col, digit in enumerate(("7", "8", "9")):
            self._place(grid, K(digit), col, 1)
        self._place(grid, K("(", "("), 3, 1)
        self._place(grid, K(")", ")"), 4, 1)

        for col, digit in enumerate(("4", "5", "6")):
            self._place(grid, K(digit), col, 2)
        self._place(grid, K("×", "*", "calc-op"), 3, 2)
        self._place(grid, K("−", "-", "calc-op"), 4, 2)

        for col, digit in enumerate(("1", "2", "3")):
            self._place(grid, K(digit), col, 3)
        self._place(grid, K("+", "+", "calc-op"), 3, 3)
        eq = self._key("=", "calc-eq", lambda _b: self.equals())
        self._place(grid, eq, 4, 3, 1, 2)

        neg = self._key("±", "", lambda _b: self.negate())
        self._place(grid, neg, 0, 4)
        self._place(grid, K("0"), 1, 4, 2)
        self._place(grid, K("."), 3, 4)
        return box

    def _build_scientific_panel(self, parent: Gtk.Box) -> Gtk.Widget:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=7)
        parent.append(box)
        grid = self._grid(4, 5)
        box.append(grid)

        def K(label, token, css="calc-op"):
            return self._key(label, css, lambda _b, t=token: self.insert(t))

        row0 = [("sin", "sin("), ("cos", "cos("), ("tan", "tan("),
                ("π", "pi"), ("e", "e")]
        for col, (label, token) in enumerate(row0):
            self._place(grid, K(label, token), col, 0)
        row1 = [("asin", "asin("), ("acos", "acos("), ("atan", "atan("),
                ("ln", "ln("), ("log", "log(")]
        for col, (label, token) in enumerate(row1):
            self._place(grid, K(label, token), col, 1)
        self._place(grid, K("(", "(", ""), 0, 2)
        self._place(grid, K(")", ")", ""), 1, 2)
        self._place(grid, K("xʸ", "^"), 2, 2)
        self.angle_btn = self._key(
            self._("Degrees") if self.angle == "deg" else self._("Radians"),
            "calc-op", lambda _b: self.toggle_angle())
        self._place(grid, self.angle_btn, 3, 2, 2)
        return box

    def _build_programmer_panel(self, parent: Gtk.Box) -> Gtk.Widget:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        parent.append(box)

        base_seg, self.base_set_active = make_segmented(
            [(key, label) for key, label, _base in self.BASES],
            {16: "hex", 10: "dec", 8: "oct", 2: "bin"}[self.p_base],
            self._switch_base)
        box.append(base_seg)

        rows = Gtk.Grid()
        rows.set_column_spacing(10)
        rows.set_row_spacing(4)
        box.append(rows)
        for i, (key, label, base) in enumerate(self.BASES):
            cap = Gtk.Label(label=label)
            cap.add_css_class("section-title")
            cap.set_xalign(0.0)
            val = Gtk.Label(label="0")
            val.add_css_class("mono")
            val.set_xalign(1.0)
            val.set_selectable(True)
            val.set_hexpand(True)
            val.set_ellipsize(Pango.EllipsizeMode.MIDDLE)
            rows.attach(cap, 0, i, 1, 1)
            rows.attach(val, 1, i, 1, 1)
            self.base_value_labels[key] = val

        hex_row = self._grid(1, 6)
        box.append(hex_row)
        for col, letter in enumerate("ABCDEF"):
            btn = self._key(letter, "calc-op",
                            lambda _b, t=letter: self.prog_digit(t))
            self.hex_buttons.append(btn)
            self._place(hex_row, btn, col, 0)

        bit_row = self._grid(1, 6)
        box.append(bit_row)
        for col, (label, op) in enumerate([
            ("AND", "&"), ("OR", "|"), ("XOR", "^"),
            ("NOT", "~"), ("<<", "<<"), (">>", ">>"),
        ]):
            self._place(bit_row, self._key(
                label, "calc-op", lambda _b, o=op: self.prog_operator(o)), col, 0)

        grid = self._grid(5, 4)
        box.append(grid)
        self._place(grid, self._key("C", "calc-op",
                                    lambda _b: self.prog_clear()), 0, 0)
        self._place(grid, self._key("edit-clear-symbolic", "calc-op",
                                    lambda _b: self.prog_backspace(), icon=True), 1, 0)
        self._place(grid, self._key("%", "calc-op",
                                    lambda _b: self.prog_operator("%")), 2, 0)
        self._place(grid, self._key("÷", "calc-op",
                                    lambda _b: self.prog_operator("/")), 3, 0)
        for col, d in enumerate(("7", "8", "9")):
            self._place(grid, self._key(d, "", lambda _b, t=d: self.prog_digit(t)),
                        col, 1)
        self._place(grid, self._key("×", "calc-op",
                                    lambda _b: self.prog_operator("*")), 3, 1)
        for col, d in enumerate(("4", "5", "6")):
            self._place(grid, self._key(d, "", lambda _b, t=d: self.prog_digit(t)),
                        col, 2)
        self._place(grid, self._key("−", "calc-op",
                                    lambda _b: self.prog_operator("-")), 3, 2)
        for col, d in enumerate(("1", "2", "3")):
            self._place(grid, self._key(d, "", lambda _b, t=d: self.prog_digit(t)),
                        col, 3)
        self._place(grid, self._key("+", "calc-op",
                                    lambda _b: self.prog_operator("+")), 3, 3)
        self._place(grid, self._key("±", "", lambda _b: self.prog_negate()), 0, 4)
        zero = self._key("0", "", lambda _b: self.prog_digit("0"))
        self._place(grid, zero, 1, 4, 2)
        self._place(grid, self._key("=", "calc-eq",
                                    lambda _b: self.prog_equals()), 3, 4)
        return box

    # ------------------------------ Mode / angle --------------------------- #
    def _switch_mode(self, mode: str) -> None:
        self.mode = mode
        for key, panel in self.panel_boxes.items():
            panel.set_visible(key == mode)
        self._render_all()
        self._save()

    def toggle_angle(self) -> None:
        self.angle = "rad" if self.angle == "deg" else "deg"
        if hasattr(self, "angle_btn"):
            self.angle_btn.set_label(
                self._("Degrees") if self.angle == "deg" else self._("Radians"))
        self._render_normal()
        self._save()

    # ------------------------------- Keyboard ------------------------------ #
    def _bind_keyboard(self) -> None:
        controller = Gtk.EventControllerKey()
        controller.connect("key-pressed", self._on_key_pressed)
        self.win.add_controller(controller)

    def _on_key_pressed(self, _ctrl, keyval, _code, state):
        state_i = int(state)
        if state_i & (int(Gdk.ModifierType.CONTROL_MASK)
                      | int(Gdk.ModifierType.ALT_MASK)
                      | int(Gdk.ModifierType.SUPER_MASK)):
            return Gdk.EVENT_PROPAGATE
        focus = self.win.get_focus()
        if isinstance(focus, Gtk.Editable):
            return Gdk.EVENT_PROPAGATE
        if keyval in (Gdk.KEY_Return, Gdk.KEY_KP_Enter, Gdk.KEY_equal):
            if isinstance(focus, Gtk.Button):
                return Gdk.EVENT_PROPAGATE
            if self.mode == "programmer":
                self.prog_equals()
            else:
                self.equals()
            return Gdk.EVENT_STOP
        if keyval == Gdk.KEY_BackSpace:
            if self.mode == "programmer":
                self.prog_backspace()
            else:
                self.backspace()
            return Gdk.EVENT_STOP
        if keyval == Gdk.KEY_Escape:
            if self.mode == "programmer":
                self.prog_clear()
            else:
                self.clear_all()
            return Gdk.EVENT_STOP
        unicode_val = Gdk.keyval_to_unicode(keyval)
        if unicode_val <= 0:
            return Gdk.EVENT_PROPAGATE
        ch = chr(unicode_val)
        allowed = "0123456789.+-*/%^!()"
        if ch in allowed:
            if self.mode == "programmer":
                if ch in "0123456789":
                    self.prog_digit(ch)
                elif ch in "+-*/%&|^":
                    op = {"*": "*", "/": "/", "-": "-", "+": "+",
                          "%": "%", "&": "&", "|": "|", "^": "^"}[ch]
                    self.prog_operator(op)
            else:
                self.insert(ch)
            return Gdk.EVENT_STOP
        if ch in ("\r", "="):
            self.equals()
            return Gdk.EVENT_STOP
        return Gdk.EVENT_PROPAGATE

    # --------------------------- Standard behaviour ------------------------ #
    def insert(self, token: str) -> None:
        if self.just_eq:
            starts_fresh = (
                token[:1].isdigit() or token == "." or token in ("pi", "e")
                or token.endswith("(")
            )
            if starts_fresh:
                self.expr = ""
            self.just_eq = False
        self.expr += token
        self._render_normal()

    def backspace(self) -> None:
        if self.just_eq:
            self.expr = ""
            self.just_eq = False
        else:
            self.expr = self.expr[:-1]
        self._render_normal()

    def clear_all(self) -> None:
        self.expr = ""
        self.just_eq = False
        self.last_preview = "0"
        self._render_normal()

    def negate(self) -> None:
        if not self.expr:
            self.expr = "-"
        elif re.fullmatch(r"-?\d+(?:\.\d+)?", self.expr):
            self.expr = self.expr[1:] if self.expr.startswith("-") else "-" + self.expr
        else:
            self.expr = "-(" + self.expr + ")"
        self._render_normal()

    def equals(self) -> None:
        if not self.expr.strip():
            return
        try:
            value = calc_evaluate(self.expr, self.angle)
            result = calc_format(value)
        except CalcError:
            self.screen.set_label(self._("Error"))
            self.expr_label.set_label(calc_pretty(self.expr) + " =")
            return
        pretty_expr = calc_pretty(self.expr)
        self._add_history(pretty_expr, result, self.mode, result)
        self.expr_label.set_label(pretty_expr + " =")
        self.screen.set_label(result)
        self.expr = result
        self.last_preview = result
        self.just_eq = True
        self._save()

    def _render_normal(self) -> None:
        if not self.expr:
            self.expr_label.set_label("")
            self.screen.set_label("0")
            self.last_preview = "0"
            return
        pretty = calc_pretty(self.expr)
        try:
            value = calc_evaluate(self.expr, self.angle)
            preview = calc_format(value)
            self.last_preview = preview
            self.expr_label.set_label(pretty + "  =  " + preview)
            self.screen.set_label(preview)
        except CalcError:
            # While typing an incomplete expression keep the last good value.
            self.expr_label.set_label(pretty)
            if not self._looks_incomplete():
                self.screen.set_label(self._("Error"))
            else:
                self.screen.set_label(self.last_preview)

    def _looks_incomplete(self) -> bool:
        stripped = self.expr.rstrip()
        if not stripped:
            return True
        if stripped[-1] in "+-*/%^(!":
            return True
        opens = stripped.count("(") - stripped.count(")")
        return opens > 0

    # ------------------------------ Memory --------------------------------- #
    def _current_numeric(self) -> float | int | None:
        if self.mode == "programmer":
            return self._prog_current()
        try:
            return calc_evaluate(self.expr, self.angle) if self.expr else 0
        except CalcError:
            return None

    def mem_clear(self, _b=None) -> None:
        self.memory = 0.0
        self._render_memory()
        self._save()

    def mem_recall(self, _b=None) -> None:
        value = calc_format(self.memory)
        if self.mode == "programmer":
            self.p_entry = self._format_base(_mask64(int(self.memory)), self.p_base)
            self.p_acc = None
            self.p_op = None
            self._render_programmer()
        else:
            self.insert(value)
        self._render_memory()

    def mem_add(self, _b=None, sign: int = 1) -> None:
        value = self._current_numeric()
        if value is None:
            return
        self.memory = float(self.memory) + float(value) * sign
        self._render_memory()
        self._save()

    def mem_subtract(self, _b=None) -> None:
        self.mem_add(sign=-1)

    def _render_memory(self) -> None:
        if abs(self.memory) < 1e-12:
            self.mem_label.set_text("")
        else:
            self.mem_label.set_text("M = " + calc_format(self.memory))

    # ------------------------------ History -------------------------------- #
    def _add_history(self, expr: str, result: str, mode: str, insert: str) -> None:
        self.history.append({
            "expr": expr[:200],
            "result": result[:100],
            "mode": mode,
            "insert": insert[:100],
        })
        self.history = self.history[-60:]
        self._rebuild_history()
        self._save()

    def _rebuild_history(self) -> None:
        clear_container(self.history_list)
        self.history_rows = []
        if not self.history:
            self.empty_history.set_visible(True)
            return
        self.empty_history.set_visible(False)
        for entry in reversed(self.history):
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
            row.set_margin_top(3)
            row.set_margin_bottom(3)
            texts = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
            texts.set_hexpand(True)
            ex = Gtk.Label(label=entry.get("expr", ""))
            ex.add_css_class("muted")
            ex.set_xalign(1.0)
            ex.set_ellipsize(Pango.EllipsizeMode.START)
            res = Gtk.Label(label=entry.get("result", ""))
            res.set_xalign(1.0)
            res.set_ellipsize(Pango.EllipsizeMode.START)
            res.add_css_class("mono")
            texts.append(ex)
            texts.append(res)
            chip = Gtk.Label(label=entry.get("mode", "")[:4].upper())
            chip.add_css_class("chip")
            row.append(chip)
            row.append(texts)
            list_row = Gtk.ListBoxRow()
            list_row.set_child(row)
            self.history_list.append(list_row)
            self.history_rows.append(entry)

    def on_history_activated(self, _listbox, row) -> None:
        index = row.get_index()
        if index < 0 or index >= len(self.history_rows):
            return
        entry = self.history_rows[index]
        insert = entry.get("insert", entry.get("result", ""))
        if self.mode == "programmer":
            try:
                value = int(str(insert), 0)
            except (TypeError, ValueError):
                try:
                    value = int(str(insert))
                except ValueError:
                    return
            self.p_entry = self._format_base(_mask64(value), self.p_base)
            self.p_acc = None
            self.p_op = None
            self.p_error = False
            self._render_programmer()
        else:
            self.expr = str(insert)
            self.just_eq = True
            self._render_normal()

    def clear_history(self, _button) -> None:
        if not self.history:
            return
        confirm_dialog(
            self.win, self._("Clear history?"),
            self._("All {0} saved calculations will be removed.").format(len(self.history)),
            self._do_clear_history,
            yes_label=self._("Clear"), destructive=True)

    def _do_clear_history(self) -> None:
        self.history = []
        self._rebuild_history()
        self._save()

    def toggle_history(self, _button) -> None:
        reveal = not self.history_revealer.get_reveal_child()
        self.history_revealer.set_reveal_child(reveal)
        if reveal:
            self._rebuild_history()

    # ----------------------------- Programmer ------------------------------ #
    @staticmethod
    def _format_base(value: int, base: int) -> str:
        value = _mask64(value)
        if base == 16:
            return format(value, "X")
        if base == 8:
            return format(value, "o")
        if base == 2:
            return format(value, "b")
        return str(value)

    def _parse_entry(self) -> int:
        try:
            return int(self.p_entry, self.p_base) if self.p_entry else 0
        except ValueError:
            return 0

    def _prog_current(self) -> int:
        if self.p_entry not in ("", "0") or self.p_acc is None:
            return self._parse_entry()
        return self.p_acc

    def _switch_base(self, key: str) -> None:
        base = {"hex": 16, "dec": 10, "oct": 8, "bin": 2}[key]
        current = self._prog_current()
        self.p_base = base
        self.p_entry = self._format_base(current, base)
        self._render_programmer()

    def prog_digit(self, digit: str) -> None:
        if self.p_error:
            self.prog_clear()
        allowed = "0123456789ABCDEF"
        if digit.upper() not in allowed or allowed.index(digit.upper()) >= {
            16: 16, 10: 10, 8: 8, 2: 2}[self.p_base]:
            return
        if self.p_entry == "0" or self.p_entry == "":
            self.p_entry = digit.upper()
        else:
            if len(self.p_entry) < 32:
                self.p_entry += digit.upper()
        self._render_programmer()

    def prog_backspace(self) -> None:
        if self.p_error:
            self.prog_clear()
            return
        self.p_entry = self.p_entry[:-1]
        if not self.p_entry:
            self.p_entry = "0"
        self._render_programmer()

    def prog_negate(self) -> None:
        current = self._prog_current()
        self.p_entry = self._format_base(_mask64(-current), self.p_base)
        self._render_programmer()

    def prog_clear(self) -> None:
        self.p_entry = "0"
        self.p_acc = None
        self.p_op = None
        self.p_error = False
        self._render_programmer()

    def _prog_compute(self, a: int, b: int, op: str) -> int:
        if op == "+":
            return _mask64(a + b)
        if op == "-":
            return _mask64(a - b)
        if op == "*":
            return _mask64(a * b)
        if op == "/":
            if b == 0:
                raise CalcError("div0")
            # Operands are non-negative masked integers, so floor division is
            # exact truncation and avoids float precision loss near 2**64.
            return _mask64(a // b)
        if op == "%":
            if b == 0:
                raise CalcError("mod0")
            return _mask64(a % b)
        if op == "&":
            return _mask64(a & b)
        if op == "|":
            return _mask64(a | b)
        if op == "^":
            return _mask64(a ^ b)
        if op == "<<":
            return _mask64(a << (b & 63)) if b < 64 else 0
        if op == ">>":
            return _mask64(a >> (b & 63))
        return b

    def prog_operator(self, op: str) -> None:
        if self.p_error:
            return
        if op == "~":
            current = self._prog_current()
            self.p_entry = self._format_base(_mask64(~current), self.p_base)
            self.p_acc = None
            self.p_op = None
            self._render_programmer()
            return
        current = self._prog_current()
        try:
            if self.p_op is not None and self.p_entry != "":
                self.p_acc = self._prog_compute(
                    self.p_acc if self.p_acc is not None else 0, current, self.p_op)
            else:
                if self.p_acc is None:
                    self.p_acc = current
        except CalcError:
            self.p_error = True
            self.screen.set_label(self._("Error"))
            return
        self.p_op = op
        self.p_entry = ""
        self._render_programmer()

    def prog_equals(self) -> None:
        if self.p_error or self.p_op is None or self.p_acc is None:
            return
        current = self._prog_current()
        try:
            result = self._prog_compute(self.p_acc, current, self.p_op)
        except CalcError:
            self.p_error = True
            self.screen.set_label(self._("Error"))
            return
        expr_text = f"{self._format_base(self.p_acc, 10)} {self.p_op} {self._format_base(current, 10)}"
        result_dec = str(result)
        self._add_history(expr_text, result_dec, "programmer", result_dec)
        self.p_acc = result
        self.p_op = None
        self.p_entry = self._format_base(result, self.p_base)
        self._render_programmer()
        self._save()

    def _render_programmer(self) -> None:
        current = self._prog_current()
        if self.p_error:
            self.screen.set_label(self._("Error"))
        else:
            shown = self.p_entry if self.p_entry else self._format_base(current, self.p_base)
            self.screen.set_label(shown.upper() if self.p_base == 16 else shown)
        if self.p_op is not None and self.p_acc is not None:
            self.expr_label.set_label(
                f"{self._format_base(self.p_acc, 10)} {self.p_op}")
        else:
            self.expr_label.set_label("")
        for key, _label, base in self.BASES:
            self.base_value_labels[key].set_text(self._format_base(current, base))
        hex_enabled = self.p_base == 16
        for btn in self.hex_buttons:
            btn.set_sensitive(hex_enabled)

    def _render_all(self) -> None:
        for key, panel in self.panel_boxes.items():
            panel.set_visible(key == self.mode)
        self._render_memory()
        if self.mode == "programmer":
            self._render_programmer()
        else:
            self._render_normal()
        if hasattr(self, "history_list"):
            self._rebuild_history()

    def _on_close(self, _win) -> bool:
        self._save()
        return False


def build_calc(win: Gtk.ApplicationWindow, _app) -> None:
    """Build the MiraOS Calculator."""
    CalculatorApp(win)


# =========================================================================== #
# APP 3 -- SYSTEM MONITOR
# =========================================================================== #

MONITOR_DEFAULTS: dict = {"interval": 2, "confirm_kill": True}

_VIRTUAL_FS_TYPES = {
    "tmpfs", "devtmpfs", "squashfs", "proc", "sysfs", "devpts", "cgroup",
    "cgroup2", "securityfs", "debugfs", "tracefs", "configfs", "fusectl",
    "pstore", "bpf", "hugetlbfs", "mqueue", "ramfs", "autofs", "binfmt_misc",
    "rpc_pipefs", "nsfs",
}

_WHOLE_DISK_RE = re.compile(r"^(?:sd[a-z]+|vd[a-z]+|xvd[a-z]+|hd[a-z]+|nvme\d+n\d+|mmcblk\d+)$")
_UID_CACHE: dict[int, str] = {}


def _user_for_uid(uid: int) -> str:
    if uid in _UID_CACHE:
        return _UID_CACHE[uid]
    try:
        name = pwd.getpwuid(uid).pw_name
    except KeyError:
        name = str(uid)
    _UID_CACHE[uid] = name
    return name


def _parse_meminfo() -> dict[str, int]:
    info: dict[str, int] = {}
    try:
        for line in Path("/proc/meminfo").read_text().splitlines():
            key, _, rest = line.partition(":")
            parts = rest.strip().split()
            if parts:
                try:
                    info[key] = int(parts[0])  # kB
                except ValueError:
                    continue
    except OSError:
        pass
    return info


def _read_cpu_lines() -> dict[str, list[int]]:
    result: dict[str, list[int]] = {}
    try:
        with open("/proc/stat", "r", encoding="utf-8") as handle:
            for line in handle:
                if not line.startswith("cpu"):
                    break
                parts = line.split()
                try:
                    result[parts[0]] = [int(v) for v in parts[1:]]
                except ValueError:
                    continue
    except OSError:
        pass
    return result


def _read_net_dev() -> dict[str, tuple[int, int]]:
    devices: dict[str, tuple[int, int]] = {}
    try:
        text = Path("/proc/net/dev").read_text()
    except OSError:
        return devices
    for line in text.splitlines():
        if ":" not in line:
            continue
        name, _, rest = line.partition(":")
        name = name.strip()
        if name == "lo":
            continue
        values = rest.split()
        if len(values) >= 9:
            try:
                devices[name] = (int(values[0]), int(values[8]))
            except ValueError:
                continue
    return devices


def _read_diskstats() -> dict[str, tuple[int, int]]:
    disks: dict[str, tuple[int, int]] = {}
    try:
        lines = Path("/proc/diskstats").read_text().splitlines()
    except OSError:
        return disks
    for line in lines:
        parts = line.split()
        if len(parts) < 14:
            continue
        name = parts[2]
        if not _WHOLE_DISK_RE.match(name):
            continue
        try:
            sectors_read = int(parts[5])
            sectors_written = int(parts[9])
        except ValueError:
            continue
        disks[name] = (sectors_read, sectors_written)
    return disks


def _read_temperature() -> float | None:
    metrics = blood_metrics()
    if metrics and metrics.get("temp_x10") is not None:
        try:
            return float(metrics["temp_x10"]) / 10.0
        except (TypeError, ValueError):
            pass
    for zone in sorted(Path("/sys/class/thermal").glob("thermal_zone*")):
        try:
            raw = (zone / "temp").read_text().strip()
            value = float(raw)
            if value > 1000:  # millidegrees
                value /= 1000.0
            return value
        except (OSError, ValueError):
            continue
    return None


def monitor_snapshot(prev: dict) -> dict:
    """Collect one full system snapshot. Blocking: call on a worker thread."""
    now = time.monotonic()
    dt = max(0.05, now - float(prev.get("t", now - 2.0)))

    # ---- CPU aggregate + per core ----
    cpu_lines = _read_cpu_lines()
    agg = cpu_lines.get("cpu", [0] * 10)
    if len(agg) < 5:
        agg = agg + [0] * (10 - len(agg))
    idle = agg[3] + agg[4]
    total = sum(agg)
    prev_idle, prev_total = prev.get("cpu", (idle, total))
    d_idle = idle - prev_idle
    d_total = total - prev_total
    cpu_pct = max(0.0, min(100.0, 100.0 * (1.0 - d_idle / d_total))) if d_total > 0 else 0.0

    cores: list[tuple[int, float]] = []
    new_cores: dict[str, tuple[int, int]] = {}
    prev_cores = prev.get("cores", {})
    for name, nums in cpu_lines.items():
        if name == "cpu" or not name.startswith("cpu"):
            continue
        try:
            idx = int(name[3:])
        except ValueError:
            continue
        c_idle = nums[3] + (nums[4] if len(nums) > 4 else 0)
        c_total = sum(nums)
        old = prev_cores.get(name, (c_idle, c_total))
        di = c_idle - old[0]
        dtot = c_total - old[1]
        pct = max(0.0, min(100.0, 100.0 * (1.0 - di / dtot))) if dtot > 0 else 0.0
        cores.append((idx, pct))
        new_cores[name] = (c_idle, c_total)
    cores.sort(key=lambda item: item[0])

    # ---- Memory / swap / zram ----
    mem = _parse_meminfo()
    mem_total_kb = mem.get("MemTotal", 0)
    mem_avail_kb = mem.get("MemAvailable", mem.get("MemFree", 0))
    mem_used_kb = max(0, mem_total_kb - mem_avail_kb)
    swap_total_kb = mem.get("SwapTotal", 0)
    swap_free_kb = mem.get("SwapFree", 0)
    swap_used_kb = max(0, swap_total_kb - swap_free_kb)
    zram_devices = 0
    zram_used_kb = 0
    try:
        for line in Path("/proc/swaps").read_text().splitlines()[1:]:
            if "zram" in line:
                zram_devices += 1
                cols = line.split()
                if len(cols) >= 4:
                    try:
                        zram_used_kb += int(cols[3])
                    except ValueError:
                        pass
    except OSError:
        pass

    temp = _read_temperature()

    # ---- Processes ----
    prev_procs: dict[int, int] = prev.get("procs", {})
    new_procs: dict[int, int] = {}
    processes: list[dict] = []
    proc_root = Path("/proc")
    for entry in proc_root.iterdir():
        if not entry.name.isdigit():
            continue
        pid = int(entry.name)
        try:
            stat_text = (entry / "stat").read_text()
            rparen = stat_text.rfind(")")
            if rparen < 0:
                continue
            comm = stat_text[stat_text.find("(") + 1:rparen]
            after = stat_text[rparen + 2:].split()
            state = after[0]
            utime = int(after[11])
            stime = int(after[12])
            nice = int(after[16])
            jiffies = utime + stime
            old_j = prev_procs.get(pid)
            cpu = 100.0 * (jiffies - old_j) / CLK_TCK / dt if old_j is not None else 0.0
            cpu = max(0.0, min(100.0, cpu))
            new_procs[pid] = jiffies

            rss_kb = 0
            proc_name = comm or str(pid)
            try:
                status_text = (entry / "status").read_text()
                for sline in status_text.splitlines():
                    if sline.startswith("Name:"):
                        proc_name = sline.split(":", 1)[1].strip() or proc_name
                    elif sline.startswith("VmRSS:"):
                        parts = sline.split()
                        if len(parts) >= 2:
                            rss_kb = int(parts[1])
            except OSError:
                pass
            try:
                uid = entry.stat().st_uid
            except OSError:
                uid = 0
            processes.append({
                "pid": pid,
                "user": _user_for_uid(uid),
                "name": proc_name,
                "cpu": round(cpu, 1),
                "mem_mb": round(rss_kb / 1024.0, 1),
                "state": state,
                "nice": nice,
            })
        except (OSError, ValueError, IndexError, ProcessLookupError):
            continue

    # ---- Network ----
    net_now = _read_net_dev()
    prev_net: dict[str, tuple[int, int]] = prev.get("net", {})
    net_rx_rate = 0.0
    net_tx_rate = 0.0
    net_rx_total = 0
    net_tx_total = 0
    new_net: dict[str, tuple[int, int]] = {}
    for name, (rx, tx) in net_now.items():
        net_rx_total += rx
        net_tx_total += tx
        old = prev_net.get(name)
        if old is not None:
            net_rx_rate += max(0, rx - old[0]) / dt
            net_tx_rate += max(0, tx - old[1]) / dt
        new_net[name] = (rx, tx)

    # ---- Disk ----
    disk_now = _read_diskstats()
    prev_disk: dict[str, tuple[int, int]] = prev.get("disk", {})
    disk_read_rate = 0.0
    disk_write_rate = 0.0
    disk_read_total = 0
    disk_write_total = 0
    new_disk: dict[str, tuple[int, int]] = {}
    for name, (rs, ws) in disk_now.items():
        rb = rs * 512
        wb = ws * 512
        disk_read_total += rb
        disk_write_total += wb
        old = prev_disk.get(name)
        if old is not None:
            disk_read_rate += max(0, (rs - old[0]) * 512) / dt
            disk_write_rate += max(0, (ws - old[1]) * 512) / dt
        new_disk[name] = (rs, ws)

    snap = {
        "cpu_pct": cpu_pct,
        "cores": cores,
        "mem_total": mem_total_kb * 1024,
        "mem_used": mem_used_kb * 1024,
        "swap_total": swap_total_kb * 1024,
        "swap_used": swap_used_kb * 1024,
        "zram_devices": zram_devices,
        "zram_used": zram_used_kb * 1024,
        "temp": temp,
        "processes": processes,
        "net_rx": net_rx_rate,
        "net_tx": net_tx_rate,
        "net_rx_total": net_rx_total,
        "net_tx_total": net_tx_total,
        "disk_read": disk_read_rate,
        "disk_write": disk_write_rate,
        "disk_read_total": disk_read_total,
        "disk_write_total": disk_write_total,
        "_prev": {
            "t": now,
            "cpu": (idle, total),
            "cores": new_cores,
            "procs": new_procs,
            "net": new_net,
            "disk": new_disk,
        },
    }
    return snap


def collect_filesystems(show_virtual: bool) -> list[dict]:
    rows: list[dict] = []
    rc, out, _err = run_capture(["df", "-PT"], timeout=5)
    if rc == 0 and out.strip():
        for line in out.splitlines()[1:]:
            parts = line.split(None, 6)
            if len(parts) < 7:
                continue
            filesystem, ftype, blocks, used, avail, capacity, mount = parts
            try:
                total_b = int(blocks) * 1024
                used_b = int(used) * 1024
                avail_b = int(avail) * 1024
            except ValueError:
                continue
            pct = int(capacity.rstrip("%")) if capacity.endswith("%") else (
                int(round(100 * used_b / total_b)) if total_b else 0)
            rows.append({
                "fs": filesystem, "type": ftype, "mount": mount,
                "total": total_b, "used": used_b, "avail": avail_b,
                "pct": max(0, min(100, pct)),
            })
    else:
        # Fallback: /proc/mounts + statvfs.
        try:
            mounts = Path("/proc/mounts").read_text().splitlines()
        except OSError:
            mounts = []
        for line in mounts:
            parts = line.split()
            if len(parts) < 3:
                continue
            device, mount, ftype = parts[0], parts[1].replace("\\040", " "), parts[2]
            try:
                st = os.statvfs(mount)
                total_b = st.f_blocks * st.f_frsize
                avail_b = st.f_bavail * st.f_frsize
                free_b = st.f_bfree * st.f_frsize
                used_b = total_b - free_b
            except OSError:
                continue
            pct = int(round(100 * used_b / total_b)) if total_b else 0
            rows.append({
                "fs": device, "type": ftype, "mount": mount,
                "total": total_b, "used": used_b, "avail": avail_b,
                "pct": max(0, min(100, pct)),
            })
    if not show_virtual:
        rows = [r for r in rows if r["type"] not in _VIRTUAL_FS_TYPES]
    rows.sort(key=lambda r: r["mount"])
    return rows


def collect_services() -> list[dict]:
    services: list[dict] = []
    rc, out, _err = run_capture(
        ["systemctl", "list-units", "--type=service", "--all",
         "--no-pager", "--output=json"], timeout=8)
    if rc == 0 and out.strip().startswith(("[", "{")):
        try:
            data = json.loads(out)
            if isinstance(data, list):
                for item in data:
                    if not isinstance(item, dict):
                        continue
                    services.append({
                        "unit": str(item.get("unit", "")),
                        "load": str(item.get("load", "")),
                        "active": str(item.get("active", "")),
                        "sub": str(item.get("sub", "")),
                        "description": str(item.get("description", "")),
                    })
        except ValueError:
            services = []
    if not services:
        rc, out, _err = run_capture(
            ["systemctl", "list-units", "--type=service", "--all",
             "--no-pager", "--no-legend", "--plain"], timeout=8)
        if rc == 0:
            for line in out.splitlines():
                parts = line.split(None, 4)
                if len(parts) < 4:
                    continue
                services.append({
                    "unit": parts[0], "load": parts[1], "active": parts[2],
                    "sub": parts[3],
                    "description": parts[4] if len(parts) > 4 else "",
                })
    return services


class MonitorApp:
    """The four-tab system monitor controller."""

    def __init__(self, win: Gtk.ApplicationWindow) -> None:
        self.win = win
        self._ = get_i18n().tr
        prefs = load_app_settings("monitor", MONITOR_DEFAULTS)
        try:
            self.interval = int(prefs.get("interval", 2))
        except (TypeError, ValueError):
            self.interval = 2
        if self.interval not in (1, 2, 5):
            self.interval = 2
        self.confirm_kill = bool(prefs.get("confirm_kill", True))

        self.alive = True
        self.sampling = False
        self.fs_loading = False
        self.services_loading = False
        self.prev: dict = {}
        self.processes: list[dict] = []
        self.filesystems: list[dict] = []
        self.services: list[dict] = []
        self.current_user = _user_for_uid(os.getuid())

        self.cpu_hist: deque = deque([0.0] * 60, maxlen=60)
        self.mem_hist: deque = deque([0.0] * 60, maxlen=60)
        self.rx_hist: deque = deque([0.0] * 60, maxlen=60)
        self.tx_hist: deque = deque([0.0] * 60, maxlen=60)
        self.rd_hist: deque = deque([0.0] * 60, maxlen=60)
        self.wr_hist: deque = deque([0.0] * 60, maxlen=60)
        self.net_max = 1024.0
        self.disk_max = 1024.0
        self.core_bars: list[Gtk.ProgressBar] = []
        self.core_count = -1

        win.set_default_size(900, 660)
        self._build_ui()

        self.main_timer = GLib.timeout_add_seconds(self.interval, self._tick)
        self.fs_timer = GLib.timeout_add_seconds(5, self._fs_tick)
        GLib.idle_add(self.trigger_sample)
        GLib.idle_add(self.refresh_filesystems)
        GLib.idle_add(self.refresh_services)
        win.connect("close-request", self._on_close)

    # ------------------------------- Layout -------------------------------- #
    def _build_ui(self) -> None:
        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        root.set_margin_top(12)
        root.set_margin_bottom(10)
        root.set_margin_start(12)
        root.set_margin_end(12)
        self.win.set_child(root)

        tiles = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        root.append(tiles)
        self.cpu_tile, self.cpu_value, self.cpu_sub = stat_tile(self._("CPU"))
        self.mem_tile, self.mem_value, self.mem_sub = stat_tile(self._("Memory"))
        self.swap_tile, self.swap_value, self.swap_sub = stat_tile(self._("Swap / ZRAM"))
        self.temp_tile, self.temp_value, self.temp_sub = stat_tile(self._("Temperature"))
        for tile in (self.cpu_tile, self.mem_tile, self.swap_tile, self.temp_tile):
            tiles.append(tile)
        pref_btn = icon_button("preferences-system-symbolic",
                               self._("Monitor preferences"), "ghost")
        pref_btn.set_valign(Gtk.Align.CENTER)
        pref_btn.connect("clicked", self.open_preferences)
        tiles.append(pref_btn)

        self.notebook = Gtk.Notebook()
        self.notebook.set_vexpand(True)
        root.append(self.notebook)

        self.notebook.append_page(self._build_processes_tab(), Gtk.Label(label=self._("Processes")))
        self.notebook.append_page(self._build_resources_tab(), Gtk.Label(label=self._("Resources")))
        self.notebook.append_page(self._build_filesystems_tab(), Gtk.Label(label=self._("File Systems")))
        self.notebook.append_page(self._build_services_tab(), Gtk.Label(label=self._("Services")))

    # ---------------------------- Processes tab ---------------------------- #
    def _build_processes_tab(self) -> Gtk.Widget:
        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        outer.set_margin_top(8)

        row1 = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        outer.append(row1)
        self.proc_search = Gtk.SearchEntry()
        self.proc_search.set_placeholder_text(self._("Search name, PID or user..."))
        self.proc_search.set_hexpand(True)
        self.proc_search.connect("search-changed", lambda _e: self.render_processes())
        row1.append(self.proc_search)

        sort_dd = Gtk.DropDown.new_from_strings([
            self._("Sort: CPU"), self._("Sort: Memory"),
            self._("Sort: PID"), self._("Sort: Name")])
        sort_dd.set_selected(0)
        sort_dd.connect("notify::selected", self._on_sort_changed)
        row1.append(sort_dd)

        mine_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        mine = Gtk.Switch()
        mine.set_valign(Gtk.Align.CENTER)
        mine.connect("notify::active", lambda s, _p: self.render_processes())
        self.only_mine_switch = mine
        mine_box.append(mine)
        mine_lbl = Gtk.Label(label=self._("Only my processes"))
        mine_lbl.add_css_class("dim-label")
        mine_box.append(mine_lbl)
        row1.append(mine_box)
        self.proc_count = Gtk.Label(label="")
        self.proc_count.add_css_class("count-badge")
        row1.append(self.proc_count)

        row2 = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        outer.append(row2)
        for text, icon, style, cb in (
            (self._("End"), "media-playback-stop-symbolic", "ghost", self.action_term),
            (self._("Force Kill"), "process-stop-symbolic", "danger", self.action_kill),
            (self._("Stop"), "media-playback-pause-symbolic", "ghost", self.action_stop),
            (self._("Continue"), "media-playback-start-symbolic", "ghost", self.action_continue),
            (self._("Priority"), "preferences-system-symbolic", "ghost", self.action_priority),
        ):
            btn = text_icon_button(text, icon, "", style)
            btn.connect("clicked", cb)
            row2.append(btn)
        row2.append(Gtk.Label(hexpand=True))

        scroll = Gtk.ScrolledWindow()
        scroll.set_vexpand(True)
        scroll.add_css_class("view")
        outer.append(scroll)
        # pid,user,name,cpu,mem,state,nice,cpu_bar,mem_bar,cpu_txt,mem_txt
        self.proc_store = Gtk.ListStore(int, str, str, float, float, str, int,
                                        int, int, str, str)
        self.proc_view = Gtk.TreeView(model=self.proc_store)
        self.proc_view.set_headers_visible(True)
        self.proc_view.set_enable_search(False)
        self._build_process_columns()
        scroll.set_child(self.proc_view)
        self.proc_scroll = scroll
        return outer

    def _build_process_columns(self) -> None:
        def text_col(title, idx, sort_idx, *, mono=False, expand=False):
            rend = Gtk.CellRendererText()
            if mono:
                rend.set_property("family", "Monospace")
            col = Gtk.TreeViewColumn(title, rend, text=idx)
            col.set_sort_column_id(sort_idx)
            col.set_resizable(True)
            if expand:
                col.set_expand(True)
            self.proc_view.append_column(col)
            return col

        text_col(self._("PID"), 0, 0, mono=True)
        text_col(self._("User"), 1, 1)
        text_col(self._("Process"), 2, 2, expand=True)

        cpu_rend = Gtk.CellRendererProgress()
        cpu_col = Gtk.TreeViewColumn(self._("CPU %"), cpu_rend, value=7, text=9)
        cpu_col.set_sort_column_id(3)
        cpu_col.set_resizable(True)
        cpu_col.set_min_width(150)
        self.proc_view.append_column(cpu_col)

        mem_rend = Gtk.CellRendererProgress()
        mem_col = Gtk.TreeViewColumn(self._("Memory"), mem_rend, value=8, text=10)
        mem_col.set_sort_column_id(4)
        mem_col.set_resizable(True)
        mem_col.set_min_width(170)
        self.proc_view.append_column(mem_col)

        text_col(self._("State"), 5, 5, mono=True)
        text_col(self._("Nice"), 6, 6, mono=True)
        self.proc_store.set_sort_column_id(3, Gtk.SortType.DESCENDING)

    def _on_sort_changed(self, dropdown, _param) -> None:
        choice = dropdown.get_selected()
        mapping = {
            0: (3, Gtk.SortType.DESCENDING),
            1: (4, Gtk.SortType.DESCENDING),
            2: (0, Gtk.SortType.ASCENDING),
            3: (2, Gtk.SortType.ASCENDING),
        }
        column, order = mapping.get(choice, (3, Gtk.SortType.DESCENDING))
        self.proc_store.set_sort_column_id(column, order)

    def _selected_pid(self) -> int | None:
        selection = self.proc_view.get_selection()
        model, tree_iter = selection.get_selected()
        if tree_iter is None:
            return None
        try:
            return int(model.get_value(tree_iter, 0))
        except (TypeError, ValueError):
            return None

    def render_processes(self) -> None:
        if not hasattr(self, "proc_store"):
            return
        selected_pid = self._selected_pid()
        query = self.proc_search.get_text().strip().lower() if hasattr(self, "proc_search") else ""
        only_mine = self.only_mine_switch.get_active() if hasattr(self, "only_mine_switch") else False

        mem_total_mb = max(1.0, self.mem_total if hasattr(self, "mem_total") else 1)
        mem_total_mb = mem_total_mb / (1024 * 1024)

        filtered = []
        for proc in self.processes:
            if only_mine and proc["user"] != self.current_user:
                continue
            if query:
                haystack = f"{proc['pid']} {proc['name']} {proc['user']}".lower()
                if query not in haystack:
                    continue
            filtered.append(proc)

        adjustment = self.proc_scroll.get_vadjustment()
        scroll_value = adjustment.get_value()

        self.proc_store.clear()
        for proc in filtered:
            cpu = float(proc["cpu"])
            mem_mb = float(proc["mem_mb"])
            cpu_bar = int(max(0, min(100, cpu)))
            mem_bar = int(max(0, min(100, 100.0 * mem_mb / mem_total_mb)))
            self.proc_store.append([
                proc["pid"], proc["user"], proc["name"], cpu, mem_mb,
                proc["state"], proc["nice"], cpu_bar, mem_bar,
                f"{cpu:.1f}%", f"{mem_mb:.0f} MiB",
            ])

        if selected_pid is not None:
            for row in self.proc_store:
                if int(row[0]) == selected_pid:
                    self.proc_view.get_selection().select_iter(row.iter)
                    break

        self.proc_count.set_text(
            self._("{0} processes").format(len(filtered))
            if not query and not only_mine
            else self._("{0} / {1} processes").format(len(filtered), len(self.processes)))
        GLib.timeout_add(60, lambda: adjustment.set_value(scroll_value) or False)

    # ---------------------------- Process actions -------------------------- #
    def _signal_selected(self, sig: int, sig_name: str) -> None:
        pid = self._selected_pid()
        if pid is None:
            info_dialog(self.win, self._("No process selected"),
                        self._("Select a process from the list first."))
            return
        try:
            os.kill(pid, sig)
        except ProcessLookupError:
            info_dialog(self.win, self._("Process gone"),
                        self._("PID {0} no longer exists.").format(pid))
        except PermissionError:
            run_foot(f"pkexec kill -{sig_name} {pid}")
        except OSError as exc:
            info_dialog(self.win, self._("Signal failed"), str(exc))
        GLib.timeout_add(700, self.trigger_sample)

    def action_term(self, _b) -> None:
        self._signal_selected(15, "TERM")

    def action_kill(self, _b) -> None:
        pid = self._selected_pid()
        if pid is None:
            info_dialog(self.win, self._("No process selected"),
                        self._("Select a process from the list first."))
            return
        if self.confirm_kill:
            confirm_dialog(
                self.win, self._("Force kill process?"),
                self._("PID {0} will be killed immediately (SIGKILL). Unsaved data may be lost.").format(pid),
                lambda: self._signal_selected(9, "KILL"),
                yes_label=self._("Force Kill"), destructive=True)
        else:
            self._signal_selected(9, "KILL")

    def action_stop(self, _b) -> None:
        self._signal_selected(19, "STOP")

    def action_continue(self, _b) -> None:
        self._signal_selected(18, "CONT")

    def action_priority(self, _b) -> None:
        pid = self._selected_pid()
        if pid is None:
            info_dialog(self.win, self._("No process selected"),
                        self._("Select a process from the list first."))
            return
        current_nice = 0
        model, tree_iter = self.proc_view.get_selection().get_selected()
        if tree_iter is not None:
            try:
                current_nice = int(model.get_value(tree_iter, 6))
            except (TypeError, ValueError):
                current_nice = 0

        dialog = Gtk.Window()
        dialog.set_title(self._("Adjust Priority"))
        dialog.set_transient_for(self.win)
        dialog.set_modal(True)
        dialog.set_default_size(400, 200)
        dialog.add_css_class("zde-app")
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        box.set_margin_top(18)
        box.set_margin_bottom(18)
        box.set_margin_start(20)
        box.set_margin_end(20)
        dialog.set_child(box)
        title = Gtk.Label(label=self._("Renice PID {0}").format(pid))
        title.add_css_class("h1")
        title.set_xalign(0.0)
        box.append(title)
        hint = dim_label(self._("Lower values get more CPU time (-20 highest, 19 lowest). Administrator permission may be required."))
        box.append(hint)
        scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, -20, 19, 1)
        scale.set_value(current_nice)
        scale.set_draw_value(True)
        scale.add_mark(-20, Gtk.PositionType.BOTTOM, "-20")
        scale.add_mark(0, Gtk.PositionType.BOTTOM, "0")
        scale.add_mark(19, Gtk.PositionType.BOTTOM, "19")
        box.append(scale)
        buttons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        buttons.set_halign(Gtk.Align.END)
        box.append(buttons)
        cancel = Gtk.Button(label=self._("Cancel"))
        cancel.connect("clicked", lambda _b: dialog.close())
        apply_btn = Gtk.Button(label=self._("Apply"))
        apply_btn.add_css_class("primary")
        buttons.append(cancel)
        buttons.append(apply_btn)

        def apply_nice(_b):
            value = int(scale.get_value())
            dialog.close()
            self._run_privileged(
                ["pkexec", "renice", "-n", str(value), "-p", str(pid)],
                f"sudo renice -n {value} -p {pid}",
                self._after_privileged_refresh)

        apply_btn.connect("clicked", apply_nice)
        dialog.present()

    def _after_privileged_refresh(self) -> bool:
        GLib.timeout_add(1200, self.trigger_sample)
        return False

    def _run_privileged(self, argv: list[str], foot_cmd: str, after=None) -> None:
        def work():
            ok = False
            if shutil.which("pkexec"):
                try:
                    proc = subprocess.run(argv, capture_output=True, text=True, timeout=120)
                    ok = proc.returncode == 0
                except (OSError, subprocess.SubprocessError):
                    ok = False
            if not ok:
                GLib.idle_add(run_foot, foot_cmd)
            if after is not None:
                GLib.idle_add(after)
        threading.Thread(target=work, daemon=True).start()

    # ----------------------------- Resources tab --------------------------- #
    def _build_resources_tab(self) -> Gtk.Widget:
        scroll = Gtk.ScrolledWindow()
        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        outer.set_margin_top(8)
        outer.set_margin_bottom(12)
        scroll.set_child(outer)

        grid = Gtk.Grid()
        grid.set_column_spacing(10)
        grid.set_row_spacing(10)
        grid.set_column_homogeneous(True)
        outer.append(grid)

        self.cpu_card_value, self.cpu_area = self._resource_card(
            grid, 0, 0, self._("CPU Total"), "0%")
        self.mem_card_value, self.mem_area = self._resource_card(
            grid, 1, 0, self._("Memory"), "0 B")
        self.net_card_value, self.net_area = self._resource_card(
            grid, 0, 1, self._("Network I/O"), "0 B/s")
        self.disk_card_value, self.disk_area = self._resource_card(
            grid, 1, 1, self._("Disk I/O"), "0 B/s")
        self.cpu_area.set_draw_func(self._draw_cpu)
        self.mem_area.set_draw_func(self._draw_mem)
        self.net_area.set_draw_func(self._draw_net)
        self.disk_area.set_draw_func(self._draw_disk)

        cores_card = make_card(10)
        outer.append(cores_card)
        cores_head = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        cores_card.append(cores_head)
        t = section_title(self._("Per-core usage"))
        t.set_hexpand(True)
        cores_head.append(t)
        self.cores_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.cores_box.set_margin_top(6)
        cores_scroll = Gtk.ScrolledWindow()
        cores_scroll.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.NEVER)
        cores_scroll.set_child(self.cores_box)
        cores_card.append(cores_scroll)
        self.cores_placeholder = dim_label(self._("Sampling cores..."))
        self.cores_box.append(self.cores_placeholder)
        return scroll

    def _resource_card(self, grid, col, row, title, initial) -> tuple[Gtk.Label, Gtk.DrawingArea]:
        card = make_card(6)
        grid.attach(card, col, row, 1, 1)
        head = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        card.append(head)
        t = section_title(title)
        t.set_hexpand(True)
        head.append(t)
        value = Gtk.Label(label=initial)
        value.add_css_class("stat-value")
        value.set_xalign(1.0)
        value.set_ellipsize(Pango.EllipsizeMode.START)
        value.set_max_width_chars(24)
        head.append(value)
        area = Gtk.DrawingArea()
        area.set_content_height(150)
        area.set_hexpand(True)
        card.append(area)
        return value, area

    def _draw_cpu(self, area, cr, w, h) -> None:
        x, y, iw, ih = graph_grid(cr, w, h)
        plot_line(cr, self.cpu_hist, (0.537, 0.706, 0.980), x, y, iw, ih, 1.0, fill=True)

    def _draw_mem(self, area, cr, w, h) -> None:
        x, y, iw, ih = graph_grid(cr, w, h)
        plot_line(cr, self.mem_hist, (0.651, 0.890, 0.631), x, y, iw, ih, 1.0, fill=True)

    def _draw_net(self, area, cr, w, h) -> None:
        x, y, iw, ih = graph_grid(cr, w, h)
        plot_line(cr, self.rx_hist, (0.561, 0.863, 0.925), x, y, iw, ih, self.net_max)
        plot_line(cr, self.tx_hist, (0.976, 0.886, 0.498), x, y, iw, ih, self.net_max)

    def _draw_disk(self, area, cr, w, h) -> None:
        x, y, iw, ih = graph_grid(cr, w, h)
        plot_line(cr, self.rd_hist, (0.651, 0.890, 0.631), x, y, iw, ih, self.disk_max)
        plot_line(cr, self.wr_hist, (0.953, 0.549, 0.659), x, y, iw, ih, self.disk_max)

    def _update_core_bars(self, cores: list[tuple[int, float]]) -> None:
        count = len(cores)
        if count != self.core_count:
            clear_container(self.cores_box)
            self.core_bars = []
            for idx, _pct in cores:
                item = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
                item.set_size_request(46, -1)
                bar = Gtk.ProgressBar()
                bar.set_orientation(Gtk.Orientation.VERTICAL)
                bar.set_inverted(True)
                bar.set_size_request(16, 96)
                bar.add_css_class("progress-thin")
                lbl = Gtk.Label(label=f"C{idx}")
                lbl.add_css_class("dim-label")
                item.append(bar)
                item.append(lbl)
                self.cores_box.append(item)
                self.core_bars.append(bar)
            self.core_count = count
        for bar, (_idx, pct) in zip(self.core_bars, cores):
            bar.set_fraction(pct / 100.0)
            bar.set_tooltip_text(f"{pct:.0f}%")

    # --------------------------- File systems tab -------------------------- #
    def _build_filesystems_tab(self) -> Gtk.Widget:
        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        outer.set_margin_top(8)
        toolbar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        outer.append(toolbar)
        refresh = text_icon_button(self._("Refresh"), "view-refresh-symbolic",
                                   self._("Reload mounted file systems"), "ghost")
        refresh.connect("clicked", lambda _b: self.refresh_filesystems())
        toolbar.append(refresh)
        toolbar.append(Gtk.Separator(orientation=Gtk.Orientation.VERTICAL))
        self.virtual_switch = Gtk.Switch()
        self.virtual_switch.set_valign(Gtk.Align.CENTER)
        self.virtual_switch.connect("notify::active", lambda _s, _p: self.refresh_filesystems())
        toolbar.append(self.virtual_switch)
        vlabel = Gtk.Label(label=self._("Show virtual filesystems"))
        vlabel.add_css_class("dim-label")
        toolbar.append(vlabel)
        self.fs_count = Gtk.Label(label="")
        self.fs_count.add_css_class("count-badge")
        toolbar.append(self.fs_count)

        scroll = Gtk.ScrolledWindow()
        scroll.set_vexpand(True)
        scroll.add_css_class("view")
        outer.append(scroll)
        # fs,type,mount,size,used,avail,pct,pct_text
        self.fs_store = Gtk.ListStore(str, str, str, str, str, str, int, str)
        self.fs_view = Gtk.TreeView(model=self.fs_store)
        columns = [
            (self._("Filesystem"), 0), (self._("Type"), 1),
            (self._("Mounted on"), 2), (self._("Size"), 3),
            (self._("Used"), 4), (self._("Available"), 5),
        ]
        for title, idx in columns:
            rend = Gtk.CellRendererText()
            col = Gtk.TreeViewColumn(title, rend, text=idx)
            col.set_resizable(True)
            if idx == 2:
                col.set_expand(True)
            self.fs_view.append_column(col)
        prog = Gtk.CellRendererProgress()
        pcol = Gtk.TreeViewColumn(self._("Use"), prog, value=6, text=7)
        pcol.set_resizable(True)
        pcol.set_min_width(170)
        pcol.set_sort_column_id(6)
        self.fs_view.append_column(pcol)
        scroll.set_child(self.fs_view)
        return outer

    def refresh_filesystems(self, *_args) -> bool:
        if self.fs_loading:
            return False
        self.fs_loading = True
        show_virtual = self.virtual_switch.get_active() if hasattr(self, "virtual_switch") else False

        def work():
            rows = collect_filesystems(show_virtual)
            GLib.idle_add(self._apply_filesystems, rows)

        threading.Thread(target=work, daemon=True).start()
        return False

    def _fs_tick(self) -> bool:
        if self.alive:
            self.refresh_filesystems()
        return True

    def _apply_filesystems(self, rows: list[dict]) -> bool:
        self.fs_loading = False
        if not self.alive or not hasattr(self, "fs_store"):
            return False
        self.filesystems = rows
        self.fs_store.clear()
        for row in rows:
            self.fs_store.append([
                row["fs"], row["type"], row["mount"],
                human_size(row["total"]), human_size(row["used"]),
                human_size(row["avail"]), row["pct"], f"{row['pct']}%",
            ])
        self.fs_count.set_text(self._("{0} mounts").format(len(rows)))
        return False

    # ----------------------------- Services tab --------------------------- #
    def _build_services_tab(self) -> Gtk.Widget:
        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        outer.set_margin_top(8)

        row1 = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        outer.append(row1)
        self.svc_search = Gtk.SearchEntry()
        self.svc_search.set_placeholder_text(self._("Search services..."))
        self.svc_search.set_hexpand(True)
        self.svc_search.connect("search-changed", lambda _e: self.render_services())
        row1.append(self.svc_search)
        running = Gtk.Switch()
        running.set_valign(Gtk.Align.CENTER)
        running.connect("notify::active", lambda _s, _p: self.render_services())
        self.running_only_switch = running
        row1.append(running)
        rlabel = Gtk.Label(label=self._("Only running"))
        rlabel.add_css_class("dim-label")
        row1.append(rlabel)
        svc_refresh = icon_button("view-refresh-symbolic", self._("Reload services"), "ghost")
        svc_refresh.connect("clicked", lambda _b: self.refresh_services())
        row1.append(svc_refresh)
        self.svc_count = Gtk.Label(label="")
        self.svc_count.add_css_class("count-badge")
        row1.append(self.svc_count)

        row2 = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        outer.append(row2)
        for text, icon, cb in (
            (self._("Start"), "media-playback-start-symbolic", lambda _b: self.service_action("start")),
            (self._("Stop"), "media-playback-stop-symbolic", lambda _b: self.service_action("stop")),
            (self._("Restart"), "view-refresh-symbolic", lambda _b: self.service_action("restart")),
            (self._("Enable"), "list-add-symbolic", lambda _b: self.service_action("enable")),
            (self._("Disable"), "list-remove-symbolic", lambda _b: self.service_action("disable")),
        ):
            btn = text_icon_button(text, icon, "", "ghost")
            btn.connect("clicked", cb)
            row2.append(btn)
        journal = text_icon_button(self._("Open full journal"), "document-open-symbolic",
                                   self._("Follow the system journal in a terminal"), "ghost")
        journal.connect("clicked", lambda _b: run_foot("journalctl -f"))
        row2.append(journal)

        scroll = Gtk.ScrolledWindow()
        scroll.set_vexpand(True)
        scroll.add_css_class("view")
        outer.append(scroll)
        # unit, load, active, sub, description, status_text
        self.svc_store = Gtk.ListStore(str, str, str, str, str, str)
        self.svc_view = Gtk.TreeView(model=self.svc_store)
        for title, idx, expand in (
            (self._("Unit"), 0, False), (self._("Load"), 1, False),
            (self._("Active"), 2, False), (self._("Sub"), 3, False),
            (self._("Description"), 4, True),
        ):
            rend = Gtk.CellRendererText()
            col = Gtk.TreeViewColumn(title, rend, text=idx)
            col.set_resizable(True)
            if expand:
                col.set_expand(True)
            col.set_sort_column_id(idx)
            self.svc_view.append_column(col)
        status_rend = Gtk.CellRendererText()
        status_col = Gtk.TreeViewColumn(self._("Status"), status_rend, text=5)
        status_col.set_sort_column_id(2)
        self.svc_view.append_column(status_col)
        scroll.set_child(self.svc_view)
        return outer

    def refresh_services(self, *_args) -> bool:
        if self.services_loading:
            return False
        self.services_loading = True

        def work():
            services = collect_services()
            GLib.idle_add(self._apply_services, services)

        threading.Thread(target=work, daemon=True).start()
        return False

    def _apply_services(self, services: list[dict]) -> bool:
        self.services_loading = False
        if not self.alive or not hasattr(self, "svc_store"):
            return False
        self.services = services
        self.render_services()
        return False

    def render_services(self) -> None:
        if not hasattr(self, "svc_store"):
            return
        query = self.svc_search.get_text().strip().lower() if hasattr(self, "svc_search") else ""
        running_only = self.running_only_switch.get_active() if hasattr(self, "running_only_switch") else False
        self.svc_store.clear()
        shown = 0
        for svc in self.services:
            if running_only and svc["active"] != "active":
                continue
            if query:
                haystack = f"{svc['unit']} {svc['description']}".lower()
                if query not in haystack:
                    continue
            status = svc["active"]
            if svc["sub"]:
                status = f"{svc['active']} / {svc['sub']}"
            self.svc_store.append([
                svc["unit"], svc["load"], svc["active"], svc["sub"],
                svc["description"], status,
            ])
            shown += 1
        self.svc_count.set_text(self._("{0} units").format(shown))

    def _selected_service(self) -> str | None:
        model, tree_iter = self.svc_view.get_selection().get_selected()
        if tree_iter is None:
            return None
        return model.get_value(tree_iter, 0)

    def service_action(self, action: str) -> None:
        unit = self._selected_service()
        if not unit:
            info_dialog(self.win, self._("No service selected"),
                        self._("Select a service from the list first."))
            return

        def run_action():
            self._run_privileged(
                ["pkexec", "systemctl", action, unit],
                f"sudo systemctl {action} {shlex_quote(unit)}",
                self._schedule_service_refresh)

    def _schedule_service_refresh(self) -> bool:
        GLib.timeout_add(1400, self.refresh_services)
        return False

        if action == "stop":
            confirm_dialog(
                self.win, self._("Stop service?"),
                self._("Stop {0} now? It may be started again automatically.").format(unit),
                run_action, yes_label=self._("Stop"), destructive=True)
        else:
            run_action()

    # ------------------------------ Sampling ------------------------------- #
    def _tick(self) -> bool:
        if self.alive:
            self.trigger_sample()
        return True

    def trigger_sample(self, *_args) -> bool:
        if self.sampling or not self.alive:
            return False
        self.sampling = True
        previous = self.prev

        def work():
            try:
                snap = monitor_snapshot(previous)
            except (OSError, ValueError):
                snap = None
            GLib.idle_add(self.apply_sample, snap)

        threading.Thread(target=work, daemon=True).start()
        return False

    def apply_sample(self, snap: dict | None) -> bool:
        self.sampling = False
        if not self.alive or snap is None:
            return False
        new_prev = snap.pop("_prev", None)
        if isinstance(new_prev, dict):
            self.prev = new_prev

        cpu = float(snap["cpu_pct"])
        mem_total = int(snap["mem_total"])
        mem_used = int(snap["mem_used"])
        mem_frac = mem_used / mem_total if mem_total else 0.0
        self.mem_total = mem_total

        self.cpu_value.set_text(f"{cpu:.1f}%")
        self.cpu_sub.set_text(self._("{0} cores").format(len(snap["cores"])))
        self.mem_value.set_text(f"{mem_used / 1073741824:.1f} / {mem_total / 1073741824:.1f} GB")
        self.mem_sub.set_text(f"{mem_frac * 100:.0f}% " + self._("used"))

        swap_total = int(snap["swap_total"])
        swap_used = int(snap["swap_used"])
        if swap_total > 0:
            self.swap_value.set_text(
                f"{swap_used / 1073741824:.1f} / {swap_total / 1073741824:.1f} GB")
        else:
            self.swap_value.set_text(self._("Off"))
        if snap["zram_devices"]:
            self.swap_sub.set_text(
                self._("ZRAM: {0} device(s), {1} used").format(
                    snap["zram_devices"], human_size(snap["zram_used"])))
        else:
            self.swap_sub.set_text(self._("No ZRAM devices"))

        temp = snap.get("temp")
        if temp is not None:
            self.temp_value.set_text(f"{temp:.1f} °C")
            self.temp_sub.set_text(self._("Thermal sensors"))
        else:
            self.temp_value.set_text("--")
            self.temp_sub.set_text(self._("No sensor found"))

        self.cpu_hist.append(cpu / 100.0)
        self.mem_hist.append(mem_frac)
        self.rx_hist.append(float(snap["net_rx"]))
        self.tx_hist.append(float(snap["net_tx"]))
        self.rd_hist.append(float(snap["disk_read"]))
        self.wr_hist.append(float(snap["disk_write"]))
        self.net_max = max(self.net_max * 0.995, float(snap["net_rx"]),
                           float(snap["net_tx"]), 1024.0)
        self.disk_max = max(self.disk_max * 0.995, float(snap["disk_read"]),
                            float(snap["disk_write"]), 1024.0)
        self.cpu_card_value.set_text(f"{cpu:.1f}%")
        self.mem_card_value.set_text(human_size(mem_used))
        self.net_card_value.set_text(
            f"↓ {human_size(snap['net_rx'])}/s  ↑ {human_size(snap['net_tx'])}/s")
        self.disk_card_value.set_text(
            f"R {human_size(snap['disk_read'])}/s  W {human_size(snap['disk_write'])}/s")
        for area in (self.cpu_area, self.mem_area, self.net_area, self.disk_area):
            area.queue_draw()

        self._update_core_bars(snap["cores"])
        self.processes = snap["processes"]
        self.render_processes()
        return False

    # ----------------------------- Preferences ----------------------------- #
    def _save_prefs(self) -> None:
        try:
            save_app_settings("monitor", {
                "interval": self.interval,
                "confirm_kill": self.confirm_kill,
            })
        except (OSError, ValueError):
            pass

    def set_interval(self, seconds: int) -> None:
        if seconds not in (1, 2, 5):
            seconds = 2
        self.interval = seconds
        if getattr(self, "main_timer", 0):
            try:
                GLib.source_remove(self.main_timer)
            except GLib.Error:
                pass
        self.main_timer = GLib.timeout_add_seconds(self.interval, self._tick)
        self._save_prefs()
        self.trigger_sample()

    def open_preferences(self, _button) -> None:
        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)

        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        row.add_css_class("pref-row")
        content.append(row)
        label = Gtk.Label(label=self._("Refresh interval"))
        label.set_xalign(0.0)
        label.set_hexpand(True)
        row.append(label)
        seg, set_active = make_segmented(
            [("1", self._("1 second")), ("2", self._("2 seconds")),
             ("5", self._("5 seconds"))],
            str(self.interval),
            lambda key: self.set_interval(int(key)))
        row.append(seg)
        # Keep the segmented control aligned to the current value if rebuilt.
        set_active(str(self.interval))

        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        row.add_css_class("pref-row")
        content.append(row)
        label = Gtk.Label(label=self._("Confirm before force killing processes"))
        label.set_xalign(0.0)
        label.set_hexpand(True)
        row.append(label)
        kill_switch = Gtk.Switch()
        kill_switch.set_valign(Gtk.Align.CENTER)
        kill_switch.set_active(self.confirm_kill)

        def on_kill_toggled(switch, _param):
            self.confirm_kill = switch.get_active()
            self._save_prefs()

        kill_switch.connect("notify::active", on_kill_toggled)
        row.append(kill_switch)

        note = dim_label(self._(
            "Temperatures come from the Mira blood-metrics engine when available, "
            "otherwise from /sys/class/thermal. CPU, memory, network and disk data "
            "are read directly from /proc. Refresh timers run only while this window is open."))
        note.set_margin_top(8)
        content.append(note)

        window = make_preferences_window(
            self.win, self._("Monitor Preferences"), content, 560, 360)
        window.present()

    def _on_close(self, _win) -> bool:
        self.alive = False
        for timer_id in (getattr(self, "main_timer", 0), getattr(self, "fs_timer", 0)):
            if timer_id:
                try:
                    GLib.source_remove(timer_id)
                except GLib.Error:
                    pass
        self._save_prefs()
        return False


def build_monitor(win: Gtk.ApplicationWindow, _app) -> None:
    """Build the MiraOS System Monitor."""
    MonitorApp(win)


# =========================================================================== #
# APP 4 -- DRIVERS / HARDWARE MANAGER
# =========================================================================== #

HARDWARE_KIND_META = {
    "gpu": ("Display / GPU", "video-display-symbolic"),
    "net": ("Network", "network-wired-symbolic"),
    "audio": ("Audio", "audio-volume-high-symbolic"),
    "usb": ("USB", "drive-harddisk-symbolic"),
    "bt": ("Bluetooth", "bluetooth-symbolic"),
    "storage": ("Storage", "drive-harddisk-symbolic"),
}

# Per distribution package name maps for the common driver stacks.
DRIVER_PACKAGES: dict[str, dict[str, list[str]]] = {
    "intel": {
        "dnf": ["mesa-dri-drivers", "mesa-vulkan-drivers", "intel-media-driver", "vulkan-tools"],
        "pacman": ["mesa", "vulkan-intel", "intel-media-driver", "vulkan-tools"],
        "apt-get": ["mesa-vulkan-drivers", "intel-media-va-driver", "vulkan-tools"],
        "zypper": ["Mesa-dri", "Mesa-vulkan-drivers", "intel-media-driver", "vulkan-tools"],
    },
    "amd": {
        "dnf": ["mesa-dri-drivers", "mesa-vulkan-drivers", "mesa-va-drivers", "linux-firmware"],
        "pacman": ["mesa", "vulkan-radeon", "linux-firmware"],
        "apt-get": ["mesa-vulkan-drivers", "mesa-va-drivers", "firmware-amd-graphics"],
        "zypper": ["Mesa-dri", "Mesa-vulkan-drivers", "kernel-firmware"],
    },
    "nvidia": {
        "dnf": ["akmod-nvidia"],
        "pacman": ["nvidia-dkms", "nvidia-utils"],
        "apt-get": ["nvidia-driver"],
        "zypper": ["nvidia-driver"],
    },
    "wifi": {
        "dnf": ["linux-firmware", "iwlwifi-mvm-firmware", "iwlwifi-dvm-firmware"],
        "pacman": ["linux-firmware"],
        "apt-get": ["firmware-iwlwifi", "firmware-linux-nonfree"],
        "zypper": ["kernel-firmware", "iwlwifi-firmware"],
    },
    "audio": {
        "dnf": ["pipewire", "wireplumber", "alsa-firmware", "sof-firmware"],
        "pacman": ["pipewire", "wireplumber", "alsa-firmware", "sof-firmware"],
        "apt-get": ["pipewire", "wireplumber", "alsa-firmware", "firmware-sof-signed"],
        "zypper": ["pipewire", "wireplumber", "alsa-firmware", "sof-firmware"],
    },
    "vm": {
        "dnf": ["qemu-guest-agent", "spice-vdagent", "open-vm-tools"],
        "pacman": ["qemu-guest-agent", "spice-vdagent", "open-vm-tools"],
        "apt-get": ["qemu-guest-agent", "spice-vdagent", "open-vm-tools"],
        "zypper": ["qemu-guest-agent", "spice-vdagent", "open-vm-tools"],
    },
}


def classify_pci_device(class_text: str, device_text: str) -> str | None:
    haystack = f"{class_text} {device_text}".lower()
    if ("vga compatible" in haystack or "3d controller" in haystack
            or "display controller" in haystack):
        return "gpu"
    if "bluetooth" in haystack:
        return "bt"
    if "network controller" in haystack or "wireless" in haystack or "wi-fi" in haystack:
        return "net"
    if "audio device" in haystack or "multimedia audio" in haystack:
        return "audio"
    if "usb controller" in haystack or re.search(r"\busb\b", class_text.lower()):
        return "usb"
    if ("non-volatile memory" in haystack or "nvme" in haystack
            or "sata controller" in haystack or "storage controller" in haystack
            or "raid bus" in haystack or "serial attached scsi" in haystack):
        return "storage"
    return None


_LSPCI_HEADER_RE = re.compile(r"^[0-9a-fA-F]{2,}(?::[0-9a-fA-F]{2})?:[0-9a-fA-F]{2}\.[0-7]\s")


def parse_lspci_blocks(text: str) -> list[dict]:
    # lspci -k prints devices consecutively: every device header starts at
    # column zero with its PCI slot, while attribute lines are tab-indented.
    raw_blocks: list[str] = []
    current: list[str] = []
    for line in text.splitlines():
        if _LSPCI_HEADER_RE.match(line):
            if current:
                raw_blocks.append("\n".join(current))
            current = [line]
        elif line.strip():
            current.append(line)
    if current:
        raw_blocks.append("\n".join(current))

    blocks: list[dict] = []
    for raw_block in raw_blocks:
        raw_block = raw_block.strip()
        if not raw_block:
            continue
        lines = raw_block.splitlines()
        first = lines[0] if lines else ""
        match = re.match(
            r"^(?P<slot>[0-9a-fA-F:.]+)\s+(?P<cls>.+?):\s+(?P<dev>.*)$", first)
        if match:
            slot = match.group("slot")
            cls = match.group("cls").strip()
            device = match.group("dev").strip()
        else:
            slot, cls, device = "", "", first.strip()
        driver = ""
        modules = ""
        for line in lines[1:]:
            stripped = line.strip()
            if stripped.startswith("Kernel driver in use:"):
                driver = stripped.split(":", 1)[1].strip()
            elif stripped.startswith("Kernel modules:"):
                modules = stripped.split(":", 1)[1].strip()
        kind = classify_pci_device(cls, device)
        if kind is None:
            continue
        blocks.append({
            "slot": slot, "class": cls, "device": device or first,
            "driver": driver, "modules": modules, "kind": kind, "raw": raw_block,
        })
    return blocks


def collect_hardware() -> dict:
    """Gather all hardware facts. Blocking: run on a worker thread."""
    hw: dict = {
        "cpu": "", "ram_total": 0, "kernel": os.uname().release,
        "distro": os_release().get("PRETTY_NAME", ""),
        "lspci_ok": False, "lspci": "", "blocks": [],
        "usb_ok": False, "usb": "", "virt": "",
    }
    try:
        for line in Path("/proc/cpuinfo").read_text().splitlines():
            if line.startswith("model name"):
                hw["cpu"] = line.split(":", 1)[1].strip()
                break
        if not hw["cpu"]:
            hw["cpu"] = os.uname().machine
    except OSError:
        hw["cpu"] = os.uname().machine

    mem = _parse_meminfo()
    hw["ram_total"] = int(mem.get("MemTotal", 0)) * 1024

    rc, out, _err = run_capture(["lspci", "-k"], timeout=5)
    if rc == 0 and out.strip():
        hw["lspci_ok"] = True
        hw["lspci"] = out
        hw["blocks"] = parse_lspci_blocks(out)

    rc, out, _err = run_capture(["lsusb"], timeout=5)
    if rc == 0 and out.strip():
        hw["usb_ok"] = True
        hw["usb"] = out

    rc, out, _err = run_capture(["systemd-detect-virt"], timeout=3)
    if rc == 0:
        hw["virt"] = out.strip()
    return hw


def build_recommendations(hw: dict, pm: str | None) -> list[dict]:
    blocks: list[dict] = hw.get("blocks", [])
    gpu_text = " ".join(b["device"] for b in blocks if b["kind"] == "gpu").lower()
    net_text = " ".join(b["device"] for b in blocks if b["kind"] == "net").lower()
    has_audio = any(b["kind"] == "audio" for b in blocks)
    recs: list[dict] = []

    def packages(key: str) -> list[str]:
        if pm is None:
            return []
        return list(DRIVER_PACKAGES.get(key, {}).get(pm, []))

    if "intel" in gpu_text:
        recs.append({
            "id": "intel-gpu",
            "title": _t("Intel integrated graphics"),
            "reason": _t("Mesa, Vulkan and media acceleration stack for Intel GPUs."),
            "packages": packages("intel"), "installable": True, "note": "",
        })
    if "amd" in gpu_text or "advanced micro devices" in gpu_text or "radeon" in gpu_text:
        recs.append({
            "id": "amd-gpu",
            "title": _t("AMD Radeon graphics"),
            "reason": _t("Open Mesa / RADV drivers plus AMD firmware."),
            "packages": packages("amd"), "installable": True, "note": "",
        })
    if "nvidia" in gpu_text:
        note = _t("NVIDIA proprietary drivers are not installed automatically. "
                  "Use Mira Store or the official NVIDIA guide for this kernel.")
        recs.append({
            "id": "nvidia-gpu",
            "title": _t("NVIDIA graphics (manual setup)"),
            "reason": _t("Proprietary driver recommended for full performance and CUDA."),
            "packages": packages("nvidia"), "installable": False, "note": note,
        })
    if any(w in net_text for w in ("wi-fi", "wireless", "wifi", "network")):
        broadcom = "broadcom" in net_text or "bcm" in net_text
        note = _t("Broadcom Wi-Fi may additionally require the broadcom-wl / wl driver from RPM Fusion or the equivalent repository.") if broadcom else ""
        recs.append({
            "id": "wifi",
            "title": _t("Wireless networking firmware"),
            "reason": _t("Firmware for common Intel, MediaTek and Qualcomm Wi-Fi chipsets."),
            "packages": packages("wifi"), "installable": True, "note": note,
        })
    if has_audio:
        recs.append({
            "id": "audio",
            "title": _t("Audio stack and firmware"),
            "reason": _t("PipeWire session, WirePlumber policy and sound firmware."),
            "packages": packages("audio"), "installable": True, "note": "",
        })
    virt = str(hw.get("virt", "")).lower()
    if virt and virt != "none":
        recs.append({
            "id": "vm-guest",
            "title": _t("Virtual machine guest integration"),
            "reason": _t("Detected virtualization: {0}. Guest agents improve clipboard, display resizing and power management.").format(virt),
            "packages": packages("vm"), "installable": True, "note": "",
        })
    return recs


def build_hardware_report(hw: dict, recs: list[dict], pm: str | None) -> str:
    lines: list[str] = []
    lines.append("MiraOS Hardware & Driver Report")
    lines.append("Generated: " + datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
    lines.append("")
    lines.append("=== System ===")
    lines.append("uname -a: " + " ".join(os.uname()))
    lines.append("Distro: " + str(hw.get("distro", "")))
    lines.append("CPU: " + str(hw.get("cpu", "")))
    lines.append("Memory: " + human_size(hw.get("ram_total", 0)))
    lines.append("Virtualization: " + str(hw.get("virt", "unknown")))
    lines.append("Package manager: " + str(pm or "not detected"))
    lines.append("")
    lines.append("=== /etc/os-release ===")
    try:
        lines.append(Path("/etc/os-release").read_text().rstrip())
    except OSError as exc:
        lines.append(f"(unavailable: {exc})")
    lines.append("")
    lines.append("=== /proc/meminfo (summary) ===")
    mem = _parse_meminfo()
    for key in ("MemTotal", "MemAvailable", "SwapTotal", "SwapFree"):
        if key in mem:
            lines.append(f"{key}: {mem[key]} kB")
    lines.append("")
    lines.append("=== lspci -k ===")
    lines.append(hw.get("lspci", "") or "(lspci unavailable - install pciutils)")
    lines.append("")
    lines.append("=== lsusb ===")
    lines.append(hw.get("usb", "") or "(lsusb unavailable - install usbutils)")
    lines.append("")
    rc, out, _err = run_capture(["df", "-h"], timeout=5)
    lines.append("=== df -h ===")
    lines.append(out.rstrip() if rc == 0 else "(df unavailable)")
    lines.append("")
    lines.append("=== Driver recommendations ===")
    if not recs:
        lines.append("No additional recommendations.")
    for rec in recs:
        lines.append(f"- {rec['title']}: {rec['reason']}")
        if rec.get("packages"):
            lines.append("    packages: " + " ".join(rec["packages"]))
        if rec.get("note"):
            lines.append("    note: " + rec["note"])
    all_pkgs: list[str] = []
    for rec in recs:
        if rec.get("installable", True):
            for pkg in rec.get("packages", []):
                if pkg not in all_pkgs:
                    all_pkgs.append(pkg)
    command = package_install_command(pm, all_pkgs) if pm else None
    lines.append("")
    lines.append("Install command:")
    lines.append(command or "(no supported package manager detected)")
    lines.append("")
    return "\n".join(lines)


class DriversApp:
    """Hardware/driver manager controller."""

    def __init__(self, win: Gtk.ApplicationWindow) -> None:
        self.win = win
        self._ = get_i18n().tr
        self.pm = detect_package_manager()
        self.hw: dict | None = None
        self.recs: list[dict] = []
        self.report_text = ""
        self.report_path: Path | None = None

        win.set_default_size(860, 640)
        self._build_ui()
        self.reload_hardware()
        win.connect("close-request", self._on_close)

    def _on_close(self, _w) -> bool:
        return False

    def _build_ui(self) -> None:
        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        root.set_margin_top(14)
        root.set_margin_bottom(14)
        root.set_margin_start(14)
        root.set_margin_end(14)
        self.win.set_child(root)

        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        root.append(header)
        title = Gtk.Label(label=self._("Hardware & Drivers"))
        title.add_css_class("h1")
        title.set_xalign(0.0)
        title.set_hexpand(True)
        header.append(title)
        rescan = text_icon_button(self._("Rescan"), "view-refresh-symbolic",
                                  self._("Re-detect hardware"), "ghost")
        rescan.connect("clicked", lambda _b: self.reload_hardware())
        header.append(rescan)

        scroll = Gtk.ScrolledWindow()
        scroll.set_vexpand(True)
        root.append(scroll)
        self.content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        self.content.set_margin_top(4)
        self.content.set_margin_bottom(8)
        scroll.set_child(self.content)

        # System tiles.
        tiles = Gtk.Grid()
        tiles.set_column_spacing(10)
        tiles.set_column_homogeneous(True)
        self.content.append(tiles)
        self.tile_values: dict[str, tuple[Gtk.Box, Gtk.Label]] = {}
        for col, key in enumerate(("cpu", "ram", "kernel", "distro", "gpu")):
            caption = {
                "cpu": self._("Processor"), "ram": self._("Memory"),
                "kernel": self._("Kernel"), "distro": self._("Distribution"),
                "gpu": self._("GPUs"),
            }[key]
            box, value, sub = stat_tile(caption)
            tiles.attach(box, col, 0, 1, 1)
            self.tile_values[key] = (box, value)
            if key in ("kernel", "distro", "cpu"):
                # Long strings: smaller wrapping label instead of big tile text.
                value.add_css_class("row-title")
                value.set_ellipsize(Pango.EllipsizeMode.END)
                value.set_width_chars(14)

        self.status_label = dim_label(self._("Detecting hardware..."))
        self.content.append(self.status_label)

        self.hw_section = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        self.content.append(self.hw_section)

        self.rec_section = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        self.content.append(self.rec_section)

        self._build_firmware_card()
        self._build_report_card()

    # ----------------------------- Firmware -------------------------------- #
    def _build_firmware_card(self) -> None:
        card = make_card(8)
        self.content.append(card)
        head = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        card.append(head)
        head.append(section_title(self._("Firmware Updates")))
        head.append(Gtk.Label(hexpand=True))
        if shutil.which("fwupdmgr"):
            btn = text_icon_button(self._("Check firmware updates"),
                                   "view-refresh-symbolic",
                                   self._("Refresh metadata and list firmware updates in a terminal"),
                                   "primary")
            btn.connect("clicked", lambda _b: run_foot(
                "fwupdmgr refresh && fwupdmgr get-updates"))
            head.append(btn)
            body = dim_label(self._("Uses fwupd and the Linux Vendor Firmware Service to install UEFI and device firmware updates."))
        else:
            body = dim_label(self._("fwupd is not installed. Install the 'fwupd' package to check and apply firmware updates."))
        body.set_xalign(0.0)
        card.append(body)

    # ------------------------------ Report -------------------------------- #
    def _build_report_card(self) -> None:
        card = make_card(8)
        self.content.append(card)
        card.append(section_title(self._("Hardware Report")))
        body = dim_label(self._("Export a complete text report including the kernel, OS release, PCI/USB devices, disk usage and driver suggestions. Use it when asking for support."))
        card.append(body)
        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        card.append(row)
        export_btn = text_icon_button(self._("Export hardware report"),
                                     "document-save-symbolic",
                                     self._("Write the report to your home folder"),
                                     "primary")
        export_btn.connect("clicked", lambda _b: self.export_report())
        row.append(export_btn)
        copy_btn = text_icon_button(self._("Copy to clipboard"),
                                   "edit-copy-symbolic",
                                   self._("Copy the full report text"), "ghost")
        copy_btn.connect("clicked", lambda _b: self.copy_report())
        row.append(copy_btn)

        self.report_revealer = Gtk.Revealer()
        card.append(self.report_revealer)
        result_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.report_revealer.set_child(result_box)
        self.report_path_label = Gtk.Label(label="")
        self.report_path_label.add_css_class("mono")
        self.report_path_label.set_xalign(0.0)
        self.report_path_label.set_hexpand(True)
        self.report_path_label.set_ellipsize(Pango.EllipsizeMode.MIDDLE)
        result_box.append(self.report_path_label)
        open_file = text_icon_button(self._("Open file"), "document-open-symbolic",
                                     "", "ghost")
        open_file.connect("clicked", lambda _b: self._open_report_file())
        result_box.append(open_file)
        open_folder = text_icon_button(self._("Open folder"), "folder-symbolic",
                                       "", "ghost")
        open_folder.connect("clicked", lambda _b: self._open_report_folder())
        result_box.append(open_folder)

    def _ensure_report(self) -> str:
        if not self.report_text:
            hw = self.hw or collect_hardware()
            recs = self.recs or build_recommendations(hw, self.pm)
            self.report_text = build_hardware_report(hw, recs, self.pm)
        return self.report_text

    def export_report(self) -> None:
        self.status_label.set_text(self._("Generating report..."))

        def work():
            try:
                text = self._ensure_report()
                filename = f"miraos-hardware-report-{date.today().isoformat()}.txt"
                path = Path.home() / filename
                atomic_write_text(path, text)
                GLib.idle_add(self._report_exported, path)
            except OSError as exc:
                GLib.idle_add(info_dialog, self.win,
                              self._("Export failed"), str(exc))

        threading.Thread(target=work, daemon=True).start()

    def _report_exported(self, path: Path) -> bool:
        self.report_path = path
        self.report_path_label.set_text(str(path))
        self.report_revealer.set_reveal_child(True)
        self.status_label.set_text(self._("Report exported."))
        info_dialog(self.win, self._("Hardware report exported"),
                    self._("Saved to {0}").format(path))
        return False

    def copy_report(self) -> None:
        def work():
            text = self._ensure_report()
            ok = copy_to_clipboard(text)
            GLib.idle_add(self._copy_done, ok)
        threading.Thread(target=work, daemon=True).start()

    def _copy_done(self, ok: bool) -> bool:
        self.status_label.set_text(
            self._("Report copied to clipboard.") if ok
            else self._("Clipboard unavailable."))
        return False

    def _open_report_file(self) -> None:
        if self.report_path and self.report_path.is_file():
            open_path_externally(self.report_path)

    def _open_report_folder(self) -> None:
        if self.report_path:
            open_path_externally(self.report_path.parent)

    # ------------------------------ Reload --------------------------------- #
    def reload_hardware(self) -> None:
        self.status_label.set_text(self._("Detecting hardware..."))

        def work():
            hw = collect_hardware()
            recs = build_recommendations(hw, self.pm)
            GLib.idle_add(self.render_hardware, hw, recs)

        threading.Thread(target=work, daemon=True).start()

    def render_hardware(self, hw: dict, recs: list[dict]) -> bool:
        self.hw = hw
        self.recs = recs
        self.report_text = ""
        self.status_label.set_text("")

        # Tiles.
        cpu_box, cpu_val = self.tile_values["cpu"]
        cpu_val.set_text(hw["cpu"] or "--")
        cpu_box.set_tooltip_text(hw["cpu"])
        _box, ram_val = self.tile_values["ram"]
        ram_val.set_text(human_size(hw["ram_total"]))
        _box, kernel_val = self.tile_values["kernel"]
        kernel_val.set_text(hw["kernel"])
        _box, distro_val = self.tile_values["distro"]
        distro_val.set_text(hw["distro"] or "Linux")
        _box, gpu_val = self.tile_values["gpu"]
        gpu_count = sum(1 for b in hw["blocks"] if b["kind"] == "gpu")
        gpu_val.set_text(str(gpu_count))

        clear_container(self.hw_section)
        clear_container(self.rec_section)

        # Hardware cards.
        if not hw.get("lspci_ok"):
            warn = make_card(8)
            warn_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
            warn.append(warn_box)
            img = Gtk.Image.new_from_icon_name("dialog-information-symbolic")
            warn_box.append(img)
            lbl = dim_label(self._(
                "lspci was not found. Install pciutils (for example: sudo dnf install pciutils) to see detailed PCI hardware and drivers."))
            lbl.set_hexpand(True)
            warn_box.append(lbl)
            self.hw_section.append(warn)
        elif not hw["blocks"]:
            empty = dim_label(self._("No categorized PCI devices were reported."))
            self.hw_section.append(empty)

        for block in hw["blocks"]:
            self.hw_section.append(self._build_device_card(block))

        if hw.get("usb_ok") and hw.get("usb"):
            self.hw_section.append(self._build_usb_card(hw["usb"]))

        # Recommendations.
        if recs:
            heading = Gtk.Label(label=self._("Recommended drivers and firmware"))
            heading.add_css_class("h1")
            heading.set_xalign(0.0)
            self.rec_section.append(heading)
            all_pkgs: list[str] = []
            for rec in recs:
                self.rec_section.append(self._build_recommendation_card(rec))
                if rec.get("installable", True):
                    for pkg in rec.get("packages", []):
                        if pkg not in all_pkgs:
                            all_pkgs.append(pkg)
            actions = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
            actions.add_css_class("card")
            self.rec_section.append(actions)
            btn_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
            actions.append(btn_row)
            if all_pkgs and self.pm:
                install_btn = text_icon_button(
                    self._("Install recommended packages"),
                    "system-software-install-symbolic",
                    self._("Run the package manager in a visible terminal"),
                    "primary")
                command = package_install_command(self.pm, all_pkgs) or ""
                install_btn.connect("clicked", lambda _b, c=command: run_foot(c))
                btn_row.append(install_btn)
                review = Gtk.Expander(label=self._("Review command"))
                cmd_label = Gtk.Label(label=command)
                cmd_label.add_css_class("mono")
                cmd_label.set_xalign(0.0)
                cmd_label.set_wrap(True)
                review.set_child(cmd_label)
                actions.append(review)
            else:
                note = dim_label(self._(
                    "No supported package manager was detected, so packages cannot be installed automatically."))
                btn_row.append(note)
        else:
            all_good = make_card(8)
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
            all_good.append(row)
            img = Gtk.Image.new_from_icon_name("emblem-ok-symbolic")
            row.append(img)
            lbl = Gtk.Label(label=self._("No extra driver packages recommended for the detected hardware."))
            lbl.add_css_class("ok")
            lbl.set_xalign(0.0)
            row.append(lbl)
            self.rec_section.append(all_good)
        return False

    def _build_device_card(self, block: dict) -> Gtk.Widget:
        card = make_card(8)
        top = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        card.append(top)
        _label, icon_name = HARDWARE_KIND_META.get(block["kind"], ("Device", "applications-system-symbolic"))
        icon = Gtk.Image.new_from_icon_name(icon_name)
        icon.set_pixel_size(22)
        top.append(icon)

        texts = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        texts.set_hexpand(True)
        top.append(texts)
        title = Gtk.Label(label=block["device"] or block["class"])
        title.add_css_class("row-title")
        title.set_xalign(0.0)
        title.set_wrap(True)
        texts.append(title)
        sub = dim_label(f"{block['class']}  ·  {block['slot']}")
        texts.append(sub)

        if block["driver"]:
            chip = Gtk.Label(label=self._("Driver active"))
            chip.add_css_class("chip")
            chip.add_css_class("ok")
        else:
            chip = Gtk.Label(label=self._("No driver"))
            chip.add_css_class("chip")
            chip.add_css_class("warn")
        chip.set_valign(Gtk.Align.START)
        top.append(chip)

        driver_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        card.append(driver_row)
        cap = dim_label(self._("Driver:"))
        cap.set_size_request(64, -1)
        driver_row.append(cap)
        driver_val = Gtk.Label(label=block["driver"] or self._("none detected"))
        driver_val.add_css_class("mono")
        driver_val.set_xalign(0.0)
        driver_row.append(driver_val)

        if block["modules"]:
            mod_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            card.append(mod_row)
            cap2 = dim_label(self._("Modules:"))
            cap2.set_size_request(64, -1)
            mod_row.append(cap2)
            mods = Gtk.Label(label=block["modules"])
            mods.add_css_class("mono")
            mods.set_xalign(0.0)
            mods.set_wrap(True)
            mod_row.append(mods)

        expander = Gtk.Expander(label=self._("Raw device details"))
        raw = Gtk.Label(label=block["raw"])
        raw.add_css_class("mono")
        raw.set_xalign(0.0)
        raw.set_selectable(True)
        raw.set_wrap(True)
        expander.set_child(raw)
        card.append(expander)
        return card

    def _build_usb_card(self, usb_text: str) -> Gtk.Widget:
        card = make_card(8)
        head = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        card.append(head)
        icon = Gtk.Image.new_from_icon_name("drive-harddisk-symbolic")
        icon.set_pixel_size(20)
        head.append(icon)
        title = Gtk.Label(label=self._("USB Devices"))
        title.add_css_class("row-title")
        title.set_hexpand(True)
        title.set_xalign(0.0)
        head.append(title)
        lines = [ln for ln in usb_text.splitlines() if ln.strip()]
        count = Gtk.Label(label=str(len(lines)))
        count.add_css_class("count-badge")
        head.append(count)
        expander = Gtk.Expander(label=self._("Show USB device list"))
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        for line in lines[:40]:
            lbl = Gtk.Label(label=line)
            lbl.add_css_class("mono")
            lbl.set_xalign(0.0)
            lbl.set_selectable(True)
            lbl.set_wrap(True)
            box.append(lbl)
        expander.set_child(box)
        card.append(expander)
        return card

    def _build_recommendation_card(self, rec: dict) -> Gtk.Widget:
        card = make_card(8)
        head = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        card.append(head)
        title = Gtk.Label(label=rec["title"])
        title.add_css_class("row-title")
        title.set_xalign(0.0)
        title.set_hexpand(True)
        head.append(title)
        if not rec.get("installable", True):
            badge = Gtk.Label(label=self._("Manual"))
            badge.add_css_class("chip")
            badge.add_css_class("warn")
            head.append(badge)

        reason = dim_label(rec["reason"])
        card.append(reason)

        if rec.get("packages"):
            flow = Gtk.FlowBox()
            flow.set_selection_mode(Gtk.SelectionMode.NONE)
            flow.set_min_children_per_line(1)
            flow.set_max_children_per_line(8)
            flow.set_column_spacing(6)
            flow.set_row_spacing(6)
            for pkg in rec["packages"]:
                chip = Gtk.Label(label=pkg)
                chip.add_css_class("chip")
                flow.insert(chip, -1)
            card.append(flow)

        if rec.get("note"):
            note = Gtk.Label(label=rec["note"])
            note.add_css_class("warn")
            note.set_xalign(0.0)
            note.set_wrap(True)
            card.append(note)
        return card


def build_drivers(win: Gtk.ApplicationWindow, _app) -> None:
    """Build the MiraOS Hardware & Drivers manager."""
    DriversApp(win)


# =========================================================================== #
# APP 5 -- CLEANER
# =========================================================================== #

CLEANER_DEFAULT_SELECTION: dict[str, bool] = {
    "thumbnails": True,
    "browser_cache": True,
    "user_cache": True,
    "trash": True,
    "crash_dumps": True,
    "package_cache": False,
    "system_logs": False,
}

CLEANER_DEFAULTS: dict = {
    "schedule_enabled": False,
    "frequency": "weekly",
    "categories": dict(CLEANER_DEFAULT_SELECTION),
    "last_clean": 0,
}

_BROWSER_CACHE_ROOTS = [
    Path.home() / ".cache" / "google-chrome",
    Path.home() / ".cache" / "microsoft-edge",
    Path.home() / ".cache" / "BraveSoftware",
    Path.home() / ".cache" / "chromium",
    Path.home() / ".cache" / "librewolf",
]
_BROWSER_CACHE_TOP_NAMES = {
    "thumbnails", "google-chrome", "microsoft-edge", "BraveSoftware",
    "chromium", "librewolf", "mozilla",
}
_PM_CACHE_PATHS = {
    "dnf": Path("/var/cache/dnf"),
    "pacman": Path("/var/cache/pacman/pkg"),
    "apt-get": Path("/var/cache/apt/archives"),
    "zypper": Path("/var/cache/zypp"),
}
_PM_CACHE_COMMANDS = {
    "dnf": "sudo dnf clean all",
    "pacman": "sudo pacman -Sc --noconfirm",
    "apt-get": "sudo apt-get clean",
    "zypper": "sudo zypper clean --all",
}


def _cleaner_log(message: str) -> None:
    """Append a timestamped line to the cleaner log (never raises)."""
    try:
        LOGS_DIR.mkdir(parents=True, exist_ok=True)
        line = f"[{datetime.now().isoformat(timespec='seconds')}] {message}\n"
        with (LOGS_DIR / "cleaner.log").open("a", encoding="utf-8") as handle:
            handle.write(line)
    except OSError:
        pass


def _scan_tree(root: Path, samples: list[str], sample_cap: int = 6) -> tuple[int, int]:
    """Recursively sum file sizes/count under root (symlinks skipped)."""
    total = 0
    count = 0
    stack: list[Path] = [root]
    while stack:
        directory = stack.pop()
        try:
            scanner = os.scandir(directory)
        except OSError:
            continue
        with scanner:
            for entry in scanner:
                try:
                    if entry.is_symlink():
                        continue
                    if entry.is_dir(follow_symlinks=False):
                        stack.append(Path(entry.path))
                    elif entry.is_file(follow_symlinks=False):
                        st = entry.stat(follow_symlinks=False)
                        total += int(st.st_size)
                        count += 1
                        if len(samples) < sample_cap:
                            samples.append(entry.path)
                except OSError:
                    continue
    return total, count


def _scan_excluding(root: Path, skip_names: set[str],
                    samples: list[str]) -> tuple[int, int]:
    """Scan a cache root but skip named top-level entries (disjoint categories)."""
    total = 0
    count = 0
    if not root.is_dir():
        return 0, 0
    try:
        children = list(root.iterdir())
    except OSError:
        return 0, 0
    for child in children:
        if child.name in skip_names:
            continue
        try:
            if child.is_symlink():
                continue
            if child.is_file(follow_symlinks=False):
                st = child.stat(follow_symlinks=False)
                total += int(st.st_size)
                count += 1
                if len(samples) < 6:
                    samples.append(str(child))
            elif child.is_dir(follow_symlinks=False):
                sub_size, sub_count = _scan_tree(child, samples)
                total += sub_size
                count += sub_count
        except OSError:
            continue
    return total, count


def _make_category(cid: str, title: str, description: str, kind: str,
                   size: int, count: int, samples: list[str], **extra) -> dict:
    cat = {
        "id": cid, "title": title, "description": description,
        "kind": kind, "size": size, "count": count, "samples": samples,
        "targets": [], "clear_children": [], "recreate": [],
        "skip_names": set(), "clean_cmd": None,
    }
    cat.update(extra)
    return cat


def _cat_thumbnails() -> dict:
    root = Path.home() / ".cache" / "thumbnails"
    samples: list[str] = []
    size, count = _scan_tree(root, samples) if root.is_dir() else (0, 0)
    return _make_category(
        "thumbnails", _t("Thumbnail cache"),
        _t("Preview images generated by the file manager and image viewers."),
        "safe", size, count, samples,
        targets=[root], recreate=[root])


def _cat_browser() -> dict:
    samples: list[str] = []
    size = 0
    count = 0
    targets: list[Path] = []
    for root in _BROWSER_CACHE_ROOTS:
        if root.exists():
            targets.append(root)
            s, c = _scan_tree(root, samples)
            size += s
            count += c
    firefox_root = Path.home() / ".cache" / "mozilla" / "firefox"
    if firefox_root.is_dir():
        for cache2 in firefox_root.glob("*/cache2"):
            if cache2.is_dir() and cache2 not in targets:
                targets.append(cache2)
                s, c = _scan_tree(cache2, samples)
                size += s
                count += c
    return _make_category(
        "browser_cache", _t("Browser caches"),
        _t("Cached web content for Chrome, Edge, Brave, Chromium, Firefox and Librewolf. Close browsers before cleaning."),
        "safe", size, count, samples, targets=targets)


def _cat_user_cache() -> dict:
    root = Path.home() / ".cache"
    samples: list[str] = []
    size, count = _scan_excluding(root, _BROWSER_CACHE_TOP_NAMES, samples)
    return _make_category(
        "user_cache", _t("Application cache"),
        _t("Other applications' cache data under ~/.cache, excluding browser and thumbnail caches."),
        "safe", size, count, samples, skip_names=set(_BROWSER_CACHE_TOP_NAMES))


def _cat_trash() -> dict:
    files = Path.home() / ".local" / "share" / "Trash" / "files"
    info = Path.home() / ".local" / "share" / "Trash" / "info"
    samples: list[str] = []
    size = count = 0
    for directory in (files, info):
        if directory.is_dir():
            s, c = _scan_tree(directory, samples)
            size += s
            count += c
    return _make_category(
        "trash", _t("Trash"),
        _t("Files and metadata currently in the user's Trash."),
        "safe", size, count, samples, clear_children=[files, info],
        recreate=[files, info])


def _cat_crashes() -> dict:
    targets = [DATA_DIR / "crashes", Path("/var/crash")]
    try:
        targets.extend(sorted((Path.home() / ".cache").glob("*.crash")))
    except OSError:
        pass
    existing = [p for p in targets if p.exists()]
    samples: list[str] = []
    size = count = 0
    for target in existing:
        try:
            if target.is_file():
                size += target.stat().st_size
                count += 1
                samples.append(str(target))
            elif target.is_dir():
                s, c = _scan_tree(target, samples)
                size += s
                count += c
        except OSError:
            continue
    return _make_category(
        "crash_dumps", _t("Crash dumps"),
        _t("Collected application and system crash reports."),
        "safe", size, count, samples, targets=existing)


def _cat_package_cache(pm: str | None) -> dict:
    path = _PM_CACHE_PATHS.get(pm or "", Path("/nonexistent"))
    size = 0
    count = 0
    unknown = False
    samples: list[str] = []
    if path and path.exists():
        try:
            scanner = os.scandir(path)
            scanner.close()
        except PermissionError:
            unknown = True
        except OSError:
            unknown = True
        if not unknown:
            size, count = _scan_tree(path, samples)
    title = _t("Package manager cache")
    description = _t("Downloaded packages kept by {0}. Cleaning requires administrator privileges.").format(pm or "the package manager")
    cmd = _PM_CACHE_COMMANDS.get(pm or "")
    return _make_category(
        "package_cache", title, description, "system",
        -1 if unknown else size, -1 if unknown else count, samples,
        targets=[], clean_cmd=cmd or None, cache_path=path)


def _cat_system_logs() -> dict:
    size = 0
    got = False
    rc, out, _err = run_capture(["journalctl", "--disk-usage"], timeout=5)
    if rc == 0 and out:
        match = re.search(r"take up\s+([\d.,]+)\s*([KMGT]?)", out)
        if match:
            try:
                number = float(match.group(1).replace(",", "."))
            except ValueError:
                number = 0.0
            unit = match.group(2)
            factor = {"": 1, "K": 1024, "M": 1024 ** 2,
                      "G": 1024 ** 3, "T": 1024 ** 4}.get(unit, 1)
            size = int(number * factor)
            got = True
    samples: list[str] = []
    if not got:
        journal_dir = Path("/var/log/journal")
        if journal_dir.is_dir():
            size, _c = _scan_tree(journal_dir, samples)
    return _make_category(
        "system_logs", _t("System journals"),
        _t("systemd journal logs; vacuumed to the last 7 days with administrator privileges."),
        "system", size, 0, samples, count_text=_t("journal"),
        clean_cmd="sudo journalctl --vacuum-time=7d")


def scan_categories() -> list[dict]:
    """Scan every cleaner category. Gtk-free; safe to call from a service."""
    pm = detect_package_manager()
    return [
        _cat_thumbnails(),
        _cat_browser(),
        _cat_user_cache(),
        _cat_trash(),
        _cat_crashes(),
        _cat_package_cache(pm),
        _cat_system_logs(),
    ]


def _remove_any(path: Path) -> None:
    try:
        if path.is_symlink() or path.is_file():
            path.unlink()
        elif path.is_dir():
            shutil.rmtree(path, ignore_errors=False)
    except (OSError, shutil.Error):
        # Best-effort cleanup; locked/permission-denied files are skipped.
        pass


def clean_user_category(cat: dict) -> None:
    """Delete the user-owned files described by a safe category."""
    if cat["id"] == "user_cache":
        root = Path.home() / ".cache"
        skip = cat.get("skip_names") or set()
        if root.is_dir():
            try:
                children = list(root.iterdir())
            except OSError:
                children = []
            for child in children:
                if child.name in skip:
                    continue
                _remove_any(child)
        return
    for target in cat.get("targets", []):
        _remove_any(Path(target))
    for directory in cat.get("clear_children", []):
        directory = Path(directory)
        if directory.is_dir():
            try:
                children = list(directory.iterdir())
            except OSError:
                children = []
            for child in children:
                _remove_any(child)
    for directory in cat.get("recreate", []):
        try:
            Path(directory).mkdir(parents=True, exist_ok=True)
        except OSError:
            pass


def auto_clean() -> None:
    """Headless entry point used by the mira-cleaner systemd user timer.

    Only safe categories that are enabled in cleaner settings are touched.
    This function never creates a window and never calls Gtk widget code.
    """
    try:
        prefs = load_app_settings("cleaner", CLEANER_DEFAULTS)
        selections = prefs.get("categories")
        if not isinstance(selections, dict):
            selections = {}
        categories = scan_categories()
        cleaned: list[str] = []
        freed = 0
        for cat in categories:
            if cat.get("kind") != "safe":
                continue
            default_on = CLEANER_DEFAULT_SELECTION.get(cat["id"], False)
            if not bool(selections.get(cat["id"], default_on)):
                continue
            size = cat.get("size", 0)
            try:
                clean_user_category(cat)
                cleaned.append(cat["id"])
                if isinstance(size, int) and size > 0:
                    freed += size
            except OSError as exc:
                _cleaner_log(f"category {cat['id']} failed: {exc!r}")
        prefs["last_clean"] = time.time()
        save_app_settings("cleaner", prefs)
        _cleaner_log(
            "auto clean finished: "
            + (", ".join(cleaned) if cleaned else "nothing selected")
            + f"; about {human_size(freed)} reclaimed")
    except Exception as exc:  # noqa: BLE001 - service entry must never raise
        _cleaner_log(f"auto clean fatal error: {exc!r}")


def _cleaner_unit_text() -> str:
    apps_dir = Path(__file__).resolve().parents[1]
    python_bin = sys.executable or "python3"
    return (
        "[Unit]\n"
        "Description=MiraOS automatic cleaner\n\n"
        "[Service]\n"
        "Type=oneshot\n"
        f"Environment=PYTHONPATH={apps_dir}\n"
        f'ExecStart={python_bin} -c "from zde_apps.system_apps import auto_clean; auto_clean()"\n'
    )


def _cleaner_timer_text(frequency: str) -> str:
    calendar = frequency if frequency in ("daily", "weekly", "monthly") else "weekly"
    return (
        "[Unit]\n"
        "Description=MiraOS cleaner schedule\n\n"
        "[Timer]\n"
        f"OnCalendar={calendar}\n"
        "Persistent=true\n\n"
        "[Install]\n"
        "WantedBy=timers.target\n"
    )


def _systemd_user(args: list[str]) -> tuple[int, str]:
    rc, out, err = run_capture(["systemctl", "--user"] + args, timeout=10)
    return rc, (out or err)


def read_cleaner_timer() -> str:
    rc, out, _err = run_capture(
        ["systemctl", "--user", "list-timers", "mira-cleaner.timer",
         "--all", "--no-pager"], timeout=6)
    if rc != 0 or not out:
        return _t("Schedule not active.")
    for line in out.splitlines():
        if "mira-cleaner.timer" in line:
            tokens = line.split()
            if len(tokens) >= 6 and "n/a" not in line.lower():
                return " ".join(tokens[:6])
            return line.strip()[:140]
    return _t("Timer not scheduled yet.")


class CleanerApp:
    """Scan preview, selective cleaning and systemd schedule controller."""

    def __init__(self, win: Gtk.ApplicationWindow) -> None:
        self.win = win
        self._ = get_i18n().tr
        self.prefs = load_app_settings("cleaner", CLEANER_DEFAULTS)
        if not isinstance(self.prefs.get("categories"), dict):
            self.prefs["categories"] = dict(CLEANER_DEFAULT_SELECTION)
        if self.prefs.get("frequency") not in ("daily", "weekly", "monthly"):
            self.prefs["frequency"] = "weekly"
        self.categories: list[dict] = []
        self.rows: dict[str, dict] = {}
        self.scanning = False

        win.set_default_size(760, 680)
        self._build_ui()
        self.start_scan()
        self.refresh_timer_text()
        win.connect("close-request", self._on_close)

    def _on_close(self, _w) -> bool:
        return False

    # -------------------------------- UI ----------------------------------- #
    def _build_ui(self) -> None:
        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        root.set_margin_top(14)
        root.set_margin_bottom(14)
        root.set_margin_start(14)
        root.set_margin_end(14)
        self.win.set_child(root)

        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=16)
        root.append(header)
        titles = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
        titles.set_hexpand(True)
        header.append(titles)
        h1 = Gtk.Label(label=self._("System Cleaner"))
        h1.add_css_class("h1")
        h1.set_xalign(0.0)
        titles.append(h1)
        self.last_clean_label = dim_label("")
        self.last_clean_label.set_xalign(0.0)
        titles.append(self.last_clean_label)
        self._render_last_clean()

        reclaim_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        reclaim_box.set_halign(Gtk.Align.END)
        header.append(reclaim_box)
        cap = Gtk.Label(label=self._("Reclaimable"))
        cap.add_css_class("stat-label")
        cap.set_xalign(1.0)
        reclaim_box.append(cap)
        self.total_label = Gtk.Label(label="--")
        self.total_label.add_css_class("big")
        self.total_label.set_xalign(1.0)
        reclaim_box.append(self.total_label)

        self.scan_btn = text_icon_button(
            self._("Scan Now"), "view-refresh-symbolic",
            self._("Recalculate category sizes"), "primary")
        self.scan_btn.connect("clicked", lambda _b: self.start_scan())
        header.append(self.scan_btn)

        scroll = Gtk.ScrolledWindow()
        scroll.set_vexpand(True)
        root.append(scroll)
        self.cat_list = Gtk.ListBox()
        self.cat_list.set_selection_mode(Gtk.SelectionMode.NONE)
        self.cat_list.add_css_class("popover-list")
        scroll.set_child(self.cat_list)
        placeholder = Gtk.Label(label=self._("Scanning locations..."))
        placeholder.add_css_class("muted")
        placeholder.set_margin_top(30)
        self.cat_list.append(placeholder)

        # Action bar.
        action_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        action_bar.add_css_class("card")
        root.append(action_bar)
        self.selected_label = Gtk.Label(label="")
        self.selected_label.set_hexpand(True)
        self.selected_label.set_xalign(0.0)
        self.selected_label.add_css_class("row-title")
        action_bar.append(self.selected_label)
        self.clean_btn = text_icon_button(
            self._("Clean Selected"), "edit-delete-symbolic",
            self._("Delete the checked categories"), "danger")
        self.clean_btn.connect("clicked", self.clean_selected)
        action_bar.append(self.clean_btn)

        # Schedule card.
        schedule = make_card(8)
        root.append(schedule)
        top = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        schedule.append(top)
        sched_title = Gtk.Label(label=self._("Automatic cleaning schedule"))
        sched_title.add_css_class("row-title")
        sched_title.set_hexpand(True)
        sched_title.set_xalign(0.0)
        top.append(sched_title)
        self.schedule_switch = Gtk.Switch()
        self.schedule_switch.set_valign(Gtk.Align.CENTER)
        self.schedule_switch.set_active(bool(self.prefs.get("schedule_enabled")))
        self.schedule_switch.connect("state-set", self.on_schedule_state)
        top.append(self.schedule_switch)

        freq_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        schedule.append(freq_row)
        freq_caption = dim_label(self._("Frequency:"))
        freq_row.append(freq_caption)
        freq_seg, self.freq_set_active = make_segmented(
            [("daily", self._("Daily")), ("weekly", self._("Weekly")),
             ("monthly", self._("Monthly"))],
            self.prefs["frequency"], self.on_frequency_changed)
        freq_row.append(freq_seg)
        self.next_timer_label = dim_label("")
        self.next_timer_label.set_hexpand(True)
        self.next_timer_label.set_xalign(1.0)
        freq_row.append(self.next_timer_label)

        explanation = dim_label(self._(
            "When enabled, MiraOS automatically cleans the checked safe categories "
            "(thumbnails, browser/application caches, trash and crash dumps) using a "
            "systemd user timer. System categories always require confirmation here."))
        schedule.append(explanation)

        self.status_label = dim_label("")
        root.append(self.status_label)

    def _render_last_clean(self) -> None:
        ts = float(self.prefs.get("last_clean", 0) or 0)
        if ts > 0:
            when = datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M")
            self.last_clean_label.set_text(self._("Last cleaned: {0}").format(when))
        else:
            self.last_clean_label.set_text(self._("Never cleaned yet."))

    # ------------------------------- Scanning ------------------------------ #
    def start_scan(self, *_args) -> None:
        if self.scanning:
            return
        self.scanning = True
        self.scan_btn.set_sensitive(False)
        self.status_label.set_text(self._("Scanning sizes..."))

        def work():
            try:
                cats = scan_categories()
            except OSError:
                cats = []
            GLib.idle_add(self.render_categories, cats)

        threading.Thread(target=work, daemon=True).start()

    def render_categories(self, cats: list[dict]) -> bool:
        self.scanning = False
        self.scan_btn.set_sensitive(True)
        self.categories = cats
        self.rows = {}
        # Remove placeholder and old rows.
        while True:
            row = self.cat_list.get_row_at_index(0)
            if row is None:
                break
            self.cat_list.remove(row)

        for cat in cats:
            widget = self._build_category_row(cat)
            list_row = Gtk.ListBoxRow()
            list_row.set_child(widget)
            list_row.set_activatable(False)
            self.cat_list.append(list_row)
        self.status_label.set_text("")
        self.update_totals()
        return False

    def _selection_for(self, cat: dict) -> bool:
        selections = self.prefs.get("categories", {})
        if not isinstance(selections, dict):
            selections = {}
        return bool(selections.get(
            cat["id"], CLEANER_DEFAULT_SELECTION.get(cat["id"], False)))

    def _build_category_row(self, cat: dict) -> Gtk.Widget:
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        card.add_css_class("card")

        top = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        card.append(top)
        check = Gtk.CheckButton()
        check.set_active(self._selection_for(cat))
        check.set_valign(Gtk.Align.START)
        check.connect("toggled", lambda _b, cid=cat["id"]: self.on_check_changed(cid))
        top.append(check)

        icon_name = {
            "thumbnails": "image-x-generic-symbolic",
            "browser_cache": "network-wired-symbolic",
            "user_cache": "folder-symbolic",
            "trash": "user-trash-symbolic",
            "crash_dumps": "dialog-warning-symbolic",
            "package_cache": "package-x-generic-symbolic",
            "system_logs": "document-open-recent-symbolic",
        }.get(cat["id"], "folder-symbolic")
        icon = Gtk.Image.new_from_icon_name(icon_name)
        icon.set_pixel_size(22)
        icon.set_valign(Gtk.Align.START)
        top.append(icon)

        texts = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        texts.set_hexpand(True)
        top.append(texts)
        title_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        texts.append(title_row)
        title = Gtk.Label(label=cat["title"])
        title.add_css_class("row-title")
        title.set_xalign(0.0)
        title_row.append(title)
        if cat["kind"] == "system":
            badge = Gtk.Label(label=self._("Administrator"))
            badge.add_css_class("chip")
            badge.add_css_class("warn")
            title_row.append(badge)
        desc = Gtk.Label(label=cat["description"])
        desc.add_css_class("row-sub")
        desc.set_xalign(0.0)
        desc.set_wrap(True)
        texts.append(desc)

        metrics = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
        metrics.set_valign(Gtk.Align.START)
        top.append(metrics)
        size_text = self._("Unknown") if cat["size"] < 0 else human_size(cat["size"])
        size_lbl = Gtk.Label(label=size_text)
        size_lbl.add_css_class("mono")
        size_lbl.set_xalign(1.0)
        metrics.append(size_lbl)
        if cat.get("count_text"):
            count_lbl = Gtk.Label(label=str(cat["count_text"]))
        elif cat["count"] >= 0:
            count_lbl = Gtk.Label(label=self._("{0} files").format(cat["count"]))
        else:
            count_lbl = Gtk.Label(label=self._("needs admin scan"))
        count_lbl.add_css_class("dim-label")
        count_lbl.set_xalign(1.0)
        metrics.append(count_lbl)

        detail_btn = Gtk.Button()
        detail_btn.set_focus_on_click(False)
        detail_img = Gtk.Image.new_from_icon_name("pan-down-symbolic")
        detail_img.set_pixel_size(16)
        detail_btn.set_child(detail_img)
        detail_btn.add_css_class("flat")
        detail_btn.set_valign(Gtk.Align.START)
        top.append(detail_btn)

        revealer = Gtk.Revealer()
        card.append(revealer)
        details = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
        details.set_margin_start(34)
        revealer.set_child(details)
        if cat.get("clean_cmd"):
            cmd_caption = dim_label(self._("Cleanup command (runs in a visible terminal):"))
            details.append(cmd_caption)
            cmd = Gtk.Label(label=cat["clean_cmd"])
            cmd.add_css_class("mono")
            cmd.set_xalign(0.0)
            cmd.set_wrap(True)
            details.append(cmd)
        samples = cat.get("samples") or []
        for sample in samples[:6]:
            lbl = Gtk.Label(label=sample)
            lbl.add_css_class("dim-label")
            lbl.add_css_class("mono")
            lbl.set_xalign(0.0)
            lbl.set_ellipsize(Pango.EllipsizeMode.MIDDLE)
            lbl.set_tooltip_text(sample)
            details.append(lbl)
        if len(samples) > 6:
            more = dim_label(self._("... and {0} more").format(len(samples) - 6))
            details.append(more)
        if not samples and not cat.get("clean_cmd"):
            details.append(dim_label(self._("No files found.")))

        def toggle_details(_b):
            revealed = not revealer.get_reveal_child()
            revealer.set_reveal_child(revealed)
            detail_img.set_from_icon_name(
                "pan-up-symbolic" if revealed else "pan-down-symbolic")

        detail_btn.connect("clicked", toggle_details)

        self.rows[cat["id"]] = {
            "check": check, "size": size_lbl, "count": count_lbl,
            "revealer": revealer, "detail_image": detail_img, "cat": cat,
        }
        return card

    def on_check_changed(self, cid: str) -> None:
        selections = self.prefs.setdefault("categories", {})
        row = self.rows.get(cid)
        if row is not None:
            selections[cid] = row["check"].get_active()
        save_app_settings("cleaner", self.prefs)
        self.update_totals()

    def update_totals(self) -> None:
        total = 0
        selected_count = 0
        unknown_admin = False
        for cat in self.categories:
            row = self.rows.get(cat["id"])
            if row is None or not row["check"].get_active():
                continue
            selected_count += 1
            if cat["size"] < 0:
                unknown_admin = True
            else:
                total += int(cat["size"])
        self.total_label.set_text(human_size(total))
        if selected_count:
            text = self._("{0} categor{1} selected - {2}").format(
                selected_count,
                "y" if selected_count == 1 else "ies",
                human_size(total))
            if unknown_admin:
                text += "  +  " + self._("administrator tasks")
            self.selected_label.set_text(text)
            self.clean_btn.set_sensitive(True)
        else:
            self.selected_label.set_text(self._("Select categories to clean."))
            self.clean_btn.set_sensitive(False)

    # ------------------------------- Cleaning ------------------------------- #
    def _selected_categories(self) -> list[dict]:
        selected = []
        for cat in self.categories:
            row = self.rows.get(cat["id"])
            if row is not None and row["check"].get_active():
                selected.append(cat)
        return selected

    def clean_selected(self, _button) -> None:
        selected = self._selected_categories()
        if not selected:
            info_dialog(self.win, self._("Nothing selected"),
                        self._("Choose at least one category to clean."))
            return
        total = sum(int(c["size"]) for c in selected if c["size"] >= 0)
        names = "\n".join(f"- {c['title']}" for c in selected)
        has_system = any(c["kind"] == "system" for c in selected)
        body = names + "\n\n" + self._("Estimated reclaimable: {0}").format(human_size(total))
        if has_system:
            body += "\n" + self._("Administrator categories will open a terminal and may ask for your password.")
        confirm_dialog(
            self.win, self._("Clean selected categories?"), body,
            lambda: self.perform_clean(selected),
            yes_label=self._("Clean"), destructive=True)

    def perform_clean(self, selected: list[dict]) -> None:
        self.clean_btn.set_sensitive(False)
        self.scan_btn.set_sensitive(False)
        self.status_label.set_text(self._("Cleaning selected files..."))
        system_commands: list[str] = []

        def work():
            errors = 0
            for cat in selected:
                if cat["kind"] == "system":
                    if cat.get("clean_cmd"):
                        system_commands.append(cat["clean_cmd"])
                    continue
                try:
                    clean_user_category(cat)
                except OSError:
                    errors += 1
            GLib.idle_add(self._clean_finished, system_commands, errors)

        threading.Thread(target=work, daemon=True).start()

    def _clean_finished(self, system_commands: list[str], errors: int) -> bool:
        if system_commands:
            run_foot(" ; ".join(system_commands))
        self.prefs["last_clean"] = time.time()
        save_app_settings("cleaner", self.prefs)
        self._render_last_clean()
        if errors:
            self.status_label.set_text(
                self._("Cleaning finished with {0} skipped location(s).").format(errors))
        else:
            self.status_label.set_text(self._("Cleaning complete. Refreshing sizes..."))
        self.scan_btn.set_sensitive(True)
        self.start_scan()
        if system_commands:
            GLib.timeout_add_seconds(4, self.start_scan)
        return False

    # ------------------------------- Schedule ------------------------------ #
    def on_schedule_state(self, switch: Gtk.Switch, state: bool) -> bool:
        # Returning False lets the switch animate to the requested state.
        self.prefs["schedule_enabled"] = bool(state)
        save_app_settings("cleaner", self.prefs)
        if state:
            self.install_schedule()
        else:
            self.remove_schedule()
        return False

    def on_frequency_changed(self, frequency: str) -> None:
        self.prefs["frequency"] = frequency
        save_app_settings("cleaner", self.prefs)
        if self.prefs.get("schedule_enabled"):
            self.install_schedule()

    def install_schedule(self) -> None:
        frequency = self.prefs.get("frequency", "weekly")
        self.status_label.set_text(self._("Updating systemd timer..."))

        def work():
            error = ""
            try:
                CONFIG_DIR.mkdir(parents=True, exist_ok=True)
                (CONFIG_DIR / "mira-cleaner.service").write_text(
                    _cleaner_unit_text(), encoding="utf-8")
                (CONFIG_DIR / "mira-cleaner.timer").write_text(
                    _cleaner_timer_text(frequency), encoding="utf-8")
                rc, out = _systemd_user(["daemon-reload"])
                if rc != 0:
                    error = out
                rc, out = _systemd_user(["enable", "--now", "mira-cleaner.timer"])
                if rc != 0 and not error:
                    error = out
            except OSError as exc:
                error = str(exc)
            next_text = read_cleaner_timer()
            GLib.idle_add(self._schedule_updated, not error, error, next_text)

        threading.Thread(target=work, daemon=True).start()

    def remove_schedule(self) -> None:
        def work():
            _systemd_user(["disable", "--now", "mira-cleaner.timer"])
            next_text = read_cleaner_timer()
            GLib.idle_add(self._schedule_updated, True, "", next_text)

        threading.Thread(target=work, daemon=True).start()

    def refresh_timer_text(self) -> None:
        def work():
            text = read_cleaner_timer()
            GLib.idle_add(lambda: self.next_timer_label.set_text(text) or False)

        threading.Thread(target=work, daemon=True).start()

    def _schedule_updated(self, ok: bool, error: str, next_text: str) -> bool:
        self.next_timer_label.set_text(next_text)
        if ok:
            self.status_label.set_text(self._("Schedule updated."))
        else:
            self.status_label.set_text(
                self._("Could not update systemd timer: {0}").format(error[:120]))
        return False


def build_cleaner(win: Gtk.ApplicationWindow, _app) -> None:
    """Build the MiraOS System Cleaner."""
    CleanerApp(win)

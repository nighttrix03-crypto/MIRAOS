"""MiraOS Terminal — a pro tabbed and split-pane terminal emulator.

The VT parsing is handled by a vendored copy of pyte (apps/zde_apps/_vendor)
so the application works on the live ISO without extra packages. Rendering is
a custom GTK4 widget: a cell grid painted with GtkSnapshot + Pango, driven by
an async PTY master watch. Every terminal tab owns one shell process; closing
all tabs exits the application completely (no background daemon).
"""

from __future__ import annotations

import fcntl
import os
import pty
import re
import struct
import subprocess
import sys
import termios
import time
from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
gi.require_version("Pango", "1.0")
gi.require_version("Graphene", "1.0")
from gi.repository import Gdk, GLib, Graphene, Gtk, Pango  # noqa: E402

# Make the vendored pyte/wcwidth importable in both source and installed trees.
_VENDOR = Path(__file__).resolve().parent / "_vendor"
if _VENDOR.is_dir() and str(_VENDOR) not in sys.path:
    sys.path.insert(0, str(_VENDOR))

import pyte  # noqa: E402

from .common import (  # noqa: E402
    bind_keys,
    get_i18n,
    icon_button,
    load_app_settings,
    make_preferences_window,
    save_app_settings,
    shortcuts_window,
    text_icon_button,
)

_ = get_i18n().tr

APP_NAME = "terminal"

# --------------------------------------------------------------------------- #
# Color schemes (background, foreground, cursor and the 16 ANSI colors).
# --------------------------------------------------------------------------- #
SCHEMES: dict[str, dict] = {
    "mira-dark": {
        "label": "Mira Dark",
        "bg": "#0b0e17", "fg": "#e7ebf5", "cursor": "#89b4fa",
        "palette": [
            "#1b1e2b", "#f38ba8", "#a6e3a1", "#f9e2af", "#89b4fa", "#f5c2e7",
            "#94e2d5", "#cdd6f4", "#585b70", "#f38ba8", "#a6e3a1", "#f9e2af",
            "#89b4fa", "#f5c2e7", "#94e2d5", "#ffffff",
        ],
    },
    "catppuccin-mocha": {
        "label": "Catppuccin Mocha",
        "bg": "#1e1e2e", "fg": "#cdd6f4", "cursor": "#f5e0dc",
        "palette": [
            "#45475a", "#f38ba8", "#a6e3a1", "#f9e2af", "#89b4fa", "#f5c2e7",
            "#94e2d5", "#bac2de", "#585b70", "#f38ba8", "#a6e3a1", "#f9e2af",
            "#89b4fa", "#f5c2e7", "#94e2d5", "#a6adc8",
        ],
    },
    "dracula": {
        "label": "Dracula",
        "bg": "#282a36", "fg": "#f8f8f2", "cursor": "#f8f8f2",
        "palette": [
            "#21222c", "#ff5555", "#50fa7b", "#f1fa8c", "#bd93f9", "#ff79c6",
            "#8be9fd", "#f8f8f2", "#6272a4", "#ff6e6e", "#69ff94", "#ffffa5",
            "#d6acff", "#ff92df", "#a4ffff", "#ffffff",
        ],
    },
    "solarized-dark": {
        "label": "Solarized Dark",
        "bg": "#002b36", "fg": "#839496", "cursor": "#93a1a1",
        "palette": [
            "#073642", "#dc322f", "#859900", "#b58900", "#268bd2", "#d33682",
            "#2aa198", "#eee8d5", "#002b36", "#cb4b16", "#586e75", "#657b83",
            "#839496", "#6c71c4", "#93a1a1", "#fdf6e3",
        ],
    },
    "nord": {
        "label": "Nord",
        "bg": "#2e3440", "fg": "#d8dee9", "cursor": "#88c0d0",
        "palette": [
            "#3b4252", "#bf616a", "#a3be8c", "#ebcb8b", "#81a1c1", "#b48ead",
            "#88c0d0", "#e5e9f0", "#4c566a", "#bf616a", "#a3be8c", "#ebcb8b",
            "#81a1c1", "#b48ead", "#8fbcbb", "#eceff4",
        ],
    },
    "mira-light": {
        "label": "Mira Light",
        "bg": "#f4f6fb", "fg": "#1c2333", "cursor": "#3b6fe0",
        "palette": [
            "#e6e9f2", "#d12f4b", "#1f9d55", "#b8860b", "#2563eb", "#a21caf",
            "#0e7490", "#334155", "#94a3b8", "#e11d48", "#16a34a", "#ca8a04",
            "#3b82f6", "#c026d3", "#0891b2", "#0f172a",
        ],
    },
}

def _preferred_mono() -> str:
    """Pick the best installed monospace family (ISO ships JetBrains Mono)."""
    for family in ("JetBrains Mono", "Fira Code", "Cascadia Code"):
        try:
            out = subprocess.run(
                ["fc-match", "-f", "%{family}", family],
                capture_output=True, text=True, timeout=1,
            ).stdout.strip().split(",")[0]
            if out.lower() == family.lower():
                return family
        except (OSError, subprocess.SubprocessError):
            pass
    return "Monospace"


DEFAULTS = {
    "font_family": _preferred_mono(),
    "font_size": 11,
    "scheme": "mira-dark",
    "cursor": "block",          # block | beam | underline
    "opacity": 1.0,
    "scrollback": 5000,
    "shell": "",                # empty = $SHELL or /bin/bash
}

# pyte color tokens -> ANSI palette index.
_NAMED_COLORS = {
    "black": 0, "red": 1, "green": 2, "brown": 3, "yellow": 3,
    "blue": 4, "magenta": 5, "cyan": 6, "white": 7,
    "brightblack": 8, "brightred": 9, "brightgreen": 10,
    "brightbrown": 11, "brightyellow": 11, "brightblue": 12,
    "brightmagenta": 13, "bfightmagenta": 13,  # upstream pyte typo guard
    "brightcyan": 14, "brightwhite": 15,
}

_RGBA_CACHE: dict[str, Gdk.RGBA] = {}


def _rgba(hex_color: str, alpha: float = 1.0) -> Gdk.RGBA:
    key = f"{hex_color}:{alpha:.3f}"
    cached = _RGBA_CACHE.get(key)
    if cached is not None:
        return cached
    rgba = Gdk.RGBA()
    rgba.parse(hex_color)
    rgba.alpha = max(0.05, min(1.0, alpha))
    _RGBA_CACHE[key] = rgba
    return rgba


def _resolve_color(token: str | None, scheme: dict, fallback: str) -> Gdk.RGBA:
    if not token or token == "default":
        return _rgba(fallback)
    if token in _NAMED_COLORS:
        return _rgba(scheme["palette"][_NAMED_COLORS[token]])
    if re.fullmatch(r"[0-9a-fA-F]{6}", token):
        return _rgba("#" + token)
    if token.isdigit():
        idx = int(token)
        if 0 <= idx < 16:
            return _rgba(scheme["palette"][idx])
    return _rgba(fallback)


# --------------------------------------------------------------------------- #
# PTY + VT core (no GTK widgets here except the GLib IO watch).
# --------------------------------------------------------------------------- #
class TerminalCore:
    def __init__(self, cols: int, rows: int, scrollback: int, shell: str, cwd: str):
        self.cols = cols
        self.rows = rows
        self.screen = pyte.HistoryScreen(cols, rows, history=scrollback)
        self.stream = pyte.Stream(self.screen)
        self.alt_screen = False
        self.fd = -1
        self.pid = -1
        self.exited = False
        self._watch_tag = 0
        self._on_data = None
        self._open(shell, cwd, cols, rows)

    def _open(self, shell: str, cwd: str, cols: int, rows: int) -> None:
        shell_path = shell or os.environ.get("SHELL") or "/bin/bash"
        try:
            pid, fd = pty.fork()
        except OSError:
            # Last-resort fallback: run /bin/sh without a PTY pair failure.
            pid, fd = pty.fork()
        if pid == 0:  # Child: become the shell session leader.
            try:
                os.chdir(cwd)
            except OSError:
                os.chdir(os.path.expanduser("~"))
            env = dict(os.environ)
            env["TERM"] = "xterm-256color"
            env["COLORTERM"] = "truecolor"
            env.setdefault("LANG", "C.UTF-8")
            argv = [shell_path, "-l"]
            try:
                os.execvpe(shell_path, argv, env)
            except OSError:
                os.execvpe("/bin/sh", ["/bin/sh", "-l"], env)
            os._exit(127)
        self.pid = pid
        self.fd = fd
        self._set_winsize(cols, rows)
        flags = fcntl.fcntl(fd, fcntl.F_GETFL)
        fcntl.fcntl(fd, fcntl.F_SETFL, flags | os.O_NONBLOCK)

    def attach_watch(self, on_data) -> None:
        self._on_data = on_data
        self._watch_tag = GLib.io_add_watch(
            self.fd,
            GLib.IOCondition.IN | GLib.IOCondition.HUP | GLib.IOCondition.ERR,
            self._readable,
        )

    def _readable(self, fd, condition) -> bool:
        data = b""
        try:
            while True:
                chunk = os.read(fd, 65536)
                if not chunk:
                    break
                data += chunk
        except BlockingIOError:
            pass
        except OSError:
            self.exited = True
        if data:
            # Feed the VT emulator first, then ask the view to repaint.
            self.feed(data)
            if self._on_data:
                self._on_data(data)
        if condition & (GLib.IOCondition.HUP | GLib.IOCondition.ERR):
            # Drain remaining bytes, then mark the shell gone.
            if not self.exited:
                try:
                    rest = os.read(fd, 65536)
                    if rest:
                        self.feed(rest)
                        if self._on_data:
                            self._on_data(rest)
                except OSError:
                    pass
            self.exited = True
            if self._on_data:
                self._on_data(b"")  # explicit wake so the view repaints
            return False
        return True

    def feed(self, data: bytes) -> None:
        text = data.decode("utf-8", "replace")
        # pyte 0.8.2 does not expose alt-buffer state, so track the common
        # private-mode switches ourselves for correct scrollback behaviour.
        if "\x1b[?1049h" in text or "\x1b[?1047h" in text or "\x1b[?47h" in text:
            self.alt_screen = True
        if "\x1b[?1049l" in text or "\x1b[?1047l" in text or "\x1b[?47l" in text:
            self.alt_screen = False
        try:
            self.stream.feed(text)
        except Exception:
            # A malformed escape sequence must never kill the terminal.
            pass

    def write(self, data: bytes) -> None:
        if self.fd < 0 or self.exited:
            return
        try:
            os.write(self.fd, data)
        except OSError:
            pass

    def _set_winsize(self, cols: int, rows: int) -> None:
        if self.fd < 0:
            return
        try:
            fcntl.ioctl(self.fd, termios.TIOCSWINSZ,
                        struct.pack("HHHH", rows, cols, 0, 0))
        except OSError:
            pass

    def resize(self, cols: int, rows: int) -> None:
        cols = max(20, cols)
        rows = max(4, rows)
        if cols == self.cols and rows == self.rows:
            return
        self.cols, self.rows = cols, rows
        try:
            self.screen.resize(lines=rows, columns=cols)
        except TypeError:
            self.screen.resize(rows, cols)
        self._set_winsize(cols, rows)

    def close(self) -> None:
        if self._watch_tag:
            GLib.source_remove(self._watch_tag)
            self._watch_tag = 0
        if self.pid > 0:
            try:
                os.kill(self.pid, 15)
            except OSError:
                pass
            GLib.timeout_add(400, self._kill_hard)
        if self.fd >= 0:
            try:
                os.close(self.fd)
            except OSError:
                pass
            self.fd = -1

    def _kill_hard(self) -> bool:
        if self.pid > 0:
            try:
                os.kill(self.pid, 9)
                os.waitpid(self.pid, os.WNOHANG)
            except OSError:
                pass
        return False

    def foreground_name(self) -> str:
        try:
            pgid = os.tcgetpgrp(self.fd)
            comm = Path(f"/proc/{pgid}/comm").read_text().strip()
            return comm or "shell"
        except (OSError, ValueError):
            return "shell"

    # -- Composed scrollback + visible grid helpers ----------------------- #
    @property
    def history_len(self) -> int:
        return len(self.screen.history.top)

    @property
    def total_lines(self) -> int:
        return self.history_len + self.rows

    def line_at(self, abs_index: int):
        top = self.screen.history.top
        if abs_index < len(top):
            return top[abs_index]
        y = abs_index - len(top)
        return self.screen.buffer[y]

    def line_text(self, abs_index: int) -> str:
        row = self.line_at(abs_index)
        cols = self.cols
        return "".join(row[x].data for x in range(cols)).rstrip()


# --------------------------------------------------------------------------- #
# Custom cell-grid widget.
# --------------------------------------------------------------------------- #
class TerminalView(Gtk.Widget):
    def __init__(self, tab, core: TerminalCore, prefs: dict):
        super().__init__()
        self.tab = tab
        self.core = core
        self.prefs = prefs
        self.set_focusable(True)
        self.set_can_focus(True)
        self.set_hexpand(True)
        self.set_vexpand(True)
        self.set_size_request(520, 300)

        self.pad = 10
        self.cell_w = 8.0
        self.cell_h = 16.0
        self.font_desc = Pango.FontDescription()
        self._calc_font()

        self.view_offset = 0
        self.sel_anchor: tuple[int, int] | None = None  # (absolute line, col)
        self.sel_end: tuple[int, int] | None = None
        self.selecting = False
        self.cursor_on = True
        self._blink_id = GLib.timeout_add(530, self._blink_tick)

        key_ctrl = Gtk.EventControllerKey()
        key_ctrl.connect("key-pressed", self._on_key_pressed)
        self.add_controller(key_ctrl)

        focus = Gtk.EventControllerFocus()
        focus.connect("enter", lambda _c: setattr(self.tab, "focused", self))
        self.add_controller(focus)

        click = Gtk.GestureClick()
        click.connect("pressed", self._on_pressed)
        click.connect("released", self._on_released)
        self.add_controller(click)

        drag = Gtk.GestureDrag()
        drag.connect("drag-begin", self._on_drag_begin)
        drag.connect("drag-update", self._on_drag_update)
        self.add_controller(drag)
        self._drag_start = (0.0, 0.0)

        scroll = Gtk.EventControllerScroll.new(
            Gtk.EventControllerScrollFlags.VERTICAL)
        scroll.connect("scroll", self._on_scroll)
        self.add_controller(scroll)

        menu = Gtk.GestureClick()
        menu.set_button(3)
        menu.connect("pressed", self._on_right_click)
        self.add_controller(menu)

        core.attach_watch(self._on_core_data)

    # -- Fonts / geometry -------------------------------------------------- #
    def _calc_font(self) -> None:
        ctx = self.get_pango_context()
        family = str(self.prefs.get("font_family", DEFAULTS["font_family"]))
        size = int(self.prefs.get("font_size", DEFAULTS["font_size"]))
        desc = Pango.FontDescription.from_string(f"{family} {size}")
        metrics = ctx.get_metrics(desc, None)
        cw = metrics.get_approximate_digit_width() / Pango.SCALE
        ch = (metrics.get_ascent() + metrics.get_descent()) / Pango.SCALE
        self.cell_w = max(6.0, cw)
        self.cell_h = max(11.0, ch + 2.0)
        self.font_desc = desc

    def apply_prefs(self, prefs: dict) -> None:
        self.prefs = prefs
        self._calc_font()
        self.queue_draw()

    def do_size_allocate(self, width: int, height: int, baseline: int) -> None:
        cols = max(20, int((width - 2 * self.pad) // self.cell_w))
        rows = max(4, int((height - 2 * self.pad) // self.cell_h))
        if cols != self.core.cols or rows != self.core.rows:
            self.core.resize(cols, rows)
        self.queue_draw()

    def _blink_tick(self) -> bool:
        self.cursor_on = not self.cursor_on
        self.queue_draw()
        return True

    def stop_blink(self) -> None:
        if self._blink_id:
            GLib.source_remove(self._blink_id)
            self._blink_id = 0

    def _on_core_data(self, _data: bytes) -> None:
        # Data was already fed by the tab owner? The core feeds itself from the
        # watch; keep this hook for future per-view status updates.
        self.queue_draw()

    # -- Coordinate helpers ------------------------------------------------ #
    def _visible_base(self) -> int:
        if self.core.alt_screen:
            return self.core.history_len
        return self.core.total_lines - self.core.rows - self.view_offset

    def _cell_at(self, x: float, y: float) -> tuple[int, int]:
        col = int((x - self.pad) // self.cell_w)
        slot = int((y - self.pad) // self.cell_h)
        col = max(0, min(self.core.cols - 1, col))
        slot = max(0, min(self.core.rows - 1, slot))
        return self._visible_base() + slot, col

    def _clamp_offset(self) -> None:
        max_off = max(0, self.core.history_len)
        self.view_offset = max(0, min(max_off, self.view_offset))

    # -- Selection --------------------------------------------------------- #
    def _selection_rect(self):
        if not self.sel_anchor or not self.sel_end:
            return None
        (l1, c1), (l2, c2) = self.sel_anchor, self.sel_end
        if (l1, c1) > (l2, c2):
            (l1, c1), (l2, c2) = (l2, c2), (l1, c1)
        return l1, c1, l2, c2

    def _selected_text(self) -> str:
        rect = self._selection_rect()
        if not rect:
            return ""
        l1, c1, l2, c2 = rect
        pieces = []
        for li in range(l1, l2 + 1):
            try:
                text = self.core.line_text(li)
            except (IndexError, KeyError):
                continue
            if li == l1 and li == l2:
                pieces.append(text[c1:c2 + 1])
            elif li == l1:
                pieces.append(text[c1:])
            elif li == l2:
                pieces.append(text[:c2 + 1])
            else:
                pieces.append(text)
        return "\n".join(pieces).rstrip()

    def _copy_selection(self) -> None:
        text = self._selected_text()
        if not text:
            return
        provider = Gdk.ContentProvider.new_for_bytes(
            "text/plain;charset=utf-8", GLib.Bytes.new(text.encode("utf-8")))
        display = Gdk.Display.get_default()
        if display:
            display.get_clipboard().set(provider)

    def _paste_clipboard(self) -> None:
        display = Gdk.Display.get_default()
        if not display:
            return
        clipboard = display.get_clipboard()

        def done(cb, result):
            try:
                text = cb.read_text_finish(result)
            except GLib.Error:
                return
            if text:
                self.core.write(text.encode("utf-8"))

        clipboard.read_text_async(None, done)

    def select_all(self) -> None:
        h = self.core.history_len
        self.sel_anchor = (h, 0)
        self.sel_end = (self.core.total_lines - 1, self.core.cols - 1)
        self.view_offset = 0
        self.queue_draw()

    def clear_scrollback(self) -> None:
        try:
            self.core.screen.history.top.clear()
        except Exception:
            pass
        self.view_offset = 0
        self.queue_draw()

    # -- Pointer controllers ---------------------------------------------- #
    def _on_pressed(self, gesture, n_press, x, y) -> None:
        self.grab_focus()
        if gesture.get_button() != 1:
            return
        line, col = self._cell_at(x, y)
        if n_press == 2:
            row_text = self.core.line_text(line)
            start = col
            end = col
            word_chars = re.compile(r"[A-Za-z0-9_./\-~]")
            while start > 0 and word_chars.fullmatch(row_text[start - 1] or " "):
                start -= 1
            while end < len(row_text) - 1 and word_chars.fullmatch(row_text[end + 1] or " "):
                end += 1
            self.sel_anchor = (line, start)
            self.sel_end = (line, end)
        else:
            self.sel_anchor = (line, col)
            self.sel_end = (line, col)
        self.selecting = True
        self.queue_draw()

    def _on_released(self, _gesture, _n, _x, _y) -> None:
        self.selecting = False

    def _on_drag_begin(self, _gesture, x, y) -> None:
        self._drag_start = (x, y)
        line, col = self._cell_at(x, y)
        self.sel_anchor = (line, col)
        self.sel_end = (line, col)
        self.selecting = True

    def _on_drag_update(self, gesture, ox, oy) -> None:
        sx, sy = self._drag_start
        line, col = self._cell_at(sx + ox, sy + oy)
        self.sel_end = (line, col)
        self.queue_draw()

    def _on_scroll(self, _ctrl, _dx, dy) -> bool:
        if self.core.alt_screen:
            return Gdk.EVENT_STOP
        self.view_offset += int(dy * 3)
        self._clamp_offset()
        self.queue_draw()
        return Gdk.EVENT_STOP

    def _on_right_click(self, gesture, _n, x, y) -> None:
        menu = Gtk.Popover()
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        box.add_css_class("popover-list")
        menu.set_child(box)
        menu.set_has_arrow(False)

        def add(label, icon, cb):
            b = text_icon_button(label, icon, style="ghost")
            b.set_halign(Gtk.Align.FILL)
            b.connect("clicked", lambda _b: (cb(), menu.popdown()))
            box.append(b)

        add(_("Copy"), "edit-copy-symbolic", self._copy_selection)
        add(_("Paste"), "edit-paste-symbolic", self._paste_clipboard)
        add(_("Select All"), "edit-select-all-symbolic", self.select_all)
        add(_("Clear Scrollback"), "edit-clear-symbolic", self.clear_scrollback)
        box.append(Gtk.Separator())
        add(_("Split Right"), "view-columns-symbolic",
            lambda: self.tab.app.split_tab(self.tab, Gtk.Orientation.HORIZONTAL))
        add(_("Split Down"), "view-split-vertical-symbolic",
            lambda: self.tab.app.split_tab(self.tab, Gtk.Orientation.VERTICAL))
        add(_("Close Pane"), "window-close-symbolic",
            lambda: self.tab.app.close_view(self.tab, self))
        menu.set_parent(self)
        rect = Gdk.Rectangle()
        rect.x, rect.y, rect.width, rect.height = int(x), int(y), 1, 1
        menu.set_pointing_to(rect)
        menu.popup()

    # -- Keyboard ---------------------------------------------------------- #
    def _on_key_pressed(self, _ctrl, keyval, _keycode, state) -> bool:
        state_i = int(state)
        ctrl = bool(state_i & int(Gdk.ModifierType.CONTROL_MASK))
        shift = bool(state_i & int(Gdk.ModifierType.SHIFT_MASK))
        alt = bool(state_i & int(Gdk.ModifierType.ALT_MASK))

        # Combos owned by the window (tabs/splits/search/font) must propagate.
        k = Gdk.keyval_to_lower(keyval)
        global_combos = (
            ctrl and shift and k in (
                Gdk.KEY_t, Gdk.KEY_w, Gdk.KEY_f, Gdk.KEY_r, Gdk.KEY_d),
            ctrl and not shift and k in (Gdk.KEY_equal, Gdk.KEY_minus, Gdk.KEY_0),
            ctrl and shift and k == Gdk.KEY_equal,
            keyval == Gdk.KEY_F1,
        )
        if any(global_combos):
            return Gdk.EVENT_PROPAGATE

        # Terminal-local clipboard/scrollback combos.
        if ctrl and shift and k == Gdk.KEY_c:
            self._copy_selection()
            return Gdk.EVENT_STOP
        if ctrl and shift and k == Gdk.KEY_v:
            self._paste_clipboard()
            return Gdk.EVENT_STOP
        if (keyval == Gdk.KEY_Insert and ctrl) or (shift and keyval == Gdk.KEY_Insert):
            if ctrl:
                self._copy_selection()
            else:
                self._paste_clipboard()
            return Gdk.EVENT_STOP
        if shift and keyval in (Gdk.KEY_Page_Up, Gdk.KEY_Page_Down):
            step = self.core.rows - 2
            self.view_offset += step if keyval == Gdk.KEY_Page_Up else -step
            self._clamp_offset()
            self.queue_draw()
            return Gdk.EVENT_STOP
        if ctrl and shift and k == Gdk.KEY_a:
            self.select_all()
            return Gdk.EVENT_STOP

        if self.core.exited:
            self.tab.app.close_tab(self.tab)
            return Gdk.EVENT_STOP

        data = self._key_to_bytes(keyval, ctrl, shift, alt)
        if data is not None:
            self.core.write(data)
            self.view_offset = 0
            self.queue_draw()
        return Gdk.EVENT_STOP

    def _key_to_bytes(self, keyval: int, ctrl: bool, shift: bool, alt: bool):
        # Control-key combinations map to C0 bytes.
        if ctrl and not alt:
            k = Gdk.keyval_to_lower(keyval)
            if Gdk.KEY_a <= k <= Gdk.KEY_z:
                return bytes([k - Gdk.KEY_a + 1])
            if k == Gdk.KEY_space:
                return b"\x00"
            if keyval == Gdk.KEY_bracketleft:
                return b"\x1b"
            if keyval == Gdk.KEY_backslash:
                return b"\x1c"
            if keyval == Gdk.KEY_bracketright:
                return b"\x1d"

        special = {
            Gdk.KEY_Return: b"\r",
            Gdk.KEY_KP_Enter: b"\r",
            Gdk.KEY_BackSpace: b"\x7f",
            Gdk.KEY_Tab: b"\t",
            Gdk.KEY_Escape: b"\x1b",
            Gdk.KEY_Delete: b"\x1b[3~",
            Gdk.KEY_Insert: b"\x1b[2~",
            Gdk.KEY_Home: b"\x1b[H",
            Gdk.KEY_End: b"\x1b[F",
            Gdk.KEY_Up: b"\x1b[A",
            Gdk.KEY_Down: b"\x1b[B",
            Gdk.KEY_Right: b"\x1b[C",
            Gdk.KEY_Left: b"\x1b[D",
            Gdk.KEY_Page_Up: b"\x1b[5~",
            Gdk.KEY_Page_Down: b"\x1b[6~",
            Gdk.KEY_F1: b"\x1bOP", Gdk.KEY_F2: b"\x1bOQ",
            Gdk.KEY_F3: b"\x1bOR", Gdk.KEY_F4: b"\x1bOS",
            Gdk.KEY_F5: b"\x1b[15~", Gdk.KEY_F6: b"\x1b[17~",
            Gdk.KEY_F7: b"\x1b[18~", Gdk.KEY_F8: b"\x1b[19~",
            Gdk.KEY_F9: b"\x1b[20~", Gdk.KEY_F10: b"\x1b[21~",
            Gdk.KEY_F11: b"\x1b[23~", Gdk.KEY_F12: b"\x1b[24~",
        }
        if keyval in special:
            seq = special[keyval]
            return (b"\x1b" + seq) if alt else seq

        uni = Gdk.keyval_to_unicode(keyval)
        if uni and uni >= 32:
            ch = chr(uni).encode("utf-8")
            if alt:
                return b"\x1b" + ch
            return ch
        return None

    # -- Painting ---------------------------------------------------------- #
    def do_snapshot(self, snapshot) -> None:
        w, h = self.get_width(), self.get_height()
        scheme = SCHEMES.get(self.prefs.get("scheme"), SCHEMES["mira-dark"])
        bg = _rgba(scheme["bg"], float(self.prefs.get("opacity", 1.0)))
        snapshot.append_color(bg, self._rect(0, 0, w, h))

        if w < 40 or h < 40:
            return

        cols, rows = self.core.cols, self.core.rows
        base = self._visible_base()
        sel = self._selection_rect()

        # Selection + per-cell background passes.
        for slot in range(rows):
            abs_idx = base + slot
            try:
                row = self.core.line_at(abs_idx)
            except (IndexError, KeyError):
                continue
            y = self.pad + slot * self.cell_h
            for x in range(cols):
                cell = row[x]
                cx = self.pad + x * self.cell_w
                cell_bg = cell.bg if cell.bg not in (None, "default") else None
                if cell.reverse:
                    cell_bg = cell.fg if cell.fg not in (None, "default") else scheme["fg"]
                if cell_bg:
                    color = _resolve_color(cell_bg, scheme, scheme["bg"])
                    snapshot.append_color(color, self._rect(cx, y, self.cell_w + 0.6, self.cell_h))
                if sel:
                    l1, c1, l2, c2 = sel
                    if l1 <= abs_idx <= l2:
                        in_sel = True
                        if abs_idx == l1 and x < c1:
                            in_sel = False
                        if abs_idx == l2 and x > c2:
                            in_sel = False
                        if in_sel:
                            sel_color = _rgba(scheme["cursor"], 0.30)
                            snapshot.append_color(
                                sel_color, self._rect(cx, y, self.cell_w + 0.6, self.cell_h))

        # Text runs grouped by style.
        for slot in range(rows):
            abs_idx = base + slot
            try:
                row = self.core.line_at(abs_idx)
            except (IndexError, KeyError):
                continue
            y = self.pad + slot * self.cell_h
            run_text = ""
            run_style = None
            run_x = 0

            def flush():
                nonlocal run_text, run_style, run_x
                if not run_text:
                    return
                fg_token, bold, italic, underline = run_style
                fg = _resolve_color(fg_token, scheme, scheme["fg"])
                layout = Pango.Layout(self.get_pango_context())
                layout.set_font_description(self.font_desc)
                layout.set_text(run_text, -1)
                attrs = Pango.AttrList()
                if bold:
                    attrs.insert(Pango.attr_weight_new(Pango.Weight.BOLD))
                if italic:
                    attrs.insert(Pango.attr_style_new(Pango.Style.ITALIC))
                if underline:
                    attrs.insert(Pango.attr_underline_new(Pango.Underline.SINGLE))
                if bold or italic or underline:
                    layout.set_attributes(attrs)
                snapshot.save()
                p = Graphene.Point()
                p.x = self.pad + run_x * self.cell_w
                p.y = y
                snapshot.translate(p)
                snapshot.append_layout(layout, fg)
                snapshot.restore()
                run_text = ""

            for x in range(cols + 1):
                if x < cols:
                    cell = row[x]
                    style = (cell.fg, bool(cell.bold),
                             bool(getattr(cell, "italics", False)),
                             bool(getattr(cell, "underscore", False)))
                    ch = cell.data or " "
                else:
                    style = None
                    ch = ""
                if style != run_style or x == cols:
                    flush()
                    if x < cols:
                        run_style = style
                        run_x = x
                        run_text = ch
                else:
                    run_text += ch
            flush()

        # Cursor.
        if self.view_offset == 0 and not self.core.exited and self.cursor_on:
            cx = self.pad + self.core.screen.cursor.x * self.cell_w
            cy = self.pad + self.core.screen.cursor.y * self.cell_h
            shape = self.prefs.get("cursor", "block")
            cursor_color = _rgba(scheme["cursor"], 0.85)
            if shape == "block":
                snapshot.append_color(
                    cursor_color, self._rect(cx, cy, self.cell_w, self.cell_h))
                # Repaint the underlying character in the background color.
                try:
                    cell = self.core.screen.buffer[self.core.screen.cursor.y][
                        self.core.screen.cursor.x]
                    ch = cell.data or " "
                    if ch != " ":
                        layout = Pango.Layout(self.get_pango_context())
                        layout.set_font_description(self.font_desc)
                        layout.set_text(ch, -1)
                        bg_text = _rgba(scheme["bg"], 1.0)
                        snapshot.save()
                        p = Graphene.Point()
                        p.x = cx
                        p.y = cy
                        snapshot.translate(p)
                        snapshot.append_layout(layout, bg_text)
                        snapshot.restore()
                except (IndexError, KeyError):
                    pass
            elif shape == "beam":
                snapshot.append_color(
                    cursor_color, self._rect(cx, cy + 1, 2, self.cell_h - 2))
            else:
                snapshot.append_color(
                    cursor_color, self._rect(cx, cy + self.cell_h - 3,
                                             self.cell_w, 2.5))

        # Scrollback indicator.
        hlen = self.core.history_len
        if hlen > 0 and not self.core.alt_screen:
            track_h = h
            thumb_h = max(24.0, h * self.core.rows / float(self.core.total_lines))
            max_off = max(1, hlen)
            thumb_y = (h - thumb_h) * (1 - self.view_offset / max_off)
            track = _rgba(scheme["fg"], 0.10)
            thumb = _rgba(scheme["fg"], 0.35)
            snapshot.append_color(track, self._rect(w - 5, 6, 3, h - 12))
            snapshot.append_color(thumb, self._rect(w - 5, 6 + thumb_y, 3, thumb_h))

        if self.core.exited:
            overlay = _rgba("#000000", 0.45)
            snapshot.append_color(overlay, self._rect(0, 0, w, h))
            layout = Pango.Layout(self.get_pango_context())
            layout.set_font_description(
                Pango.FontDescription.from_string(f"{self.prefs['font_family']} 13"))
            layout.set_text(_("Process exited. Press any key to close this pane."), -1)
            lw, lh = layout.get_pixel_size()
            snapshot.save()
            p = Graphene.Point()
            p.x = max(12, (w - lw) / 2)
            p.y = max(12, (h - lh) / 2)
            snapshot.translate(p)
            snapshot.append_layout(layout, _rgba("#ffffff"))
            snapshot.restore()

    def _rect(self, x: float, y: float, w: float, h: float) -> Graphene.Rect:
        r = Graphene.Rect()
        r.init(x, y, max(0.5, w), max(0.5, h))
        return r


# --------------------------------------------------------------------------- #
# A tab owns a search bar and a tree of panes (TerminalView leaves).
# --------------------------------------------------------------------------- #
class TerminalTab:
    def __init__(self, app: "TerminalApp", index: int):
        self.app = app
        self.index = index
        self.focused: TerminalView | None = None
        self.views: list[TerminalView] = []
        self.search_matches: list[tuple[int, int, int]] = []
        self.search_pos = -1

        self.root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)

        # Search bar (hidden until requested).
        self.search_revealer = Gtk.Revealer()
        self.search_revealer.set_transition_type(Gtk.RevealerTransitionType.SLIDE_DOWN)
        bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        bar.add_css_class("findbar")
        bar.set_margin_start(8); bar.set_margin_end(8)
        self.search_entry = Gtk.SearchEntry()
        self.search_entry.set_placeholder_text(_("Search scrollback…"))
        self.search_entry.set_hexpand(True)
        self.count_label = Gtk.Label(label="")
        self.count_label.add_css_class("dim-label")
        prev_b = icon_button("go-up-symbolic", _("Previous match"))
        next_b = icon_button("go-down-symbolic", _("Next match"))
        close_b = icon_button("window-close-symbolic", _("Close search"))
        prev_b.connect("clicked", lambda _b: self.search_step(-1))
        next_b.connect("clicked", lambda _b: self.search_step(1))
        close_b.connect("clicked", lambda _b: self.toggle_search(False))
        self.search_entry.connect("search-changed", lambda _e: self.run_search())
        key = Gtk.EventControllerKey()
        key.connect("key-pressed", self._search_key)
        self.search_entry.add_controller(key)
        for w in (self.search_entry, self.count_label, prev_b, next_b, close_b):
            bar.append(w)
        self.search_revealer.set_child(bar)
        self.root.append(self.search_revealer)

        # Pane tree host.
        self.pane_holder = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.pane_holder.set_hexpand(True)
        self.pane_holder.set_vexpand(True)
        self.root.append(self.pane_holder)

        # Tab chip in the strip.
        self.chip = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.chip.add_css_class("tabbtn")
        self.chip.add_css_class("term-tab")
        icon = Gtk.Image.new_from_icon_name("utilities-terminal-symbolic")
        icon.set_pixel_size(15)
        self.title_label = Gtk.Label(label=_("Terminal"))
        self.title_label.set_max_width_chars(14)
        self.title_label.set_ellipsize(3)
        close = Gtk.Button()
        close.set_child(Gtk.Image.new_from_icon_name("window-close-symbolic"))
        close.add_css_class("flat")
        close.set_tooltip_text(_("Close tab"))
        close.connect("clicked", lambda _b: self.app.close_tab(self))
        self.chip.append(icon)
        self.chip.append(self.title_label)
        self.chip.append(close)
        click = Gtk.GestureClick()
        click.connect("pressed", lambda _g, _n, _x, _y: self.app.activate_tab(self))
        self.chip.add_controller(click)

        shell = str(app.prefs.get("shell", "")).strip() or None
        core = TerminalCore(80, 24, int(app.prefs.get("scrollback", 5000)),
                            shell or "", os.getcwd())
        view = TerminalView(self, core, app.prefs)
        self.views.append(view)
        self.focused = view
        # Logical pane tree: leaves hold TerminalView objects, splits hold
        # an orientation and a ratio. The Gtk.Paned widgets are rebuilt from
        # scratch on every change because unparenting a child from a
        # Gtk.Paned in GTK 4.24 leaves a dangling child pointer (crash in
        # gtk_paned_get_request_mode).
        self.layout: dict = {"kind": "leaf", "view": view}
        self._tree_root: Gtk.Widget | None = None
        self._paned_specs: list[tuple[Gtk.Paned, dict]] = []
        self.rebuild_panes()

    # -- Pane tree --------------------------------------------------------- #
    def _capture_ratios(self) -> None:
        for paned, node in self._paned_specs:
            size = (paned.get_width() if node["orientation"] == Gtk.Orientation.HORIZONTAL
                    else paned.get_height())
            pos = paned.get_position()
            if size > 0 and 0 <= pos <= size:
                node["ratio"] = max(0.05, min(0.95, pos / float(size)))

    def _build_node(self, node: dict) -> Gtk.Widget:
        if node["kind"] == "leaf":
            frame = Gtk.Frame()
            frame.add_css_class("view")
            frame.set_child(node["view"])
            return frame
        paned = Gtk.Paned.new(node["orientation"])
        paned.set_hexpand(True)
        paned.set_vexpand(True)
        start = self._build_node(node["a"])
        end = self._build_node(node["b"])
        paned.set_start_child(start)
        paned.set_end_child(end)
        self._paned_specs.append((paned, node))
        return paned

    def rebuild_panes(self) -> None:
        self._capture_ratios()
        # Detach views from their old frames, then drop the old container.
        for view in self.views:
            if view.get_parent() is not None:
                view.unparent()
        if self._tree_root is not None:
            if self._tree_root.get_parent() is self.pane_holder:
                self.pane_holder.remove(self._tree_root)
            self._tree_root = None
        self._paned_specs = []
        root = self._build_node(self.layout)
        self._tree_root = root
        self.pane_holder.append(root)
        attempts = [0]

        def _apply_positions() -> bool:
            pending = False
            for paned, node in list(self._paned_specs):
                if paned.get_parent() is None:
                    continue
                size = (paned.get_width()
                        if node["orientation"] == Gtk.Orientation.HORIZONTAL
                        else paned.get_height())
                if size > 40:
                    paned.set_position(int(size * float(node.get("ratio", 0.5))))
                else:
                    pending = True
            attempts[0] += 1
            if pending and attempts[0] < 6:
                GLib.timeout_add(30, _apply_positions)
            return False

        GLib.idle_add(_apply_positions)

    def _search_key(self, _ctrl, keyval, _kc, state) -> bool:
        if keyval == Gdk.KEY_Escape:
            self.toggle_search(False)
            return Gdk.EVENT_STOP
        if keyval == Gdk.KEY_Return:
            self.search_step(-1 if int(state) & Gdk.ModifierType.SHIFT_MASK else 1)
            return Gdk.EVENT_STOP
        return Gdk.EVENT_PROPAGATE

    def toggle_search(self, show: bool | None = None) -> None:
        visible = self.search_revealer.get_reveal_child()
        target = (not visible) if show is None else show
        self.search_revealer.set_reveal_child(target)
        if target:
            self.search_entry.grab_focus()

    def run_search(self) -> None:
        query = self.search_entry.get_text()
        self.search_matches = []
        if not query or not self.focused:
            self.count_label.set_label("")
            return
        core = self.focused.core
        q = query.casefold()
        h = core.history_len
        for abs_idx in range(core.total_lines):
            try:
                text = core.line_text(abs_idx)
            except (IndexError, KeyError):
                continue
            low = text.casefold()
            start = 0
            while True:
                pos = low.find(q, start)
                if pos < 0:
                    break
                self.search_matches.append((abs_idx, pos, pos + len(query)))
                start = pos + 1
        self.search_pos = 0 if self.search_matches else -1
        self._show_match()

    def search_step(self, direction: int) -> None:
        if not self.search_matches:
            self.run_search()
            if not self.search_matches:
                return
        if self.search_pos < 0:
            self.search_pos = 0
        else:
            self.search_pos = (self.search_pos + direction) % len(self.search_matches)
        self._show_match()

    def _show_match(self) -> None:
        if not self.search_matches or not self.focused:
            self.count_label.set_label("")
            return
        line, c1, c2 = self.search_matches[self.search_pos]
        self.count_label.set_label(
            f"{self.search_pos + 1}/{len(self.search_matches)}")
        view = self.focused
        core = view.core
        # Scroll so the matched line sits near the top of the viewport.
        if not core.alt_screen:
            desired_base = max(core.history_len, line - 2)
            offset = core.total_lines - core.rows - desired_base
            view.view_offset = max(0, min(core.history_len, offset))
        view.sel_anchor = (line, c1)
        view.sel_end = (line, max(c1, c2 - 1))
        view.queue_draw()

    def update_title(self) -> None:
        if not self.focused:
            return
        name = self.focused.core.foreground_name()
        self.title_label.set_label(name)

    def shutdown(self) -> None:
        for view in list(self.views):
            view.stop_blink()
            view.core.close()


# --------------------------------------------------------------------------- #
# Application controller (toolbar, tab strip, stack, preferences).
# --------------------------------------------------------------------------- #
class TerminalApp:
    def __init__(self, win: Gtk.ApplicationWindow, prefs: dict):
        self.win = win
        self.prefs = prefs
        self.tabs: list[TerminalTab] = []
        self.active: TerminalTab | None = None

        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        win.set_child(outer)

        # 34px compact chrome: new-tab, scrollable tabs, search, menu.
        toolbar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        toolbar.add_css_class("term-chrome")
        toolbar.set_margin_start(6); toolbar.set_margin_end(6)
        toolbar.set_margin_top(4); toolbar.set_margin_bottom(3)
        outer.append(toolbar)

        new_b = icon_button("tab-new-symbolic", _("New tab (Ctrl+Shift+T)"), "primary")
        new_b.connect("clicked", lambda _b: self.new_tab())
        toolbar.append(new_b)

        # Scrollable tab strip.
        strip_scroll = Gtk.ScrolledWindow()
        strip_scroll.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.NEVER)
        strip_scroll.set_hexpand(True)
        self.tabs_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=3)
        self.tabs_box.add_css_class("tabstrip")
        self.tabs_box.add_css_class("term-tabstrip")
        strip_scroll.set_child(self.tabs_box)
        toolbar.append(strip_scroll)

        search_b = icon_button("edit-find-symbolic", _("Find (Ctrl+Shift+F)"))
        search_b.connect("clicked", lambda _b: self.active and self.active.toggle_search())
        toolbar.append(search_b)

        menu_b = Gtk.MenuButton()
        menu_b.set_icon_name("open-menu-symbolic")
        menu_b.set_tooltip_text(_("Terminal menu"))
        menu_b.add_css_class("icon-btn")
        pop = Gtk.Popover()
        menu = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
        menu.add_css_class("popover-list")
        pop.set_child(menu)

        def menu_row(label, icon, cb):
            row = text_icon_button(label, icon, style="flat")
            row.set_halign(Gtk.Align.FILL)
            row.connect("clicked", lambda _b: (cb(), pop.popdown()))
            menu.append(row)

        menu_row(_("Split Right"), "view-columns-symbolic",
                 lambda: self._split_active(Gtk.Orientation.HORIZONTAL))
        menu_row(_("Split Down"), "view-split-vertical-symbolic",
                 lambda: self._split_active(Gtk.Orientation.VERTICAL))
        menu.append(Gtk.Separator())
        menu_row(_("Find"), "edit-find-symbolic",
                 lambda: self.active and self.active.toggle_search(True))
        menu_row(_("Clear Scrollback"), "edit-clear-symbolic",
                 self._clear_active_scrollback)
        menu.append(Gtk.Separator())
        menu_row(_("Preferences"), "preferences-system-symbolic",
                 self.open_preferences)
        menu_row(_("Shortcuts"), "dialog-information-symbolic",
                 self.show_help)
        menu_b.set_popover(pop)
        toolbar.append(menu_b)

        self.stack = Gtk.Stack()
        self.stack.set_vexpand(True)
        self.stack.set_hexpand(True)
        self.stack.set_margin_start(6)
        self.stack.set_margin_end(6)
        self.stack.set_margin_bottom(6)
        outer.append(self.stack)

        self.new_tab()

        bind_keys(win, [
            ("<Ctrl><Shift>t", lambda: self.new_tab()),
            ("<Ctrl><Shift>w", lambda: self.active and self.close_tab(self.active)),
            ("<Ctrl><Shift>f", lambda: self.active and self.active.toggle_search()),
            ("<Ctrl><Shift>r", lambda: self._split_active(Gtk.Orientation.HORIZONTAL)),
            ("<Ctrl><Shift>d", lambda: self._split_active(Gtk.Orientation.VERTICAL)),
            ("<Ctrl>equal", self.zoom_in),
            ("<Ctrl><Shift>equal", self.zoom_in),
            ("<Ctrl>minus", self.zoom_out),
            ("<Ctrl>0", self.zoom_reset),
            ("<Ctrl>comma", self.open_preferences),
            ("F1", self.show_help),
        ])

        GLib.timeout_add_seconds(2, self._poll_status)
        win.connect("close-request", self._on_close)

    # -- Tabs -------------------------------------------------------------- #
    def new_tab(self) -> None:
        tab = TerminalTab(self, len(self.tabs) + 1)
        self.tabs.append(tab)
        self.tabs_box.append(tab.chip)
        self.stack.add_named(tab.root, f"tab-{id(tab)}")
        self.activate_tab(tab)

    def activate_tab(self, tab: TerminalTab) -> None:
        self.active = tab
        self.stack.set_visible_child(tab.root)
        for t in self.tabs:
            t.chip.remove_css_class("active")
        tab.chip.add_css_class("active")
        if tab.focused:
            GLib.idle_add(tab.focused.grab_focus)

    def close_tab(self, tab: TerminalTab) -> None:
        tab.shutdown()
        if tab.chip.get_parent() is self.tabs_box:
            self.tabs_box.remove(tab.chip)
        if tab.root.get_parent() is self.stack:
            self.stack.remove(tab.root)
        if tab in self.tabs:
            self.tabs.remove(tab)
        if not self.tabs:
            self.win.close()
            return
        if self.active is tab:
            self.activate_tab(self.tabs[-1])

    # -- Splits ------------------------------------------------------------ #
    def _split_active(self, orientation: Gtk.Orientation) -> None:
        if self.active and self.active.focused:
            self.split_tab(self.active, orientation)

    def split_tab(self, tab: TerminalTab, orientation: Gtk.Orientation) -> None:
        old = tab.focused or (tab.views[-1] if tab.views else None)
        if old is None:
            return
        shell = str(self.prefs.get("shell", "")).strip() or None
        core = TerminalCore(80, 24, int(self.prefs.get("scrollback", 5000)),
                            shell or "", os.getcwd())
        new_view = TerminalView(tab, core, self.prefs)

        def insert(node: dict) -> dict:
            if node["kind"] == "leaf":
                if node["view"] is old:
                    return {
                        "kind": "split",
                        "orientation": orientation,
                        "ratio": 0.5,
                        "a": node,
                        "b": {"kind": "leaf", "view": new_view},
                    }
                return node
            node["a"] = insert(node["a"])
            node["b"] = insert(node["b"])
            return node

        tab.layout = insert(tab.layout)
        tab.views.append(new_view)
        tab.focused = new_view
        tab.chip.set_tooltip_text(_("Split pane"))
        tab.rebuild_panes()
        new_view.grab_focus()

    def close_view(self, tab: TerminalTab, view: TerminalView) -> None:
        if len(tab.views) <= 1:
            self.close_tab(tab)
            return
        view.stop_blink()
        view.core.close()
        if view in tab.views:
            tab.views.remove(view)

        def remove(node: dict):
            if node["kind"] == "leaf":
                return None if node["view"] is view else node
            left = remove(node["a"])
            right = remove(node["b"])
            if left is None:
                return right
            if right is None:
                return left
            node["a"], node["b"] = left, right
            return node

        tab.layout = remove(tab.layout) or tab.layout
        if not tab.views:
            self.close_tab(tab)
            return
        if tab.focused not in tab.views:
            tab.focused = tab.views[-1]
        tab.rebuild_panes()
        if tab.focused:
            tab.focused.grab_focus()

    # -- Font zoom --------------------------------------------------------- #
    def zoom_in(self) -> None:
        self.prefs["font_size"] = min(28, int(self.prefs.get("font_size", 12)) + 1)
        self._apply_fonts()

    def zoom_out(self) -> None:
        self.prefs["font_size"] = max(7, int(self.prefs.get("font_size", 12)) - 1)
        self._apply_fonts()

    def zoom_reset(self) -> None:
        self.prefs["font_size"] = DEFAULTS["font_size"]
        self.prefs["font_family"] = DEFAULTS["font_family"]
        self._apply_fonts()

    def _apply_fonts(self) -> None:
        save_app_settings(APP_NAME, self.prefs)
        for tab in self.tabs:
            for view in tab.views:
                view.apply_prefs(self.prefs)

    def _clear_active_scrollback(self) -> None:
        if self.active and self.active.focused:
            self.active.focused.clear_scrollback()

    # -- Status + lifecycle ------------------------------------------------ #
    def _poll_status(self) -> bool:
        if self.active:
            self.active.update_title()
            view = self.active.focused
            if view:
                self.active.chip.set_tooltip_text(
                    f"{view.core.foreground_name()} — "
                    f"{view.core.cols}×{view.core.rows} — "
                    f"{SCHEMES[self.prefs['scheme']]['label']}")
        return True

    def _on_close(self, _win) -> bool:
        for tab in list(self.tabs):
            tab.shutdown()
        return False

    # -- Preferences ------------------------------------------------------- #
    def open_preferences(self) -> None:
        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        content.set_margin_top(6); content.set_margin_bottom(6)

        def pref_row(label, widget, hint=""):
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
            row.add_css_class("pref-row")
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            lab = Gtk.Label(label=label); lab.set_xalign(0)
            box.append(lab)
            if hint:
                h = Gtk.Label(label=hint); h.add_css_class("dim-label"); h.set_xalign(0)
                box.append(h)
            box.set_hexpand(True)
            row.append(box)
            widget.set_valign(Gtk.Align.CENTER)
            row.append(widget)
            content.append(row)

        families = ["Monospace", "JetBrains Mono", "Fira Code", "Cascadia Code",
                    "Source Code Pro", "DejaVu Sans Mono", "Ubuntu Mono"]
        fam_dd = Gtk.DropDown.new_from_strings(families)
        current_fam = str(self.prefs.get("font_family"))
        if current_fam in families:
            fam_dd.set_selected(families.index(current_fam))

        def on_fam(dd, _p):
            self.prefs["font_family"] = families[dd.get_selected()]
            self._apply_fonts()

        fam_dd.connect("notify::selected", on_fam)
        pref_row(_("Font family"), fam_dd)

        size = Gtk.SpinButton.new_with_range(7, 28, 1)
        size.set_value(float(self.prefs.get("font_size", 12)))

        def on_size(sb):
            self.prefs["font_size"] = int(sb.get_value())
            self._apply_fonts()

        size.connect("value-changed", on_size)
        pref_row(_("Font size"), size)

        scheme_keys = list(SCHEMES.keys())
        scheme_dd = Gtk.DropDown.new_from_strings(
            [SCHEMES[k]["label"] for k in scheme_keys])
        cur_scheme = self.prefs.get("scheme", "mira-dark")
        if cur_scheme in scheme_keys:
            scheme_dd.set_selected(scheme_keys.index(cur_scheme))

        def on_scheme(dd, _p):
            self.prefs["scheme"] = scheme_keys[dd.get_selected()]
            self._apply_fonts()

        scheme_dd.connect("notify::selected", on_scheme)
        pref_row(_("Color scheme"), scheme_dd)

        cursor_dd = Gtk.DropDown.new_from_strings(
            [_("Block"), _("Beam"), _("Underline")])
        cursor_keys = ["block", "beam", "underline"]
        cur_cursor = self.prefs.get("cursor", "block")
        if cur_cursor in cursor_keys:
            cursor_dd.set_selected(cursor_keys.index(cur_cursor))

        def on_cursor(dd, _p):
            self.prefs["cursor"] = cursor_keys[dd.get_selected()]
            save_app_settings(APP_NAME, self.prefs)
            for tab in self.tabs:
                for view in tab.views:
                    view.queue_draw()

        cursor_dd.connect("notify::selected", on_cursor)
        pref_row(_("Cursor shape"), cursor_dd)

        opacity = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0.45, 1.0, 0.02)
        opacity.set_value(float(self.prefs.get("opacity", 1.0)))
        opacity.set_draw_value(True)
        opacity.set_value_pos(Gtk.PositionType.RIGHT)
        opacity.set_size_request(170, -1)

        def on_opacity(sc):
            self.prefs["opacity"] = round(sc.get_value(), 2)
            save_app_settings(APP_NAME, self.prefs)
            for tab in self.tabs:
                for view in tab.views:
                    view.queue_draw()

        opacity.connect("value-changed", on_opacity)
        pref_row(_("Background opacity"), opacity,
                 _("Lower values make the terminal translucent."))

        scroll = Gtk.SpinButton.new_with_range(500, 50000, 500)
        scroll.set_value(float(self.prefs.get("scrollback", 5000)))

        def on_scroll(sb):
            self.prefs["scrollback"] = int(sb.get_value())
            save_app_settings(APP_NAME, self.prefs)

        scroll.connect("value-changed", on_scroll)
        pref_row(_("Scrollback lines"), scroll,
                 _("Used by newly opened tabs and panes."))

        shell_entry = Gtk.Entry()
        shell_entry.set_text(str(self.prefs.get("shell", "")))
        shell_entry.set_placeholder_text(os.environ.get("SHELL", "/bin/bash"))

        def on_shell(e):
            self.prefs["shell"] = e.get_text().strip()
            save_app_settings(APP_NAME, self.prefs)

        shell_entry.connect("changed", on_shell)
        pref_row(_("Shell command"), shell_entry,
                 _("Leave empty to use your login shell."))

        reset = text_icon_button(_("Reset to defaults"), "edit-undo-symbolic")

        def do_reset(_b):
            self.prefs = dict(DEFAULTS)
            save_app_settings(APP_NAME, self.prefs)
            for tab in self.tabs:
                for view in tab.views:
                    view.prefs = self.prefs
                    view._calc_font()
                    view.queue_draw()

        reset.connect("clicked", do_reset)
        content.append(reset)

        win = make_preferences_window(self.win, _("Terminal Preferences"), content, 560, 620)
        win.present()

    def show_help(self) -> None:
        shortcuts_window(self.win, _("Terminal Keyboard Shortcuts"), [
            (_("Tabs"), [
                ("Ctrl+Shift+T", _("New tab")),
                ("Ctrl+Shift+W", _("Close tab")),
                ("Ctrl+Shift+F", _("Find in scrollback")),
                ("F1", _("Show this help")),
            ]),
            (_("Panes"), [
                ("Ctrl+Shift+R", _("Split right")),
                ("Ctrl+Shift+D", _("Split down")),
            ]),
            (_("Clipboard"), [
                ("Ctrl+Shift+C", _("Copy selection")),
                ("Ctrl+Shift+V", _("Paste")),
                ("Ctrl+Insert", _("Copy selection")),
                ("Shift+Insert", _("Paste")),
                ("Ctrl+Shift+A", _("Select all")),
            ]),
            (_("Zoom"), [
                ("Ctrl++", _("Increase font size")),
                ("Ctrl+-", _("Decrease font size")),
                ("Ctrl+0", _("Reset font size")),
            ]),
            (_("Scrollback"), [
                ("Mouse wheel", _("Scroll history")),
                ("Shift+PageUp", _("Page up")),
                ("Shift+PageDown", _("Page down")),
            ]),
        ])


def build_terminal(win: Gtk.ApplicationWindow, _app) -> None:
    prefs = load_app_settings(APP_NAME, DEFAULTS)
    # Validate the persisted scheme and cursor values.
    if prefs.get("scheme") not in SCHEMES:
        prefs["scheme"] = DEFAULTS["scheme"]
    if prefs.get("cursor") not in ("block", "beam", "underline"):
        prefs["cursor"] = DEFAULTS["cursor"]
    TerminalApp(win, prefs)

"""Mira Command Palette — Spotlight-style quick launcher (Mod+K).

A centered layer-shell surface that searches installed applications
(Gio.AppInfo), built-in Mira actions and safe arithmetic. Enter launches the
selected result through the shell's exec path so the ZDE environment is
inherited. Comments are English by project policy.
"""

from __future__ import annotations

import ast
import operator

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gio", "2.0")
from gi.repository import Gio, GLib, Gtk  # noqa: E402

try:
    gi.require_version("Gtk4LayerShell", "1.0")
    from gi.repository import Gtk4LayerShell  # noqa: E402
    HAS_LAYER = True
except (ValueError, ImportError):
    HAS_LAYER = False

_SAFE_OPS = {
    ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
    ast.Div: operator.truediv, ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod, ast.Pow: operator.pow, ast.USub: operator.neg,
    ast.UAdd: operator.pos,
}


def safe_math(text: str) -> str | None:
    """Evaluate a simple arithmetic expression; return formatted result."""
    s = text.strip()
    if not s or any(ch.isalpha() for ch in s.replace("e", "").replace("E", "")):
        return None
    try:
        tree = ast.parse(s, mode="eval")
    except SyntaxError:
        return None

    def ev(node):
        if isinstance(node, ast.Expression):
            return ev(node.body)
        if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
            return node.value
        if isinstance(node, ast.BinOp) and type(node.op) in _SAFE_OPS:
            return _SAFE_OPS[type(node.op)](ev(node.left), ev(node.right))
        if isinstance(node, ast.UnaryOp) and type(node.op) in _SAFE_OPS:
            return _SAFE_OPS[type(node.op)](ev(node.operand))
        raise ValueError

    try:
        value = ev(tree)
    except (ValueError, ZeroDivisionError, OverflowError):
        return None
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return f"= {value}"


class PaletteWindow(Gtk.ApplicationWindow):
    def __init__(self, app: Gtk.Application, on_exec, on_action):
        super().__init__(application=app)
        self.on_exec = on_exec
        self.on_action = on_action
        self.set_decorated(False)
        self.add_css_class("zde-palette-window")

        if HAS_LAYER:
            try:
                Gtk4LayerShell.init_for_window(self)
                Gtk4LayerShell.set_layer(self, Gtk4LayerShell.Layer.OVERLAY)
                for edge in (Gtk4LayerShell.Edge.TOP,
                             Gtk4LayerShell.Edge.LEFT,
                             Gtk4LayerShell.Edge.RIGHT):
                    Gtk4LayerShell.set_anchor(self, edge, True)
                Gtk4LayerShell.set_keyboard_mode(
                    self, Gtk4LayerShell.KeyboardMode.EXCLUSIVE)
                Gtk4LayerShell.set_namespace(self, "zde-palette")
            except (TypeError, ValueError):
                pass

        # Transparent full-width layer; the centered column carries the card.
        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        outer.set_margin_top(110)
        outer.set_halign(Gtk.Align.FILL)
        self.set_child(outer)

        column = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        column.add_css_class("zde-palette-card")
        column.set_size_request(660, -1)
        column.set_halign(Gtk.Align.CENTER)
        outer.append(column)

        self.entry = Gtk.SearchEntry()
        self.entry.set_placeholder_text("Search apps, actions, or type math…")
        self.entry.add_css_class("zde-palette-entry")
        column.append(self.entry)

        self.listbox = Gtk.ListBox()
        self.listbox.add_css_class("zde-palette-list")
        self.listbox.set_selection_mode(Gtk.SelectionMode.SINGLE)
        scroll = Gtk.ScrolledWindow()
        scroll.set_max_content_height(420)
        scroll.set_min_content_height(0)
        scroll.set_propagate_natural_height(True)
        scroll.set_child(self.listbox)
        column.append(scroll)

        self._apps = self._load_apps()
        self._actions = [
            ("Lock Screen", "Lock the session (Mod+L)", "lock"),
            ("Take Screenshot", "Capture the screen (Print)", "screenshot"),
            ("Mira AI", "Open the AI assistant (Mod+A)", "app:mira-ai"),
            ("Mira Store", "Install apps and runtimes", "app:mira-store"),
            ("Mira Wine Studio", "Run Windows apps in bottles", "app:zde-wine"),
            ("Mira Booster", "Game mode and performance", "app:zde-booster"),
            ("MiraOS Welcome", "Reopen the first-boot wizard", "app:mira-welcome"),
            ("Settings · Appearance", "Themes and Material You", "settings:appearance"),
            ("Settings · Desktop & Dock", "Dock, gaps, workspaces", "settings:desktop"),
            ("Settings · Power", "Blank and suspend policy", "settings:power"),
            ("Settings · Keyboard", "Layouts and shortcuts", "settings:keyboard"),
            ("Toggle Tiling Layout", "Master-stack / floating (Mod+Space)", "layout"),
        ]
        self._rows: list[Gtk.ListBoxRow] = []
        self._hints = {
            "lock": "Mod+L", "screenshot": "Print", "layout": "Mod+Space",
            "app:mira-ai": "Mod+A", "settings:keyboard": "Mod+K",
        }

        self.entry.connect("search-changed", lambda _e: self._render())
        self.entry.connect("activate", lambda _e: self._activate_selected())
        self.listbox.connect("row-activated", lambda _lb, row: self._activate_row(row))
        self.connect("show", lambda _w: (self.entry.set_text(""),
                                         GLib.idle_add(self.entry.grab_focus)))
        self._render()

    # ------------------------------------------------------------------ #
    def _load_apps(self) -> list[tuple[str, str, Gio.AppInfo]]:
        apps = []
        try:
            for info in Gio.AppInfo.get_all():
                try:
                    if not info.should_show():
                        continue
                except Exception:
                    pass
                name = info.get_display_name() or info.get_name()
                desc = info.get_description() or ""
                apps.append((name, desc, info))
        except Exception:
            pass
        apps.sort(key=lambda a: a[0].casefold())
        return apps

    def toggle(self) -> None:
        if self.get_visible():
            self.hide()
            if HAS_LAYER:
                try:
                    Gtk4LayerShell.set_keyboard_mode(
                        self, Gtk4LayerShell.KeyboardMode.NONE)
                except (TypeError, ValueError):
                    pass
        else:
            self.present()
            if HAS_LAYER:
                try:
                    Gtk4LayerShell.set_keyboard_mode(
                        self, Gtk4LayerShell.KeyboardMode.EXCLUSIVE)
                except (TypeError, ValueError):
                    pass

    # ------------------------------------------------------------------ #
    def _clear(self) -> None:
        child = self.listbox.get_first_child()
        while child is not None:
            nxt = child.get_next_sibling()
            self.listbox.remove(child)
            child = nxt
        self._rows = []

    def _add_row(self, title: str, subtitle: str, kind: str, payload) -> None:
        row = Gtk.ListBoxRow()
        box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        box.set_margin_top(9); box.set_margin_bottom(9)
        box.set_margin_start(14); box.set_margin_end(14)
        icon = Gtk.Image.new_from_icon_name("application-x-executable-symbolic")
        icon.set_pixel_size(22)
        if kind == "appinfo":
            gicon = payload.get_icon()
            if gicon is not None:
                icon = Gtk.Image.new_from_gicon(gicon)
                icon.set_pixel_size(26)
        box.append(icon)
        texts = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
        t = Gtk.Label(xalign=0); t.set_markup(f"<b>{GLib.markup_escape_text(title)}</b>")
        s = Gtk.Label(xalign=0); s.add_css_class("muted")
        s.set_text(subtitle[:90]); s.set_ellipsize(3)
        texts.append(t); texts.append(s)
        box.append(texts)
        if kind == "action" and payload in self._hints:
            hint = Gtk.Label(label=self._hints[payload])
            hint.add_css_class("zde-palette-hint")
            hint.set_valign(Gtk.Align.CENTER)
            box.append(hint)
        row.set_child(box)
        row._kind = kind          # type: ignore[attr-defined]
        row._payload = payload    # type: ignore[attr-defined]
        self.listbox.append(row)
        self._rows.append(row)

    def _render(self) -> None:
        q = self.entry.get_text().strip()
        self._clear()
        qf = q.casefold()

        math_result = safe_math(q)
        if math_result is not None:
            self._add_row(math_result, "Press Enter to copy", "math", math_result)

        # Built-in actions first when query is short or matches.
        for title, sub, action in self._actions:
            if not q or qf in title.casefold() or qf in sub.casefold():
                self._add_row(title, sub, "action", action)

        # Applications.
        shown = 0
        for name, desc, info in self._apps:
            if q and qf not in name.casefold() and qf not in (desc or "").casefold():
                continue
            self._add_row(name, desc or "Application", "appinfo", info)
            shown += 1
            if shown >= 12:
                break

        if not self._rows:
            self._add_row("No results", "Try an app name, action or calculation", "none", None)
        self.listbox.select_row(self._rows[0])

    def _activate_selected(self) -> None:
        row = self.listbox.get_selected_row()
        if row is None and self._rows:
            row = self._rows[0]
        if row is not None:
            self._activate_row(row)

    def _activate_row(self, row: Gtk.ListBoxRow) -> None:
        kind = getattr(row, "_kind", "none")
        payload = getattr(row, "_payload", None)
        self.hide()
        if kind == "appinfo":
            try:
                payload.launch(None, None)
            except GLib.Error:
                # Fallback: route the executable through the ZDE IPC exec path.
                exe = payload.get_executable()
                if exe and self.on_exec:
                    self.on_exec(exe)
        elif kind == "action":
            self.on_action(payload)
        elif kind == "math":
            clipboard = Gdk.Display.get_default().get_clipboard()
            if clipboard is not None:
                clipboard.set(payload.replace("= ", ""))

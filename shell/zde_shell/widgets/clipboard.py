"""Mira Clipboard History (Mod+V): a Spotlight-style overlay listing recent
clipboard texts with instant paste and clear actions.

The history is captured by watching the default clipboard for content
changes, kept in memory plus a small JSON file under
~/.local/share/miraos/clipboard.json so it survives sessions. Long items
are truncated for display; the full text is what gets pasted.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Pango", "1.0")
from gi.repository import Gdk, GLib, Gtk, Pango  # noqa: E402

try:
    gi.require_version("Gtk4LayerShell", "1.0")
    from gi.repository import Gtk4LayerShell  # noqa: E402

    HAS_LAYER_SHELL = True
except (ValueError, ImportError):
    HAS_LAYER_SHELL = False

HISTORY_PATH = Path.home() / ".local/share/miraos/clipboard.json"
MAX_ITEMS = 40


def _load_history() -> list[str]:
    try:
        data = json.loads(HISTORY_PATH.read_text("utf-8"))
        if isinstance(data, list):
            return [str(x) for x in data if str(x).strip()][:MAX_ITEMS]
    except (OSError, ValueError):
        pass
    return []


def _save_history(items: list[str]) -> None:
    try:
        HISTORY_PATH.parent.mkdir(parents=True, exist_ok=True)
        HISTORY_PATH.write_text(json.dumps(items[:MAX_ITEMS], ensure_ascii=False), "utf-8")
    except OSError:
        pass


def _preview(text: str, limit: int = 90) -> str:
    flat = " ".join(text.split())
    return flat if len(flat) <= limit else flat[: limit - 1] + "…"


class ClipboardWindow(Gtk.ApplicationWindow):
    """Overlay window that shows clipboard history and pastes on activation."""

    def __init__(self, app: Gtk.Application):
        super().__init__(application=app)
        self.set_decorated(False)
        self.set_default_size(560, 480)
        self.add_css_class("zde-palette-window")
        self._items: list[str] = _load_history()

        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        card.add_css_class("zde-palette-card")
        self.set_child(card)

        head = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        title = Gtk.Label(label="Clipboard History")
        title.add_css_class("h1")
        title.set_hexpand(True)
        title.set_xalign(0)
        self.count_label = Gtk.Label()
        self.count_label.add_css_class("muted")
        head.append(title); head.append(self.count_label)
        clear_btn = Gtk.Button.new_from_icon_name("edit-clear-symbolic")
        clear_btn.set_tooltip_text("Clear history")
        clear_btn.connect("clicked", lambda _b: self._clear())
        head.append(clear_btn)
        close_btn = Gtk.Button.new_from_icon_name("window-close-symbolic")
        close_btn.set_tooltip_text("Close (Escape)")
        close_btn.connect("clicked", lambda _b: self.hide())
        head.append(close_btn)
        card.append(head)

        self.listbox = Gtk.ListBox()
        self.listbox.add_css_class("zde-palette-list")
        self.listbox.set_selection_mode(Gtk.SelectionMode.SINGLE)
        self.listbox.connect("row-activated", self._on_row)
        scroll = Gtk.ScrolledWindow()
        scroll.set_vexpand(True)
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroll.set_child(self.listbox)
        card.append(scroll)

        hint = Gtk.Label(label="Enter: paste selected item")
        hint.add_css_class("zde-palette-hint")
        hint.set_halign(Gtk.Align.START)
        card.append(hint)

        key = Gtk.EventControllerKey()
        key.connect("key-pressed", self._on_key)
        self.add_controller(key)
        self.connect("close-request", self._on_close_request)

        # Capture clipboard changes while the window exists. The timer below
        # is the reliable path; the signal is a best-effort fast path.
        display = Gdk.Display.get_default()
        self._clipboard = display.get_clipboard() if display is not None else None
        if self._clipboard is not None:
            try:
                self._clipboard.connect("contents-stored",
                                        lambda *_a: self._poll_clipboard())
            except (AttributeError, TypeError):
                pass
        GLib.timeout_add_seconds(2, self._poll_clipboard)

        self._refresh()

        if HAS_LAYER_SHELL:
            try:
                Gtk4LayerShell.init_for_window(self)
                Gtk4LayerShell.set_layer(self, Gtk4LayerShell.Layer.OVERLAY)
                Gtk4LayerShell.set_keyboard_mode(
                    self, Gtk4LayerShell.KeyboardMode.ON_DEMAND)
                Gtk4LayerShell.set_namespace(self, "zde-clipboard")
            except (TypeError, ValueError):
                pass

    # ------------------------------ Data ---------------------------------- #
    def _poll_clipboard(self) -> bool:
        if self._clipboard is None:
            return True
        formats = Gdk.ContentFormats.parse("text/plain;charset=utf-8")
        value = self._clipboard.get_value(formats)
        if value is None:
            return True
        text = value.get_text()
        if text and text.strip() and (not self._items or self._items[0] != text):
            self._items.insert(0, text)
            del self._items[MAX_ITEMS:]
            _save_history(self._items)
            self._refresh()
        return True

    def _add_item(self, text: str) -> None:
        text = text.strip()
        if not text:
            return
        if self._items and self._items[0] == text:
            return
        self._items.insert(0, text)
        del self._items[MAX_ITEMS:]
        _save_history(self._items)
        self._refresh()

    def _clear(self) -> None:
        self._items = []
        _save_history(self._items)
        self._refresh()

    # ------------------------------ UI ------------------------------------ #
    def _refresh(self) -> None:
        while True:
            row = self.listbox.get_first_child()
            if row is None:
                break
            self.listbox.remove(row)
        self.count_label.set_label(f"{len(self._items)}")
        if not self._items:
            empty = Gtk.ListBoxRow()
            empty.set_selectable(False)
            label = Gtk.Label(label="No history yet — copy something (Ctrl+C)")
            label.set_margin_top(18); label.set_margin_bottom(18)
            label.add_css_class("muted")
            empty.set_child(label)
            self.listbox.append(empty)
            return
        for text in self._items:
            row = Gtk.ListBoxRow()
            box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
            icon = Gtk.Image.new_from_icon_name("edit-paste-symbolic")
            icon.set_pixel_size(18)
            box.append(icon)
            label = Gtk.Label(label=_preview(text), xalign=0)
            label.set_ellipsize(Pango.EllipsizeMode.END)
            label.set_hexpand(True)
            box.append(label)
            paste = Gtk.Button.new_from_icon_name("edit-paste-symbolic")
            paste.set_tooltip_text("Paste now")
            paste.connect("clicked", lambda _b, t=text: self._paste(t))
            box.append(paste)
            row.set_child(box)
            row._zde_clip_text = text  # type: ignore[attr-defined]
            self.listbox.append(row)

    def _paste(self, text: str) -> None:
        if self._clipboard is not None:
            self._clipboard.set_text(text)
        self.hide()

    def _on_row(self, _listbox, row) -> None:
        text = getattr(row, "_zde_clip_text", None)
        if text:
            self._paste(text)

    def _on_key(self, _ctrl, keyval, _keycode, _state) -> bool:
        if keyval == Gdk.KEY_Escape:
            self.hide()
            return True
        if keyval in (Gdk.KEY_Return, Gdk.KEY_KP_Enter):
            row = self.listbox.get_selected_row()
            text = getattr(row, "_zde_clip_text", None) if row else None
            if text:
                self._paste(text)
            return True
        return False

    def _on_close_request(self, _window) -> bool:
        self.hide()
        return True

    def show_clipboard(self) -> None:
        self._refresh()
        self.present()
        self.listbox.grab_focus()
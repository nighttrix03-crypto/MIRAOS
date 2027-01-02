"""zde-files, zde-viewer, zde-media and zde-shot: the four media/file apps.

This module is a complete, self-contained rewrite.  Every application keeps
its exact ``build_*`` entry point and shares the helpers from :mod:`.common`.
"""

from __future__ import annotations

import json
import os
import shutil
import socket
import struct
import subprocess
import tarfile
import threading
import zipfile
from datetime import datetime
from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
gi.require_version("GdkPixbuf", "2.0")
gi.require_version("Gst", "1.0")
from gi.repository import Gdk, GdkPixbuf, Gio, GLib, Gst, Gtk  # noqa: E402

from .common import (  # noqa: E402
    bind_keys,
    confirm_dialog,
    get_i18n,
    icon_button,
    info_dialog,
    load_app_settings,
    make_preferences_window,
    play_system_sound,
    resolve_icon,
    save_app_settings,
    shortcuts_window,
    text_icon_button,
)

# --------------------------------------------------------------------------- #
# Constants
# --------------------------------------------------------------------------- #

PICTURES = Path.home() / "Pictures" / "Screenshots"

IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".svg"}

MEDIA_EXTS = {
    ".mp3", ".flac", ".ogg", ".wav", ".m4a", ".aac", ".opus",
    ".mp4", ".mkv", ".webm", ".avi", ".mov",
}

ARCHIVE_TAR_EXTS = (".tar", ".gz", ".tgz", ".xz", ".bz2")

TERMINAL_CANDIDATES = [
    "zde-term", "x-terminal-emulator", "foot", "gnome-terminal",
    "konsole", "xfce4-terminal",
]

SCREENSHOT_POLL_MS = 500
SCREENSHOT_POLL_TRIES = 8
MEDIA_POLL_MS = 500
FILMSTRIP_LIMIT = 400


# --------------------------------------------------------------------------- #
# Small pure helpers
# --------------------------------------------------------------------------- #

def fmt_size(num) -> str:
    """Human readable byte size."""
    try:
        value = float(num)
    except (TypeError, ValueError):
        return "--"
    if value < 0:
        return "--"
    units = ["B", "KB", "MB", "GB", "TB"]
    idx = 0
    while value >= 1024.0 and idx < len(units) - 1:
        value /= 1024.0
        idx += 1
    if idx == 0:
        return f"{int(value)} B"
    return f"{value:.1f} {units[idx]}"


def fmt_clock(seconds) -> str:
    """Format seconds as m:ss or h:mm:ss."""
    try:
        total = max(0, int(float(seconds)))
    except (TypeError, ValueError):
        return "0:00"
    hours, rem = divmod(total, 3600)
    mins, secs = divmod(rem, 60)
    if hours:
        return f"{hours}:{mins:02d}:{secs:02d}"
    return f"{mins}:{secs:02d}"


def fmt_date(timestamp) -> str:
    try:
        return datetime.fromtimestamp(float(timestamp)).strftime("%Y-%m-%d %H:%M")
    except (TypeError, ValueError, OSError):
        return "--"


def unique_destination(folder: Path, name: str) -> Path:
    """Return a non-existing destination, inserting ' (copy)' before the stem."""
    target = folder / name
    if not target.exists():
        return target
    stem = Path(name).stem
    suffix = Path(name).suffix
    first = folder / f"{stem} (copy){suffix}"
    if not first.exists():
        return first
    counter = 2
    while True:
        candidate = folder / f"{stem} (copy {counter}){suffix}"
        if not candidate.exists():
            return candidate
        counter += 1


def text_widget_focused(win: Gtk.Window) -> bool:
    """True when keyboard focus is inside a text entry / text view."""
    widget = win.get_focus()
    while widget is not None:
        if isinstance(widget, (Gtk.Editable, Gtk.TextView)):
            return True
        widget = widget.get_parent()
        if widget is win:
            break
    return False


def clipboard_set_text(text: str) -> bool:
    display = Gdk.Display.get_default()
    if display is None:
        return False
    clipboard = display.get_clipboard()
    if clipboard is None:
        return False
    provider = Gdk.ContentProvider.new_for_bytes(
        "text/plain;charset=utf-8",
        GLib.Bytes.new(text.encode("utf-8")),
    )
    clipboard.set(provider)
    return True


def clipboard_set_pixbuf(pixbuf: GdkPixbuf.Pixbuf) -> bool:
    """Copy an image to the clipboard using PNG bytes (set_texture is absent)."""
    display = Gdk.Display.get_default()
    if display is None or pixbuf is None:
        return False
    ok, data = pixbuf.save_to_bufferv("png", [], [])
    if not ok:
        return False
    clipboard = display.get_clipboard()
    if clipboard is None:
        return False
    provider = Gdk.ContentProvider.new_for_bytes(
        "image/png", GLib.Bytes.new(bytes(data))
    )
    clipboard.set(provider)
    return True


def ipc_socket_path() -> Path:
    sock = os.environ.get("ZDE_IPC_SOCKET")
    if sock:
        return Path(sock)
    runtime = os.environ.get("XDG_RUNTIME_DIR", "/tmp")
    return Path(runtime) / "zde" / "ipc.sock"


def ipc_send(payload: dict, timeout: float = 2.0) -> bool:
    """Send one versioned JSON frame to the ZDE compositor IPC socket."""
    try:
        sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        sock.settimeout(timeout)
        sock.connect(str(ipc_socket_path()))
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        # Frame: u32 little-endian length, u8 version=1, u8 kind=command(1),
        # u16 reserved, then the UTF-8 JSON body.
        sock.sendall(struct.pack("<IBBH", len(body), 1, 1, 0) + body)
        sock.close()
        return True
    except OSError:
        return False


def _ipc_screenshot() -> bool:
    """Ask the ZDE compositor to capture the screen (zde-<unix>.png).

    Returns True when the request frame was delivered.  The resulting file is
    produced asynchronously by the compositor, so callers poll for a new file.
    """
    return ipc_send({"cmd": "screenshot"})


def icon_name_for_path(path: Path, is_dir: bool | None = None) -> str:
    """Resolve a themed symbolic icon name for a filesystem entry."""
    try:
        if is_dir is None:
            is_dir = path.is_dir()
        if is_dir:
            return resolve_icon(
                ["folder-symbolic", "inode-directory-symbolic", "folder"],
                "folder",
            )
        content_type = Gio.content_type_guess(path.name, None)[0]
        themed = Gio.content_type_get_icon(content_type)
        names: list[str] = []
        if themed is not None and hasattr(themed, "get_names"):
            names = list(themed.get_names())
        symbolic = [n for n in names if n.endswith("-symbolic")]
        candidates = symbolic + names
        ext = path.suffix.lower().lstrip(".")
        if ext in {"png", "jpg", "jpeg", "gif", "webp", "bmp", "svg"}:
            candidates += ["image-x-generic-symbolic"]
        elif ext in {"mp3", "flac", "ogg", "wav", "m4a", "aac", "opus"}:
            candidates += ["audio-x-generic-symbolic"]
        elif ext in {"mp4", "mkv", "webm", "avi", "mov"}:
            candidates += ["video-x-generic-symbolic"]
        elif ext in {"zip", "tar", "gz", "tgz", "xz", "bz2", "7z"}:
            candidates += ["package-x-generic-symbolic", "folder-download-symbolic"]
        candidates += ["text-x-generic-symbolic", "document-open-symbolic"]
        return resolve_icon(candidates, "text-x-generic-symbolic")
    except (OSError, GLib.Error):
        return "folder-symbolic" if is_dir else "text-x-generic-symbolic"


def launch_path(path: Path, parent: Gtk.Window | None = None) -> None:
    """Open a file with the desktop default handler (FileLauncher, xdg fallback)."""
    if not path.exists():
        raise OSError(f"File no longer exists: {path}")
    if parent is not None:
        try:
            launcher = Gtk.FileLauncher.new(Gio.File.new_for_path(str(path)))

            def _done(obj, result):
                try:
                    obj.launch_finish(result)
                except GLib.Error:
                    _xdg_open(path)

            launcher.launch(parent, None, _done)
            return
        except (GLib.Error, TypeError):
            pass
    _xdg_open(path)


def _xdg_open(path: Path) -> None:
    try:
        subprocess.Popen(
            ["xdg-open", str(path)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    except OSError:
        pass


def open_terminal_at(cwd: Path) -> bool:
    """Launch the first available terminal emulator with ``cwd`` as its directory."""
    for exe in TERMINAL_CANDIDATES:
        if shutil.which(exe) is None:
            continue
        try:
            subprocess.Popen(
                [exe],
                cwd=str(cwd),
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            return True
        except OSError:
            continue
    return False


def run_daemon_thread(target, *args) -> threading.Thread:
    thread = threading.Thread(target=target, args=args, daemon=True)
    thread.start()
    return thread


# --------------------------------------------------------------------------- #
# Reusable small widgets
# --------------------------------------------------------------------------- #

def segmented(options, current: str, on_pick, icons: dict | None = None):
    """Build a segmented control.

    ``options`` is a list of ``(value, label)`` pairs.  Returns the container
    and a ``set_active(value)`` callable.
    """
    box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=0)
    box.add_css_class("seg")
    buttons: dict[str, Gtk.Button] = {}
    icons = icons or {}

    def set_active(value: str) -> None:
        for key, button in buttons.items():
            if key == value:
                button.add_css_class("active")
            else:
                button.remove_css_class("active")

    for value, label in options:
        button = Gtk.Button()
        content = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=5)
        if value in icons:
            image = Gtk.Image.new_from_icon_name(icons[value])
            image.set_pixel_size(15)
            content.append(image)
        content.append(Gtk.Label(label=label))
        button.set_child(content)
        button.set_focus_on_click(False)

        def on_clicked(_b, v=value):
            set_active(v)
            on_pick(v)

        button.connect("clicked", on_clicked)
        box.append(button)
        buttons[value] = button
    set_active(current)
    return box, set_active


def switch_row(label_text: str, active: bool, on_change,
               hint: str | None = None) -> tuple[Gtk.Box, Gtk.Switch]:
    """A preferences-style row with a label, optional hint and a switch."""
    row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
    row.add_css_class("pref-row")
    text_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
    text_box.set_hexpand(True)
    title = Gtk.Label(label=label_text, xalign=0)
    title.add_css_class("row-title")
    text_box.append(title)
    if hint:
        sub = Gtk.Label(label=hint, xalign=0)
        sub.add_css_class("dim-label")
        sub.set_wrap(True)
        text_box.append(sub)
    row.append(text_box)
    switch = Gtk.Switch()
    switch.set_active(bool(active))
    switch.set_valign(Gtk.Align.CENTER)
    switch.connect("notify::active", lambda _s, _p: on_change(switch.get_active()))
    row.append(switch)
    return row, switch


def menu_row(icon_name: str, text: str, on_click,
             destructive: bool = False) -> Gtk.Button:
    """A full-width row for popover menus."""
    button = Gtk.Button()
    box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=9)
    if icon_name:
        image = Gtk.Image.new_from_icon_name(icon_name)
        image.set_pixel_size(16)
        box.append(image)
    label = Gtk.Label(label=text, xalign=0)
    label.set_hexpand(True)
    box.append(label)
    button.set_child(box)
    button.add_css_class("menu-btn-row")
    if destructive:
        button.add_css_class("danger")

    def on_clicked(_b):
        on_click()
        # Custom popovers do not auto-close for plain buttons; dismiss explicitly.
        parent = button.get_parent()
        while parent is not None:
            if isinstance(parent, Gtk.Popover):
                parent.popdown()
                break
            parent = parent.get_parent()

    button.connect("clicked", on_clicked)
    return button


def popover_menu(parent: Gtk.Widget, rows: list[Gtk.Widget],
                 x: float | None = None, y: float | None = None) -> Gtk.Popover:
    """Create, populate and (when coordinates are given) point a popover."""
    popover = Gtk.Popover()
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
    box.add_css_class("popover-list")
    for row in rows:
        box.append(row)
    scroller = Gtk.ScrolledWindow()
    scroller.set_propagate_natural_height(True)
    scroller.set_max_content_height(520)
    scroller.set_child(box)
    popover.set_child(scroller)
    popover.set_parent(parent)
    if x is not None and y is not None:
        popover.set_pointing_to(Gdk.Rectangle(int(x), int(y), 1, 1))
    popover.popup()
    return popover


# =========================================================================== #
# APP 1 — FILE MANAGER
# =========================================================================== #

class FileTab:
    """One notebook page: a horizontal paned view with one or two panes."""

    def __init__(self, app: "FilesApp", start: Path, split: bool = False):
        self.app = app
        self.paned = Gtk.Paned(orientation=Gtk.Orientation.HORIZONTAL)
        self.paned.add_css_class("pane-separator")
        self.panes: list[FilePane] = []
        self.active_pane: FilePane | None = None

        self.primary = FilePane(app, self, start)
        self.panes.append(self.primary)
        self.active_pane = self.primary
        self.paned.set_start_child(self.primary.box)

        self.title_label = Gtk.Label(label=start.name or "/")
        self.title_label.set_ellipsize(3)  # PANGO_ELLIPSIZE_END
        self.title_label.set_width_chars(13)
        self.title_label.set_max_width_chars(16)
        tab_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        tab_icon = Gtk.Image.new_from_icon_name("folder-symbolic")
        tab_icon.set_pixel_size(15)
        tab_box.append(tab_icon)
        tab_box.append(self.title_label)
        close = Gtk.Button()
        close.set_child(Gtk.Image.new_from_icon_name("window-close-symbolic"))
        close.get_child().set_pixel_size(12)
        close.add_css_class("flat")
        close.set_tooltip_text(app.tr("Close tab (Ctrl+W)"))
        close.connect("clicked", lambda _b: app.close_tab(self))
        tab_box.append(close)
        middle = Gtk.GestureClick()
        middle.set_button(2)
        middle.connect("pressed", lambda _g, _n, _x, _y: app.close_tab(self))
        tab_box.add_controller(middle)
        self.tab_widget = tab_box

        if split:
            self.add_pane(Path.home())

    def add_pane(self, start: Path) -> "FilePane":
        pane = FilePane(self.app, self, start)
        self.panes.append(pane)
        self.active_pane = pane
        self.paned.set_end_child(pane.box)
        GLib.idle_add(lambda: self.paned.set_position(max(320, self.paned.get_width() // 2)))
        return pane

    def remove_secondary(self, pane: "FilePane") -> None:
        if pane is self.primary or pane not in self.panes:
            return
        self.panes.remove(pane)
        if self.active_pane is pane:
            self.active_pane = self.primary
        self.paned.set_end_child(None)
        pane.destroy()

    def update_title(self) -> None:
        name = self.primary.cwd.name or "/"
        self.title_label.set_text(name)


class FilePane:
    """A single directory browser: history, path bar, list/grid views."""

    def __init__(self, app: "FilesApp", tab: FileTab, start: Path):
        self.app = app
        self.tr = app.tr
        self.tab = tab
        self.cwd = self._safe_start(start)
        self.history: list[Path] = [self.cwd]
        self.hist_index = 0
        self.rows: list[dict] = []
        self.visible: list[dict] = []
        self.sel_paths: set[str] = set()
        self.scan_gen = 0
        self.alive = True
        self.path_editing = False
        self._icon_cache: dict[str, str] = {}

        self.box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=5)
        self.box.add_css_class("view")
        self.box.set_margin_top(4)
        self.box.set_margin_bottom(4)
        self.box.set_margin_start(4)
        self.box.set_margin_end(4)
        self._build_pathbar()
        self._build_views()

        # Any click inside the pane marks it as the active command target.
        click = Gtk.GestureClick()
        click.set_button(0)  # any button
        click.connect("pressed", lambda *_a: self.app.set_active_pane(self))
        self.box.add_controller(click)

        self.scan()

    # ---- construction ----------------------------------------------------- #

    @staticmethod
    def _safe_start(start: Path) -> Path:
        try:
            p = Path(start).expanduser()
            if p.is_dir():
                return p.resolve()
        except (OSError, RuntimeError):
            pass
        return Path.home()

    def _build_pathbar(self) -> None:
        bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=3)
        bar.set_margin_start(4)
        bar.set_margin_end(4)

        self.btn_back = self._nav_button("go-previous-symbolic",
                                         self.tr("Back (Alt+Left)"), self.go_back)
        self.btn_forward = self._nav_button("go-next-symbolic",
                                            self.tr("Forward (Alt+Right)"), self.go_forward)
        self.btn_up = self._nav_button("go-up-symbolic",
                                       self.tr("Up one folder (Alt+Up)"), self.go_up)
        self.btn_home = self._nav_button("user-home-symbolic",
                                         self.tr("Home folder"), self.go_home)
        for button in (self.btn_back, self.btn_forward, self.btn_up, self.btn_home):
            bar.append(button)

        self.path_stack = Gtk.Stack()
        self.path_stack.set_hexpand(True)

        crumb_scroll = Gtk.ScrolledWindow()
        crumb_scroll.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.NEVER)
        self.crumbs = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=1)
        self.crumbs.set_margin_top(2)
        self.crumbs.set_margin_bottom(2)
        crumb_scroll.set_child(self.crumbs)
        self.path_stack.add_named(crumb_scroll, "crumbs")

        entry_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        self.path_entry = Gtk.Entry()
        self.path_entry.set_hexpand(True)
        self.path_entry.set_placeholder_text(self.tr("Type a folder path and press Enter"))
        self.path_entry.connect("activate", lambda _e: self.commit_path())
        entry_box.append(self.path_entry)
        self.go_button = icon_button("go-next-symbolic", self.tr("Go to path"), "ghost")
        self.go_button.connect("clicked", lambda _b: self.commit_path())
        entry_box.append(self.go_button)
        self.path_stack.add_named(entry_box, "entry")
        self.path_stack.set_visible_child_name("crumbs")
        bar.append(self.path_stack)

        self.btn_refresh = self._nav_button("view-refresh-symbolic",
                                            self.tr("Refresh (F5)"), self.scan)
        bar.append(self.btn_refresh)
        self.box.append(bar)

    def _nav_button(self, icon: str, tooltip: str, callback) -> Gtk.Button:
        button = icon_button(icon, tooltip, "ghost")
        button.add_css_class("toolbar-btn")
        button.connect("clicked", lambda _b: callback())
        return button

    def _build_views(self) -> None:
        self.view_stack = Gtk.Stack()
        self.view_stack.set_hexpand(True)
        self.view_stack.set_vexpand(True)

        # ---- List view ----
        self.list_scroll = Gtk.ScrolledWindow()
        self.list_scroll.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        self.listbox = Gtk.ListBox()
        self.listbox.set_selection_mode(Gtk.SelectionMode.MULTIPLE)
        self.listbox.set_activate_on_single_click(False)
        self.listbox.connect("row-activated", self._on_list_activated)
        self.listbox.connect("selected-rows-changed", lambda _lb: self._on_selection_changed())
        self.list_scroll.set_child(self.listbox)
        self.view_stack.add_named(self.list_scroll, "list")

        # ---- Grid view ----
        self.grid_scroll = Gtk.ScrolledWindow()
        self.grid_scroll.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        self.flowbox = Gtk.FlowBox()
        self.flowbox.set_selection_mode(Gtk.SelectionMode.MULTIPLE)
        self.flowbox.set_activate_on_single_click(False)
        self.flowbox.set_homogeneous(False)
        self.flowbox.set_min_children_per_line(2)
        self.flowbox.set_max_children_per_line(40)
        self.flowbox.set_column_spacing(6)
        self.flowbox.set_row_spacing(6)
        self.flowbox.connect("child-activated", self._on_flow_activated)
        self.flowbox.connect("selected-children-changed",
                             lambda _fb: self._on_selection_changed())
        self.grid_scroll.set_child(self.flowbox)
        self.view_stack.add_named(self.grid_scroll, "grid")

        self.box.append(self.view_stack)
        self.apply_view_mode(self.app.settings.get("view", "list"))

    # ---- history / navigation -------------------------------------------- #

    def go_back(self) -> None:
        if self.hist_index > 0:
            self.hist_index -= 1
            self.navigate(self.history[self.hist_index], record=False)

    def go_forward(self) -> None:
        if self.hist_index < len(self.history) - 1:
            self.hist_index += 1
            self.navigate(self.history[self.hist_index], record=False)

    def go_up(self) -> None:
        parent = self.cwd.parent
        if parent != self.cwd:
            self.navigate(parent)

    def go_home(self) -> None:
        self.navigate(Path.home())

    def navigate(self, target, record: bool = True) -> bool:
        target = Path(target)
        try:
            resolved = target.expanduser().resolve()
        except (OSError, RuntimeError):
            try:
                resolved = target.absolute()
            except OSError:
                self.app.set_message(self.tr("Location is not available."), "bad")
                return False
        if not resolved.is_dir():
            self.app.set_message(
                self.tr("Not a folder: {}").format(str(resolved)), "bad"
            )
            return False
        if record:
            self.history = self.history[: self.hist_index + 1]
            if not self.history or self.history[-1] != resolved:
                self.history.append(resolved)
            self.hist_index = len(self.history) - 1
        self.cwd = resolved
        self.path_entry.set_text(str(resolved))
        self.tab.update_title()
        self.app.on_pane_navigated(self)
        self.scan()
        self._update_nav_buttons()
        return True

    def _update_nav_buttons(self) -> None:
        self.btn_back.set_sensitive(self.hist_index > 0)
        self.btn_forward.set_sensitive(self.hist_index < len(self.history) - 1)
        self.btn_up.set_sensitive(self.cwd.parent != self.cwd)

    # ---- path editing ----------------------------------------------------- #

    def begin_edit_path(self) -> None:
        self.path_editing = True
        self.path_entry.set_text(str(self.cwd))
        self.path_stack.set_visible_child_name("entry")
        GLib.idle_add(self._focus_entry)

    def _focus_entry(self) -> bool:
        if self.alive and self.path_editing:
            self.path_entry.grab_focus()
            self.path_entry.select_region(0, -1)
        return False

    def commit_path(self) -> None:
        text = self.path_entry.get_text().strip()
        if not text:
            self.cancel_edit_path()
            return
        if self.navigate(Path(text)):
            self.cancel_edit_path(focus_view=True)

    def cancel_edit_path(self, focus_view: bool = False) -> None:
        self.path_editing = False
        self.path_entry.set_text(str(self.cwd))
        self.path_stack.set_visible_child_name("crumbs")
        if focus_view:
            self.view_stack.grab_focus()

    # ---- breadcrumbs ------------------------------------------------------ #

    def rebuild_crumbs(self) -> None:
        while self.crumbs.get_first_child() is not None:
            self.crumbs.remove(self.crumbs.get_first_child())

        acc = Path("/")
        root_btn = Gtk.Button(label=self.tr("Root"))
        root_btn.set_has_frame(False)
        root_btn.add_css_class("toolbar-btn")
        root_btn.connect("clicked", lambda _b: self.navigate(Path("/")))
        self.crumbs.append(root_btn)

        parts = [p for p in self.cwd.parts if p not in ("/", "")]
        for part in parts:
            acc = acc / part
            target = acc
            chevron = Gtk.Image.new_from_icon_name("pan-end-symbolic")
            chevron.set_pixel_size(11)
            chevron.add_css_class("dim-label")
            self.crumbs.append(chevron)
            button = Gtk.Button(label=part)
            button.set_has_frame(False)
            button.add_css_class("toolbar-btn")
            button.set_tooltip_text(str(target))
            button.connect("clicked", lambda _b, t=target: self.navigate(t))
            self.crumbs.append(button)

    # ---- scanning / filtering / sorting ----------------------------------- #

    def scan(self) -> None:
        if not self.alive:
            return
        self.scan_gen += 1
        generation = self.scan_gen
        folder = self.cwd

        def work():
            collected: list[dict] = []
            error: str | None = None
            try:
                with os.scandir(folder) as iterator:
                    for entry in iterator:
                        try:
                            is_dir = entry.is_dir(follow_symlinks=True)
                            stat = entry.stat(follow_symlinks=True)
                            collected.append({
                                "name": entry.name,
                                "path": Path(entry.path),
                                "dir": is_dir,
                                "size": 0 if is_dir else stat.st_size,
                                "mtime": stat.st_mtime,
                            })
                        except (OSError, PermissionError):
                            # Unreadable entry: still show its name.
                            collected.append({
                                "name": entry.name,
                                "path": Path(entry.path),
                                "dir": False,
                                "size": 0,
                                "mtime": 0.0,
                            })
            except PermissionError:
                error = self.tr("Permission denied for {}").format(str(folder))
            except OSError as exc:
                error = self.tr("Could not read folder: {}").format(str(exc))
            GLib.idle_add(self._apply_scan, generation, collected, error)

        run_daemon_thread(work)

    def _apply_scan(self, generation: int, rows: list[dict], error: str | None) -> bool:
        if not self.alive or generation != self.scan_gen:
            return False
        self.rows = rows
        if error:
            self.app.set_message(error, "bad")
        else:
            self.app.set_message("")
        self.refilter()
        self.rebuild_crumbs()
        self._update_nav_buttons()
        return False

    def refilter(self) -> None:
        if not self.alive:
            return
        show_hidden = bool(self.app.settings.get("hidden", False))
        query = self.app.search.get_text().strip().casefold() if self.app.search else ""
        filtered = []
        for row in self.rows:
            if not show_hidden and row["name"].startswith("."):
                continue
            if query and query not in row["name"].casefold():
                continue
            filtered.append(row)
        self.visible = self._sort_rows(filtered)
        self._populate_views()
        self.app.update_status(self)

    def _sort_rows(self, rows: list[dict]) -> list[dict]:
        key = self.app.settings.get("sort", "name")
        ascending = bool(self.app.settings.get("ascending", True))
        directories = [r for r in rows if r["dir"]]
        files = [r for r in rows if not r["dir"]]

        def sort_key(row: dict):
            if key == "size":
                primary = row["size"]
            elif key == "type":
                primary = row["path"].suffix.casefold()
            elif key == "modified":
                primary = row["mtime"]
            else:
                primary = row["name"].casefold()
            return (primary, row["name"].casefold())

        directories.sort(key=sort_key, reverse=not ascending)
        files.sort(key=sort_key, reverse=not ascending)
        return directories + files

    def apply_view_mode(self, mode: str) -> None:
        if mode == "grid":
            self.view_stack.set_visible_child_name("grid")
        else:
            self.view_stack.set_visible_child_name("list")
        GLib.idle_add(self.restore_selection)

    # ---- row construction ------------------------------------------------- #

    def _cached_icon(self, path: Path, is_dir: bool) -> str:
        suffix = "dir" if is_dir else path.suffix.lower()
        if suffix not in self._icon_cache:
            self._icon_cache[suffix] = icon_name_for_path(path, is_dir)
        return self._icon_cache[suffix]

    def _populate_views(self) -> None:
        # Preserve the current selection across rebuilds.
        preserved = set(self.sel_paths)
        while self.listbox.get_first_child() is not None:
            self.listbox.remove(self.listbox.get_first_child())
        while self.flowbox.get_first_child() is not None:
            self.flowbox.remove(self.flowbox.get_first_child())

        icon_size = int(self.app.settings.get("icon_size", 32))
        for row in self.visible:
            self.listbox.append(self._build_list_row(row))
            self.flowbox.append(self._build_grid_child(row, icon_size))

        if preserved:
            self.sel_paths = preserved
            self.restore_selection()

    def _build_list_row(self, row: dict) -> Gtk.ListBoxRow:
        path: Path = row["path"]
        list_row = Gtk.ListBoxRow()
        list_row.path = path  # type: ignore[attr-defined]
        box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        box.set_margin_top(4)
        box.set_margin_bottom(4)
        box.set_margin_start(6)
        box.set_margin_end(6)

        icon = Gtk.Image.new_from_icon_name(self._cached_icon(path, row["dir"]))
        icon.set_pixel_size(18)
        box.append(icon)

        text_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
        text_box.set_hexpand(True)
        name = Gtk.Label(label=row["name"], xalign=0)
        name.add_css_class("row-title")
        name.set_ellipsize(3)
        text_box.append(name)

        kind = self.tr("Folder") if row["dir"] else self._type_description(path)
        sub = Gtk.Label(xalign=0)
        sub.add_css_class("row-sub")
        sub.set_ellipsize(3)
        sub.set_text(f"{fmt_date(row['mtime'])}  -  {kind}")
        text_box.append(sub)
        box.append(text_box)

        if not row["dir"]:
            size_label = Gtk.Label(label=fmt_size(row["size"]))
            size_label.add_css_class("dim-label")
            size_label.set_width_chars(9)
            size_label.set_xalign(1)
            box.append(size_label)

        list_row.set_child(box)
        self._attach_context_gesture(list_row, path)
        return list_row

    def _build_grid_child(self, row: dict, icon_size: int) -> Gtk.FlowBoxChild:
        path: Path = row["path"]
        child = Gtk.FlowBoxChild()
        child.path = path  # type: ignore[attr-defined]
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=5)
        card.add_css_class("card")
        card.set_size_request(112, 104)

        icon = Gtk.Image.new_from_icon_name(self._cached_icon(path, row["dir"]))
        # The stored preference is the base size; cards render ~40 px at the
        # default 32 px preference while remaining responsive to the scale.
        icon.set_pixel_size(max(16, int(round(icon_size * 1.25))))
        icon.set_halign(Gtk.Align.CENTER)
        card.append(icon)

        name = Gtk.Label(label=row["name"])
        name.add_css_class("row-title")
        name.set_wrap(True)
        name.set_max_width_chars(13)
        name.set_ellipsize(3)
        name.set_lines(2)
        name.set_justify(Gtk.Justification.CENTER)
        card.append(name)

        child.set_child(card)
        self._attach_context_gesture(child, path)
        return child

    def _type_description(self, path: Path) -> str:
        try:
            content_type = Gio.content_type_guess(path.name, None)[0]
            description = Gio.content_type_get_description(content_type)
            if description:
                return str(description)
        except GLib.Error:
            pass
        suffix = path.suffix.lstrip(".").upper()
        return suffix if suffix else self.tr("File")

    def _attach_context_gesture(self, widget: Gtk.Widget, path: Path) -> None:
        gesture = Gtk.GestureClick()
        gesture.set_button(3)

        def on_pressed(_g, _n, x, y):
            self.app.set_active_pane(self)
            if str(path) not in self.sel_paths:
                self._select_only(path)
            self.app.show_context_menu(self, widget, path, x, y)

        gesture.connect("pressed", on_pressed)
        widget.add_controller(gesture)

    # ---- selection / activation ------------------------------------------- #

    def _select_only(self, path: Path) -> None:
        self.listbox.unselect_all()
        self.flowbox.unselect_all()
        for row in self._all_list_rows():
            if getattr(row, "path", None) == path:
                self.listbox.select_row(row)
        for child in self._all_flow_children():
            if getattr(child, "path", None) == path:
                self.flowbox.select_child(child)
        self.sel_paths = {str(path)}
        self.app.update_status(self)

    def _all_list_rows(self) -> list[Gtk.ListBoxRow]:
        result = []
        child = self.listbox.get_first_child()
        while child is not None:
            if isinstance(child, Gtk.ListBoxRow):
                result.append(child)
            child = child.get_next_sibling()
        return result

    def _all_flow_children(self) -> list[Gtk.FlowBoxChild]:
        result = []
        child = self.flowbox.get_first_child()
        while child is not None:
            if isinstance(child, Gtk.FlowBoxChild):
                result.append(child)
            child = child.get_next_sibling()
        return result

    def _on_selection_changed(self) -> None:
        paths = self.selected_paths()
        self.sel_paths = {str(p) for p in paths}
        self.app.update_status(self)

    def selected_paths(self) -> list[Path]:
        mode = self.app.settings.get("view", "list")
        paths: list[Path] = []
        if mode == "grid":
            for child in self.flowbox.get_selected_children():
                path = getattr(child, "path", None)
                if path is not None:
                    paths.append(path)
        else:
            for row in self.listbox.get_selected_rows():
                path = getattr(row, "path", None)
                if path is not None:
                    paths.append(path)
        return paths

    def restore_selection(self) -> None:
        wanted = set(self.sel_paths)
        if not wanted:
            return
        mode = self.app.settings.get("view", "list")
        if mode == "grid":
            for child in self._all_flow_children():
                if str(getattr(child, "path", "")) in wanted:
                    self.flowbox.select_child(child)
        else:
            for row in self._all_list_rows():
                if str(getattr(row, "path", "")) in wanted:
                    self.listbox.select_row(row)

    def select_path_after_refresh(self, path: Path) -> None:
        self.sel_paths = {str(path)}
        GLib.idle_add(self.restore_selection)

    def _on_list_activated(self, _listbox, row: Gtk.ListBoxRow) -> None:
        path = getattr(row, "path", None)
        if path is not None:
            self.activate_path(path)

    def _on_flow_activated(self, _flowbox, child: Gtk.FlowBoxChild) -> None:
        path = getattr(child, "path", None)
        if path is not None:
            self.activate_path(path)

    def activate_path(self, path: Path) -> None:
        try:
            if path.is_dir():
                self.navigate(path)
            else:
                launch_path(path, self.app.win)
        except (OSError, GLib.Error) as exc:
            self.app.set_message(self.tr("Could not open: {}").format(exc), "bad")

    def destroy(self) -> None:
        self.alive = False


FILE_DEFAULTS = {
    "view": "list",
    "sort": "name",
    "ascending": True,
    "icon_size": 32,
    "hidden": False,
    "confirm_delete": True,
    "sidebar": True,
    "double_click": True,
    "remember_location": True,
    "last_location": "",
}


class FilesApp:
    """Controller for the multi-tab, split-pane file manager."""

    def __init__(self, win: Gtk.ApplicationWindow, tr):
        self.win = win
        self.tr = tr
        self.settings = load_app_settings("files", FILE_DEFAULTS)
        # Fill any missing keys introduced by newer versions.
        for key, value in FILE_DEFAULTS.items():
            self.settings.setdefault(key, value)

        self.tabs: list[FileTab] = []
        self.active_tab: FileTab | None = None
        self.active_pane: FilePane | None = None
        # Clipboard state shared by every tab: (operation, [Path]).
        self.clipboard: tuple[str, list[Path]] | None = None
        self._message_id = 0
        self._busy = 0
        self._icon_debounce = 0
        self.sidebar_rows: dict[str, Gtk.ListBoxRow] = {}

        self._build_ui()
        self._bind_keys()

        start = self._initial_location()
        self.add_tab(start)
        self.apply_sidebar_visibility()
        self.update_toggle_buttons()
        win.connect("close-request", self._on_close)

    # ---- setup ------------------------------------------------------------ #

    def _initial_location(self) -> Path:
        if self.settings.get("remember_location", True):
            raw = str(self.settings.get("last_location", "")).strip()
            if raw:
                candidate = Path(raw)
                try:
                    if candidate.is_dir():
                        return candidate.resolve()
                except OSError:
                    pass
        return Path.home()

    def persist(self) -> None:
        save_app_settings("files", self.settings)

    def _build_ui(self) -> None:
        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        root.set_margin_top(10)
        root.set_margin_bottom(8)
        root.set_margin_start(10)
        root.set_margin_end(10)
        self.win.set_child(root)

        root.append(self._build_action_toolbar())
        root.append(self._build_view_toolbar())

        body = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        body.set_vexpand(True)
        self.sidebar = self._build_sidebar()
        self.sidebar_revealer = Gtk.Revealer()
        self.sidebar_revealer.set_transition_type(Gtk.RevealerTransitionType.SLIDE_RIGHT)
        self.sidebar_revealer.set_child(self.sidebar)
        body.append(self.sidebar_revealer)

        self.nb = Gtk.Notebook()
        self.nb.set_scrollable(True)
        self.nb.set_hexpand(True)
        self.nb.set_vexpand(True)
        self.nb.connect("switch-page", self._on_switch_page)
        body.append(self.nb)
        root.append(body)

        root.append(self._build_statusbar())

    def _build_action_toolbar(self) -> Gtk.Box:
        bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)

        new_folder = text_icon_button(
            self.tr("New Folder"), "folder-new-symbolic",
            self.tr("Create a new folder (Ctrl+Shift+N)"), "ghost")
        new_folder.connect("clicked", lambda _b: self.new_folder_dialog())
        bar.append(new_folder)

        new_file = text_icon_button(
            self.tr("New File"), "document-new-symbolic",
            self.tr("Create a new text file"), "ghost")
        new_file.connect("clicked", lambda _b: self.new_file_dialog())
        bar.append(new_file)

        bar.append(self._vsep())

        self.btn_cut = icon_button("edit-cut-symbolic", self.tr("Cut (Ctrl+X)"))
        self.btn_copy = icon_button("edit-copy-symbolic", self.tr("Copy (Ctrl+C)"))
        self.btn_paste = icon_button("edit-paste-symbolic", self.tr("Paste (Ctrl+V)"))
        self.btn_cut.connect("clicked", lambda _b: self.cut_selected())
        self.btn_copy.connect("clicked", lambda _b: self.copy_selected())
        self.btn_paste.connect("clicked", lambda _b: self.paste())
        for button in (self.btn_cut, self.btn_copy, self.btn_paste):
            bar.append(button)

        bar.append(self._vsep())

        self.btn_rename = icon_button("insert-text-symbolic",
                                      self.tr("Rename (F2)"))
        self.btn_rename.connect("clicked", lambda _b: self.rename_selected())
        bar.append(self.btn_rename)

        self.btn_trash = icon_button("user-trash-symbolic",
                                     self.tr("Move to Trash (Delete)"))
        self.btn_trash.connect("clicked", lambda _b: self.trash_selected())
        bar.append(self.btn_trash)

        self.btn_delete = icon_button("edit-delete-symbolic",
                                      self.tr("Delete permanently (Shift+Delete)"))
        self.btn_delete.connect("clicked", lambda _b: self.delete_permanently())
        bar.append(self.btn_delete)

        bar.append(self._vsep())

        # Compress menu
        self.compress_button = Gtk.MenuButton()
        compress_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=5)
        ci = Gtk.Image.new_from_icon_name("document-save-as-symbolic")
        ci.set_pixel_size(16)
        compress_box.append(ci)
        compress_box.append(Gtk.Label(label=self.tr("Compress")))
        arrow = Gtk.Image.new_from_icon_name("pan-down-symbolic")
        arrow.set_pixel_size(12)
        compress_box.append(arrow)
        self.compress_button.set_child(compress_box)
        self.compress_button.add_css_class("ghost")
        self.compress_button.set_tooltip_text(self.tr("Create an archive from the selection"))
        self.compress_button.set_popover(self._build_compress_popover())
        bar.append(self.compress_button)

        extract = text_icon_button(
            self.tr("Extract"), "folder-download-symbolic",
            self.tr("Extract the selected archive here"))
        extract.connect("clicked", lambda _b: self.extract_selected())
        bar.append(extract)

        # Spinner + busy text
        self.spinner = Gtk.Spinner()
        self.busy_label = Gtk.Label()
        self.busy_label.add_css_class("dim-label")
        bar.append(self._vsep())
        bar.append(self.spinner)
        bar.append(self.busy_label)

        spacer = Gtk.Box()
        spacer.set_hexpand(True)
        bar.append(spacer)

        actions = Gtk.MenuButton()
        actions.set_icon_name("open-menu-symbolic")
        actions.add_css_class("ghost")
        actions.set_tooltip_text(self.tr("More actions"))
        actions.set_popover(self._build_actions_popover())
        bar.append(actions)
        return bar

    def _build_view_toolbar(self) -> Gtk.Box:
        bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)

        self.search = Gtk.SearchEntry()
        self.search.set_placeholder_text(self.tr("Search this folder... (Ctrl+F)"))
        self.search.set_width_chars(24)
        self.search.connect("search-changed", lambda _e: self._on_search_changed())
        bar.append(self.search)

        spacer = Gtk.Box()
        spacer.set_hexpand(True)
        bar.append(spacer)

        # Sort menu
        sort_button = Gtk.MenuButton()
        sort_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=5)
        si = Gtk.Image.new_from_icon_name("view-list-symbolic")
        si.set_pixel_size(15)
        sort_box.append(si)
        self.sort_label = Gtk.Label(label=self._sort_display_name())
        sort_box.append(self.sort_label)
        arrow = Gtk.Image.new_from_icon_name("pan-down-symbolic")
        arrow.set_pixel_size(12)
        sort_box.append(arrow)
        sort_button.set_child(sort_box)
        sort_button.add_css_class("ghost")
        sort_button.set_tooltip_text(self.tr("Sort order"))
        self.sort_popover = self._build_sort_popover()
        sort_button.set_popover(self.sort_popover)
        bar.append(sort_button)

        self.view_seg, self.view_set_active = segmented(
            [("list", self.tr("List")), ("grid", self.tr("Grid"))],
            self.settings.get("view", "list"),
            self._on_view_picked,
            icons={"list": "view-list-symbolic", "grid": "view-grid-symbolic"},
        )
        bar.append(self.view_seg)

        self.hidden_btn = Gtk.Button(label=self.tr("Hidden"))
        self.hidden_btn.add_css_class("ghost")
        self.hidden_btn.set_tooltip_text(self.tr("Show or hide dot-files (Ctrl+H)"))
        self.hidden_btn.connect("clicked", lambda _b: self.toggle_hidden())
        bar.append(self.hidden_btn)

        self.split_btn = text_icon_button(
            self.tr("Split"), "view-grid-symbolic",
            self.tr("Toggle split pane for this tab (F3)"))
        self.split_btn.connect("clicked", lambda _b: self.toggle_split())
        bar.append(self.split_btn)

        self.sidebar_btn = icon_button(
            "sidebar-show-symbolic", self.tr("Toggle places sidebar (F9)"))
        self.sidebar_btn.connect("clicked", lambda _b: self.toggle_sidebar())
        bar.append(self.sidebar_btn)

        prefs_btn = icon_button(
            "preferences-system-symbolic", self.tr("Preferences (Ctrl+,)"))
        prefs_btn.connect("clicked", lambda _b: self.open_preferences())
        bar.append(prefs_btn)

        help_btn = icon_button(
            "dialog-information-symbolic", self.tr("Keyboard shortcuts (F1 or Ctrl+?)"))
        help_btn.connect("clicked", lambda _b: self.show_help())
        bar.append(help_btn)
        return bar

    def _build_statusbar(self) -> Gtk.Box:
        bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        bar.set_margin_top(2)
        self.count_label = Gtk.Label(xalign=0)
        self.count_label.add_css_class("dim-label")
        bar.append(self.count_label)

        self.selection_label = Gtk.Label(xalign=0)
        self.selection_label.add_css_class("dim-label")
        self.selection_label.set_hexpand(True)
        self.selection_label.set_ellipsize(3)
        bar.append(self.selection_label)

        self.message_label = Gtk.Label(xalign=0)
        self.message_label.set_ellipsize(3)
        self.message_label.add_css_class("dim-label")
        bar.append(self.message_label)

        self.free_label = Gtk.Label(xalign=1)
        self.free_label.add_css_class("dim-label")
        bar.append(self.free_label)
        return bar

    @staticmethod
    def _vsep() -> Gtk.Separator:
        sep = Gtk.Separator(orientation=Gtk.Orientation.VERTICAL)
        sep.set_margin_start(3)
        sep.set_margin_end(3)
        return sep

    # ---- sidebar ---------------------------------------------------------- #

    def _build_sidebar(self) -> Gtk.Widget:
        outer = Gtk.ScrolledWindow()
        outer.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        outer.set_size_request(188, -1)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        box.add_css_class("card")
        box.set_margin_top(2)
        box.set_margin_bottom(2)

        places_title = Gtk.Label(label=self.tr("PLACES"), xalign=0)
        places_title.add_css_class("section-title")
        box.append(places_title)

        self.places_list = Gtk.ListBox()
        self.places_list.set_activate_on_single_click(True)
        self.places_list.connect("row-activated", self._on_place_activated)
        home = Path.home()
        places = [
            (self.tr("Home"), home, "user-home-symbolic"),
            (self.tr("Desktop"), home / "Desktop", "user-desktop-symbolic"),
            (self.tr("Documents"), home / "Documents", "folder-documents-symbolic"),
            (self.tr("Downloads"), home / "Downloads", "folder-download-symbolic"),
            (self.tr("Music"), home / "Music", "folder-music-symbolic"),
            (self.tr("Pictures"), home / "Pictures", "folder-pictures-symbolic"),
            (self.tr("Videos"), home / "Videos", "folder-videos-symbolic"),
        ]
        for label, path, icon in places:
            row = self._sidebar_row(label, icon, path)
            self.places_list.append(row)
        box.append(self.places_list)

        devices_title = Gtk.Label(label=self.tr("DEVICES"), xalign=0)
        devices_title.add_css_class("section-title")
        devices_title.set_margin_top(6)
        box.append(devices_title)

        self.devices_list = Gtk.ListBox()
        self.devices_list.set_activate_on_single_click(True)
        self.devices_list.connect("row-activated", self._on_place_activated)
        box.append(self.devices_list)
        self._rebuild_devices()

        monitor = Gio.VolumeMonitor.get()
        monitor.connect("mount-added", lambda *_a: GLib.idle_add(self._rebuild_devices))
        monitor.connect("mount-removed", lambda *_a: GLib.idle_add(self._rebuild_devices))

        outer.set_child(box)
        return outer

    def _sidebar_row(self, label: str, icon_name: str, path: Path,
                     gicon=None) -> Gtk.ListBoxRow:
        row = Gtk.ListBoxRow()
        row.add_css_class("sidebar-row")
        row.path = path  # type: ignore[attr-defined]
        content = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=9)
        image = Gtk.Image()
        image.set_pixel_size(16)
        if gicon is not None:
            image.set_from_gicon(gicon)
        else:
            image.set_from_icon_name(icon_name)
        content.append(image)
        text = Gtk.Label(label=label, xalign=0)
        text.set_ellipsize(3)
        content.append(text)
        row.set_child(content)
        self.sidebar_rows[str(path)] = row
        return row

    def _rebuild_devices(self) -> bool:
        if not hasattr(self, "devices_list"):
            return False
        while self.devices_list.get_first_child() is not None:
            self.devices_list.remove(self.devices_list.get_first_child())
        try:
            mounts = Gio.VolumeMonitor.get().get_mounts()
        except GLib.Error:
            mounts = []
        for mount in mounts:
            try:
                root = mount.get_root()
                path_text = root.get_path() if root is not None else None
                if not path_text:
                    continue
                path = Path(path_text)
                icon = mount.get_icon()
                row = self._sidebar_row(mount.get_name() or str(path),
                                        "drive-harddisk-symbolic", path, icon)
                self.devices_list.append(row)
            except (GLib.Error, OSError):
                continue
        if self.devices_list.get_first_child() is None:
            empty = Gtk.Label(label=self.tr("No mounted drives"))
            empty.add_css_class("dim-label")
            empty.set_xalign(0)
            empty.set_margin_start(10)
            empty.set_margin_top(4)
            empty.set_margin_bottom(6)
            self.devices_list.append(empty)
        self.update_sidebar_active()
        return False

    def _on_place_activated(self, _listbox, row: Gtk.ListBoxRow) -> None:
        path = getattr(row, "path", None)
        pane = self.active_pane
        if path is not None and pane is not None:
            pane.navigate(path)

    def update_sidebar_active(self) -> None:
        cwd = self.active_pane.cwd if self.active_pane else None
        for key, row in self.sidebar_rows.items():
            active = cwd is not None and (
                str(cwd) == key or key != str(Path.home()) and str(cwd).startswith(key + os.sep)
            )
            if active:
                row.add_css_class("active")
            else:
                row.remove_css_class("active")

    def apply_sidebar_visibility(self) -> None:
        show = bool(self.settings.get("sidebar", True))
        self.sidebar_revealer.set_reveal_child(show)

    # ---- popovers / menus ------------------------------------------------- #

    def _build_compress_popover(self) -> Gtk.Popover:
        rows = [
            menu_row("document-save-as-symbolic", self.tr("Create ZIP archive..."),
                     lambda: self.compress("zip")),
            menu_row("document-save-as-symbolic", self.tr("Create tar.gz archive..."),
                     lambda: self.compress("tar.gz")),
        ]
        if shutil.which("7z") or shutil.which("7za"):
            rows.append(menu_row("document-save-as-symbolic",
                                self.tr("Create 7z archive..."),
                                lambda: self.compress("7z")))
        popover = Gtk.Popover()
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        box.add_css_class("popover-list")
        for row in rows:
            box.append(row)
        popover.set_child(box)
        return popover

    def _build_actions_popover(self) -> Gtk.Popover:
        rows = [
            menu_row("document-open-symbolic", self.tr("Open"),
                     self.action_open),
            menu_row("utilities-terminal-symbolic", self.tr("Open in Terminal"),
                     self.open_terminal),
            Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL),
            menu_row("folder-new-symbolic", self.tr("New Folder"),
                     self.new_folder_dialog),
            menu_row("document-new-symbolic", self.tr("New Text File"),
                     self.new_file_dialog),
            Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL),
            menu_row("edit-cut-symbolic", self.tr("Cut"), self.cut_selected),
            menu_row("edit-copy-symbolic", self.tr("Copy"), self.copy_selected),
            menu_row("edit-paste-symbolic", self.tr("Paste"), self.paste),
            menu_row("insert-text-symbolic", self.tr("Rename"),
                     self.rename_selected),
            Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL),
            menu_row("view-refresh-symbolic", self.tr("Refresh"),
                     lambda: self.active_pane and self.active_pane.scan()),
            menu_row("edit-find-symbolic", self.tr("Search"), self.focus_search),
            Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL),
            menu_row("dialog-information-symbolic", self.tr("Properties"),
                     lambda: self.show_properties(None)),
            menu_row("preferences-system-symbolic", self.tr("Preferences"),
                     self.open_preferences),
        ]
        popover = Gtk.Popover()
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        box.add_css_class("popover-list")
        scroller = Gtk.ScrolledWindow()
        scroller.set_propagate_natural_height(True)
        scroller.set_max_content_height(560)
        scroller.set_child(box)
        for row in rows:
            box.append(row)
        popover.set_child(scroller)
        return popover

    def _build_sort_popover(self) -> Gtk.Popover:
        popover = Gtk.Popover()
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        box.add_css_class("popover-list")
        title = Gtk.Label(label=self.tr("Sort by"), xalign=0)
        title.add_css_class("section-title")
        box.append(title)

        self.sort_checks: dict[str, Gtk.CheckButton] = {}
        group: Gtk.CheckButton | None = None
        for key, label in (
            ("name", self.tr("Name")),
            ("size", self.tr("Size")),
            ("type", self.tr("Type")),
            ("modified", self.tr("Modified")),
        ):
            check = Gtk.CheckButton(label=label)
            if group is None:
                group = check
            else:
                check.set_group(group)
            check.set_active(self.settings.get("sort", "name") == key)

            def on_toggled(button, sort_key=key):
                if button.get_active():
                    self.settings["sort"] = sort_key
                    self.sort_label.set_text(self._sort_display_name(sort_key))
                    self.persist()
                    self._refilter_all()

            check.connect("toggled", on_toggled)
            box.append(check)
            self.sort_checks[key] = check

        box.append(Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL))
        asc_row, self.asc_switch = switch_row(
            self.tr("Ascending order"),
            bool(self.settings.get("ascending", True)),
            self._on_ascending_changed,
        )
        box.append(asc_row)
        popover.set_child(box)
        popover.connect("show", self._sync_sort_controls)
        return popover

    def _sync_sort_controls(self, *_a) -> None:
        current = self.settings.get("sort", "name")
        for key, check in getattr(self, "sort_checks", {}).items():
            if check.get_active() != (key == current):
                check.set_active(key == current)
        if hasattr(self, "asc_switch"):
            self.asc_switch.set_active(bool(self.settings.get("ascending", True)))

    def _sort_display_name(self, key: str | None = None) -> str:
        key = key or self.settings.get("sort", "name")
        return {
            "name": self.tr("Name"),
            "size": self.tr("Size"),
            "type": self.tr("Type"),
            "modified": self.tr("Modified"),
        }.get(key, self.tr("Name"))

    def show_context_menu(self, pane: FilePane, parent: Gtk.Widget,
                          path: Path, x: float, y: float) -> None:
        is_archive = self._is_archive(path)
        rows = [
            menu_row("document-open-symbolic", self.tr("Open"),
                     lambda: pane.activate_path(path)),
            menu_row("utilities-terminal-symbolic", self.tr("Open in Terminal"),
                     lambda: self.open_terminal()),
            Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL),
            menu_row("folder-new-symbolic", self.tr("New Folder"),
                     self.new_folder_dialog),
            menu_row("document-new-symbolic", self.tr("New Text File"),
                     self.new_file_dialog),
            Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL),
            menu_row("edit-cut-symbolic", self.tr("Cut"), self.cut_selected),
            menu_row("edit-copy-symbolic", self.tr("Copy"), self.copy_selected),
            menu_row("edit-paste-symbolic", self.tr("Paste"), self.paste),
            menu_row("insert-text-symbolic", self.tr("Rename"),
                     self.rename_selected),
            Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL),
        ]
        if is_archive:
            rows.append(menu_row("folder-download-symbolic",
                                 self.tr("Extract Here"),
                                 self.extract_selected))
        rows += [
            menu_row("user-trash-symbolic", self.tr("Move to Trash"),
                     self.trash_selected),
            menu_row("edit-delete-symbolic", self.tr("Delete Permanently"),
                     self.delete_permanently, destructive=True),
            Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL),
            menu_row("document-save-as-symbolic", self.tr("Create ZIP..."),
                     lambda: self.compress("zip")),
            menu_row("document-save-as-symbolic", self.tr("Create tar.gz..."),
                     lambda: self.compress("tar.gz")),
        ]
        if shutil.which("7z") or shutil.which("7za"):
            rows.append(menu_row("document-save-as-symbolic",
                                 self.tr("Create 7z..."),
                                 lambda: self.compress("7z")))
        rows += [
            Gtk.Separator(orientation=Gtk.Orientation.HORIZONTAL),
            menu_row("dialog-information-symbolic", self.tr("Properties"),
                     lambda: self.show_properties([path])),
        ]
        popover_menu(parent, rows, x, y)

    # ---- tabs / panes ----------------------------------------------------- #

    def add_tab(self, start: Path | None = None) -> FileTab:
        if start is None:
            start = Path.home()
        tab = FileTab(self, start)
        self.tabs.append(tab)
        page_index = self.nb.append_page(tab.paned, tab.tab_widget)
        self.nb.set_current_page(page_index)
        self.active_tab = tab
        self.active_pane = tab.primary
        self.update_sidebar_active()
        self.update_status(self.active_pane)
        return tab

    def close_tab(self, tab: FileTab | None = None) -> None:
        tab = tab or self.active_tab
        if tab is None:
            return
        if len(self.tabs) == 1:
            # The notebook must never be left with zero pages.
            if len(tab.panes) > 1:
                tab.remove_secondary(tab.panes[1])
            tab.primary.history = [Path.home()]
            tab.primary.hist_index = 0
            tab.primary.navigate(Path.home())
            self.set_message(self.tr("Last tab closed; a fresh Home tab was opened."))
            return
        page_index = self.nb.page_num(tab.paned)
        if page_index >= 0:
            self.nb.remove_page(page_index)
        for pane in tab.panes:
            pane.destroy()
        if tab in self.tabs:
            self.tabs.remove(tab)
        if self.active_tab is tab:
            index = max(0, min(page_index, self.nb.get_n_pages() - 1))
            self.nb.set_current_page(index)

    def _on_switch_page(self, _notebook, page, index: int) -> None:
        tab = self._tab_for_page(page)
        if tab is None:
            return
        self.active_tab = tab
        self.active_pane = tab.active_pane or tab.primary
        self.update_sidebar_active()
        self.update_status(self.active_pane)

    def _tab_for_page(self, page) -> FileTab | None:
        for tab in self.tabs:
            if tab.paned is page:
                return tab
        return None

    def on_pane_navigated(self, pane: FilePane) -> None:
        if self.settings.get("remember_location", True):
            self.settings["last_location"] = str(pane.cwd)
            self.persist()
        self.update_sidebar_active()
        self.update_status(pane)

    def set_active_pane(self, pane: FilePane) -> None:
        if self.active_tab is not None:
            self.active_tab.active_pane = pane
        self.active_pane = pane
        self.update_sidebar_active()
        self.update_status(pane)

    def toggle_split(self) -> None:
        tab = self.active_tab
        if tab is None:
            return
        if len(tab.panes) > 1:
            tab.remove_secondary(tab.panes[1])
        else:
            tab.add_pane(Path.home())
        self.update_toggle_buttons()

    def toggle_sidebar(self) -> None:
        self.settings["sidebar"] = not self.settings.get("sidebar", True)
        self.persist()
        self.apply_sidebar_visibility()
        self.update_toggle_buttons()

    def toggle_hidden(self) -> None:
        self.settings["hidden"] = not self.settings.get("hidden", False)
        self.persist()
        self._refilter_all()
        self.update_toggle_buttons()

    def _on_view_picked(self, mode: str) -> None:
        self.settings["view"] = mode
        self.persist()
        for tab in self.tabs:
            for pane in tab.panes:
                pane.apply_view_mode(mode)

    def _on_ascending_changed(self, active: bool) -> None:
        self.settings["ascending"] = active
        self.persist()
        self._refilter_all()

    def _refilter_all(self) -> None:
        for tab in self.tabs:
            for pane in tab.panes:
                pane.refilter()

    def _rescan_all(self) -> None:
        for tab in self.tabs:
            for pane in tab.panes:
                pane.scan()

    def update_toggle_buttons(self) -> None:
        if hasattr(self, "hidden_btn"):
            if self.settings.get("hidden", False):
                self.hidden_btn.add_css_class("active")
            else:
                self.hidden_btn.remove_css_class("active")
        if hasattr(self, "sidebar_btn"):
            if self.settings.get("sidebar", True):
                self.sidebar_btn.add_css_class("active")
            else:
                self.sidebar_btn.remove_css_class("active")

    # ---- search ----------------------------------------------------------- #

    def _on_search_changed(self) -> None:
        pane = self.active_pane
        if pane is not None:
            pane.refilter()

    def focus_search(self) -> None:
        self.search.grab_focus()
        self.search.select_region(0, -1)

    # ---- status / jobs ---------------------------------------------------- #

    def set_message(self, text: str, kind: str = "") -> None:
        if not hasattr(self, "message_label"):
            return
        if self._message_id:
            GLib.source_remove(self._message_id)
            self._message_id = 0
        self.message_label.set_text(text or "")
        for css in ("ok", "warn", "bad"):
            self.message_label.remove_css_class(css)
        if kind:
            self.message_label.add_css_class(kind)
        if text:
            self._message_id = GLib.timeout_add_seconds(7, self._clear_message)

    def _clear_message(self) -> bool:
        self._message_id = 0
        self.message_label.set_text("")
        return False

    def update_status(self, pane: FilePane | None) -> None:
        if pane is None or pane is not self.active_pane:
            return
        shown = len(pane.visible)
        total = len(pane.rows)
        query = self.search.get_text().strip() if hasattr(self, "search") else ""
        if query:
            self.count_label.set_text(
                self.tr("{shown} of {total} items").format(shown=shown, total=total))
        else:
            self.count_label.set_text(
                self.tr("{n} items").format(n=shown))

        selected = pane.selected_paths()
        if not selected:
            self.selection_label.set_text("")
        elif len(selected) == 1:
            path = selected[0]
            size_text = ""
            for row in pane.rows:
                if row["path"] == path:
                    size_text = "" if row["dir"] else "  -  " + fmt_size(row["size"])
                    break
            self.selection_label.set_text(path.name + size_text)
        else:
            self.selection_label.set_text(self.tr("{n} items selected").format(n=len(selected)))

        try:
            usage = shutil.disk_usage(str(pane.cwd))
            self.free_label.set_text(self.tr("{size} free").format(size=fmt_size(usage.free)))
        except OSError:
            self.free_label.set_text("")

    def run_job(self, message: str, work, done=None) -> None:
        self._busy += 1
        if self._busy == 1:
            self.spinner.start()
        self.busy_label.set_text(message)

        def runner():
            result = None
            error: Exception | None = None
            try:
                result = work()
            except Exception as exc:  # surfaced through the status bar/dialog
                error = exc
            GLib.idle_add(self._job_finished, result, error, done)

        run_daemon_thread(runner)

    def _job_finished(self, result, error, done) -> bool:
        self._busy = max(0, self._busy - 1)
        if self._busy == 0:
            self.spinner.stop()
            self.busy_label.set_text("")
        if error is not None:
            self.set_message(str(error), "bad")
        if done is not None:
            try:
                done(result, error)
            except Exception as exc:  # never let a callback crash the app
                self.set_message(str(exc), "bad")
        return False

    # ---- clipboard / file operations ------------------------------------- #

    def _require_pane(self) -> FilePane | None:
        if self.active_pane is None:
            self.set_message(self.tr("No folder is active."), "warn")
        return self.active_pane

    def _require_selection(self) -> list[Path] | None:
        pane = self._require_pane()
        if pane is None:
            return None
        paths = pane.selected_paths()
        if not paths:
            self.set_message(self.tr("Select one or more items first."), "warn")
            return None
        return paths

    def action_open(self) -> None:
        pane = self._require_pane()
        if pane is None:
            return
        paths = pane.selected_paths()
        if paths:
            pane.activate_path(paths[0])

    def open_terminal(self) -> None:
        pane = self._require_pane()
        if pane is None:
            return
        if not open_terminal_at(pane.cwd):
            info_dialog(
                self.win, self.tr("No terminal found"),
                self.tr("Install one of zde-term, foot, gnome-terminal, "
                        "konsole or xfce4-terminal to open a terminal here."))

    def copy_selected(self) -> None:
        if text_widget_focused(self.win):
            return
        paths = self._require_selection()
        if paths:
            self.clipboard = ("copy", paths)
            self.set_message(self.tr("Copied {n} item(s).").format(n=len(paths)))

    def cut_selected(self) -> None:
        if text_widget_focused(self.win):
            return
        paths = self._require_selection()
        if paths:
            self.clipboard = ("cut", paths)
            self.set_message(self.tr("Cut {n} item(s); paste to move.").format(n=len(paths)))

    def paste(self) -> None:
        if text_widget_focused(self.win):
            return
        pane = self._require_pane()
        if pane is None or not self.clipboard:
            self.set_message(self.tr("The clipboard is empty."), "warn")
            return
        operation, sources = self.clipboard
        destination = pane.cwd
        self.run_job(
            self.tr("Pasting items..."),
            lambda: self._paste_worker(operation, sources, destination),
            lambda _r, _e: self._after_mutation(pane),
        )

    def _paste_worker(self, operation: str, sources: list[Path], destination: Path) -> None:
        for source in sources:
            if not source.exists():
                raise OSError(self.tr("Source no longer exists: {}").format(source.name))
            target = unique_destination(destination, source.name)
            if operation == "copy":
                if source.is_dir():
                    shutil.copytree(str(source), str(target))
                else:
                    shutil.copy2(str(source), str(target))
            else:
                shutil.move(str(source), str(target))

    def _after_mutation(self, pane: FilePane) -> None:
        if self.clipboard and self.clipboard[0] == "cut":
            self.clipboard = None
        self._rescan_all()
        if pane.alive:
            self.update_status(pane)

    def new_folder_dialog(self) -> None:
        pane = self._require_pane()
        if pane is None:
            return
        self.prompt_text(
            self.tr("New Folder"), self.tr("Folder name:"),
            self.tr("New Folder"),
            lambda name: self._create_named(pane, name, folder=True),
            validator=self._validate_entry_name,
        )

    def new_file_dialog(self) -> None:
        pane = self._require_pane()
        if pane is None:
            return
        self.prompt_text(
            self.tr("New Text File"), self.tr("File name:"),
            self.tr("New Document.txt"),
            lambda name: self._create_named(pane, name, folder=False),
            validator=self._validate_entry_name,
        )

    def _create_named(self, pane: FilePane, name: str, folder: bool) -> None:
        target = pane.cwd / name
        if target.exists():
            self.set_message(self.tr("An item with that name already exists."), "bad")
            return

        def work():
            if folder:
                target.mkdir(parents=False)
            else:
                target.touch(exist_ok=False)
            return target

        def done(result, error):
            if error is None and isinstance(result, Path):
                pane.scan()
                pane.select_path_after_refresh(result)
                self.set_message(self.tr("Created {}").format(result.name), "ok")

        self.run_job(self.tr("Creating..."), work, done)

    def rename_selected(self) -> None:
        if text_widget_focused(self.win):
            return
        paths = self._require_selection()
        if not paths:
            return
        if len(paths) > 1:
            self.set_message(self.tr("Rename works on one item at a time."), "warn")
            return
        source = paths[0]
        pane = self.active_pane
        self.prompt_text(
            self.tr("Rename"), self.tr("New name:"), source.name,
            lambda new_name: self._rename_worker(pane, source, new_name),
            validator=self._validate_entry_name,
        )

    def _rename_worker(self, pane: FilePane | None, source: Path, new_name: str) -> None:
        target = source.parent / new_name
        if target != source and target.exists():
            raise OSError(self.tr("An item with that name already exists."))
        os.rename(str(source), str(target))
        if pane is not None:
            GLib.idle_add(lambda: (pane.scan(), pane.select_path_after_refresh(target), False)[1])

    @staticmethod
    def _validate_entry_name(name: str) -> str | None:
        if not name or not name.strip():
            return get_i18n().tr("The name cannot be empty.")
        if "/" in name or "\0" in name:
            return get_i18n().tr("The name cannot contain '/' or null characters.")
        if name in (".", ".."):
            return get_i18n().tr("That name is reserved.")
        if len(name) > 255:
            return get_i18n().tr("The name is too long (maximum 255 characters).")
        return None

    def trash_selected(self) -> None:
        if text_widget_focused(self.win):
            return
        paths = self._require_selection()
        if not paths:
            return

        def do_trash():
            errors = []
            for path in paths:
                try:
                    Gio.File.new_for_path(str(path)).trash(None)
                except GLib.Error as exc:
                    errors.append(f"{path.name}: {exc.message}")
            if errors:
                raise OSError("; ".join(errors))

        if self.settings.get("confirm_delete", True):
            confirm_dialog(
                self.win,
                self.tr("Move {n} item(s) to Trash?").format(n=len(paths)),
                self.tr("You can restore these from the system Trash."),
                lambda: self.run_job(self.tr("Moving to Trash..."), do_trash,
                                     lambda _r, _e: self._after_delete()),
                yes_label=self.tr("Move to Trash"),
                destructive=False,
            )
        else:
            self.run_job(self.tr("Moving to Trash..."), do_trash,
                         lambda _r, _e: self._after_delete())

    def delete_permanently(self) -> None:
        if text_widget_focused(self.win):
            return
        paths = self._require_selection()
        if not paths:
            return

        def do_delete():
            errors = []
            for path in paths:
                try:
                    if path.is_dir() and not path.is_symlink():
                        shutil.rmtree(str(path))
                    else:
                        path.unlink()
                except OSError as exc:
                    errors.append(f"{path.name}: {exc}")
            if errors:
                raise OSError("; ".join(errors))

        confirm_dialog(
            self.win,
            self.tr("Delete {n} item(s) permanently?").format(n=len(paths)),
            self.tr("This cannot be undone. The selected items will be erased "
                    "from disk immediately."),
            lambda: self.run_job(self.tr("Deleting permanently..."), do_delete,
                                 lambda _r, _e: self._after_delete()),
            yes_label=self.tr("Delete Permanently"),
            destructive=True,
        )

    def _after_delete(self) -> None:
        self._rescan_all()
        if self.active_pane is not None:
            self.active_pane.sel_paths.clear()
            self.update_status(self.active_pane)

    # ---- archives --------------------------------------------------------- #

    @staticmethod
    def _is_archive(path: Path) -> bool:
        name = path.name.lower()
        if name.endswith((".zip", ".7z")):
            return True
        if name.endswith((".tar.gz", ".tar.xz", ".tar.bz2", ".tgz")):
            return True
        return path.suffix.lower() in ARCHIVE_TAR_EXTS

    def compress(self, kind: str) -> None:
        pane = self._require_pane()
        if pane is None:
            return
        paths = pane.selected_paths()
        if not paths:
            self.set_message(self.tr("Select files or folders to compress first."), "warn")
            return
        extensions = {"zip": ".zip", "tar.gz": ".tar.gz", "7z": ".7z"}
        ext = extensions.get(kind, ".zip")
        if len(paths) == 1:
            base = paths[0].name
            stem = Path(base).name
            # Strip an existing archive suffix for the suggested name.
            for old in (".tar.gz", ".tar.xz", ".tar.bz2", ".zip", ".7z"):
                if stem.lower().endswith(old):
                    stem = stem[: -len(old)]
                    break
            default_name = stem + ext
        else:
            default_name = self.tr("Archive") + ext
        self.prompt_text(
            self.tr("Create archive"), self.tr("Archive file name:"),
            default_name,
            lambda name: self._compress_start(pane, paths, name, kind, ext),
            validator=lambda n: self._validate_entry_name(n),
        )

    def _compress_start(self, pane: FilePane, paths: list[Path], name: str,
                        kind: str, ext: str) -> None:
        if not name.lower().endswith(ext):
            name += ext
        target = unique_destination(pane.cwd, name)
        self.run_job(
            self.tr("Compressing..."),
            lambda: self._compress_worker(kind, paths, target),
            lambda _r, error: self._compress_done(pane, target, error),
        )

    def _compress_worker(self, kind: str, paths: list[Path], target: Path) -> None:
        try:
            if kind == "zip":
                self._make_zip(paths, target)
            elif kind == "tar.gz":
                self._make_tar(paths, target)
            elif kind == "7z":
                self._make_7z(paths, target)
            else:
                raise OSError("Unknown archive format")
        except Exception:
            if target.exists():
                try:
                    target.unlink()
                except OSError:
                    pass
            raise

    @staticmethod
    def _make_zip(paths: list[Path], target: Path) -> None:
        with zipfile.ZipFile(str(target), "w", zipfile.ZIP_DEFLATED) as archive:
            for path in paths:
                if path.is_dir():
                    for child in sorted(path.rglob("*")):
                        if child.is_file():
                            arcname = Path(path.name) / child.relative_to(path)
                            archive.write(str(child), str(arcname))
                elif path.is_file():
                    archive.write(str(path), path.name)

    @staticmethod
    def _make_tar(paths: list[Path], target: Path) -> None:
        with tarfile.open(str(target), "w:gz") as archive:
            for path in paths:
                archive.add(str(path), arcname=path.name)

    @staticmethod
    def _make_7z(paths: list[Path], target: Path) -> None:
        exe = shutil.which("7z") or shutil.which("7za")
        if not exe:
            raise OSError("7z executable not found")
        proc = subprocess.run(
            [exe, "a", "-y", str(target), *[str(p) for p in paths]],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        if proc.returncode != 0:
            raise OSError(proc.stderr.strip() or proc.stdout.strip() or "7z failed")

    def _compress_done(self, pane: FilePane, target: Path, error) -> None:
        pane.scan()
        if error is None:
            pane.select_path_after_refresh(target)
            self.set_message(self.tr("Archive created: {}").format(target.name), "ok")

    def extract_selected(self) -> None:
        pane = self._require_pane()
        if pane is None:
            return
        paths = pane.selected_paths()
        archives = [p for p in paths if self._is_archive(p)]
        if not archives:
            self.set_message(self.tr("Select an archive (.zip, .tar.gz, .tar.xz, .7z)."),
                             "warn")
            return
        destination = pane.cwd

        def work():
            for archive in archives:
                self._extract_one(archive, destination)

        self.run_job(
            self.tr("Extracting..."), work,
            lambda _r, _e: (pane.scan(), self.set_message(
                self.tr("Extraction complete."), "ok")))

    def _extract_one(self, archive: Path, destination: Path) -> None:
        name = archive.name.lower()
        if name.endswith(".7z"):
            exe = shutil.which("7z") or shutil.which("7za")
            if not exe:
                raise OSError(self.tr("Install 7z to extract .7z archives."))
            proc = subprocess.run(
                [exe, "x", str(archive), f"-o{destination}", "-y"],
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            )
            if proc.returncode != 0:
                raise OSError(proc.stderr.strip() or "7z extraction failed")
            return
        if name.endswith(".zip"):
            self._safe_extract_zip(archive, destination)
            return
        if name.endswith(ARCHIVE_TAR_EXTS) or ".tar." in name:
            with tarfile.open(str(archive)) as tar:
                try:
                    tar.extractall(str(destination), filter="data")
                except TypeError:
                    # Older Python without the safe extraction filter.
                    tar.extractall(str(destination))
            return
        shutil.unpack_archive(str(archive), str(destination))

    @staticmethod
    def _safe_extract_zip(archive: Path, destination: Path) -> None:
        destination_resolved = destination.resolve()
        with zipfile.ZipFile(str(archive)) as zf:
            for info in zf.infolist():
                if info.flag_bits & 0x1:
                    raise OSError(get_i18n().tr("Encrypted ZIP archives are not supported."))
                target = (destination / info.filename).resolve()
                if destination_resolved not in target.parents and target != destination_resolved:
                    raise OSError(get_i18n().tr("Archive contains an unsafe path: {}")
                                  .format(info.filename))
            zf.extractall(str(destination))

    # ---- properties ------------------------------------------------------- #

    def show_properties(self, paths: list[Path] | None) -> None:
        if paths is None:
            paths = self._require_selection()
            if paths is None:
                return
        if len(paths) != 1:
            self.set_message(self.tr("Select exactly one item for properties."), "warn")
            return
        path = paths[0]
        tr = self.tr
        try:
            stat = path.stat()
        except OSError as exc:
            info_dialog(self.win, tr("Properties"), tr("Cannot read properties: {}").format(exc))
            return

        window = Gtk.Window()
        window.set_title(tr("Properties"))
        window.set_transient_for(self.win)
        window.set_modal(True)
        window.set_default_size(520, 580)
        window.add_css_class("zde-app")
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        box.set_margin_top(18)
        box.set_margin_bottom(18)
        box.set_margin_start(20)
        box.set_margin_end(20)
        window.set_child(box)

        heading = Gtk.Label(label=tr("Properties"), xalign=0)
        heading.add_css_class("h1")
        box.append(heading)

        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        card.add_css_class("card")
        box.append(card)

        grid = Gtk.Grid()
        grid.set_row_spacing(9)
        grid.set_column_spacing(16)
        card.append(grid)
        row_index = 0

        def add_row(key: str, value: str, selectable: bool = True) -> Gtk.Label:
            nonlocal row_index
            key_label = Gtk.Label(label=key, xalign=0)
            key_label.add_css_class("section-title")
            value_label = Gtk.Label(label=value, xalign=0, wrap=True)
            value_label.set_selectable(selectable)
            value_label.set_hexpand(True)
            grid.attach(key_label, 0, row_index, 1, 1)
            grid.attach(value_label, 1, row_index, 1, 1)
            row_index += 1
            return value_label

        add_row(tr("Name"), path.name)
        add_row(tr("Location"), str(path.parent))
        type_text = self._type_description_for(path)
        add_row(tr("Type"), type_text)
        size_value = add_row(tr("Size"),
                             fmt_size(stat.st_size) if path.is_file() else tr("Calculating..."))
        contains_value = add_row(
            tr("Contains"),
            tr("1 file") if path.is_file() else tr("Calculating..."))
        mode = stat.st_mode & 0o777
        add_row(tr("Permissions"), f"{mode:04o}")
        try:
            import pwd
            owner = f"{pwd.getpwuid(stat.st_uid).pw_name} ({stat.st_uid})"
        except (KeyError, ImportError):
            owner = str(stat.st_uid)
        add_row(tr("Owner"), owner)
        add_row(tr("Modified"), fmt_date(stat.st_mtime))
        add_row(tr("Accessed"), fmt_date(stat.st_atime))

        close_btn = Gtk.Button(label=tr("Close"))
        close_btn.add_css_class("primary")
        close_btn.set_halign(Gtk.Align.END)
        close_btn.connect("clicked", lambda _b: window.close())
        box.append(close_btn)

        window.present()

        if path.is_dir():
            def count_work():
                total_size = 0
                file_count = 0
                dir_count = 0
                for root, dirs, files in os.walk(str(path)):
                    dir_count += len(dirs)
                    for filename in files:
                        try:
                            total_size += (Path(root) / filename).stat().st_size
                            file_count += 1
                        except OSError:
                            continue
                return total_size, file_count, dir_count

            def count_done(result, error):
                if error is not None or result is None:
                    size_value.set_text(tr("Unavailable"))
                    contains_value.set_text("--")
                    return False
                total_size, file_count, dir_count = result
                size_value.set_text(fmt_size(total_size))
                contains_value.set_text(
                    tr("{files} files, {folders} folders").format(
                        files=file_count, folders=dir_count))
                return False

            # Perform the walk in a thread, then marshal the label update.
            def worker():
                try:
                    outcome = count_work()
                except OSError:
                    outcome = None
                GLib.idle_add(count_done, outcome, None)

            run_daemon_thread(worker)

    def _type_description_for(self, path: Path) -> str:
        if path.is_dir():
            return self.tr("Folder")
        try:
            content_type = Gio.content_type_guess(path.name, None)[0]
            description = Gio.content_type_get_description(content_type)
            if description:
                return f"{description} ({path.suffix.upper().lstrip('.') or content_type})"
        except GLib.Error:
            pass
        return path.suffix.upper().lstrip(".") or self.tr("File")

    # ---- prompt dialog ---------------------------------------------------- #

    def prompt_text(self, title: str, label_text: str, initial: str,
                    on_confirm, validator=None) -> None:
        dialog = Gtk.Window()
        dialog.set_title(title)
        dialog.set_transient_for(self.win)
        dialog.set_modal(True)
        dialog.set_default_size(440, 170)
        dialog.add_css_class("zde-app")
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        box.set_margin_top(18)
        box.set_margin_bottom(16)
        box.set_margin_start(20)
        box.set_margin_end(20)
        dialog.set_child(box)

        heading = Gtk.Label(label=title, xalign=0)
        heading.add_css_class("h1")
        box.append(heading)
        caption = Gtk.Label(label=label_text, xalign=0)
        box.append(caption)
        entry = Gtk.Entry()
        entry.set_text(initial)
        entry.set_hexpand(True)
        box.append(entry)
        error = Gtk.Label(xalign=0)
        error.add_css_class("bad")
        error.set_wrap(True)
        box.append(error)

        buttons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        buttons.set_halign(Gtk.Align.END)
        cancel = Gtk.Button(label=self.tr("Cancel"))
        ok = Gtk.Button(label=self.tr("OK"))
        ok.add_css_class("primary")
        buttons.append(cancel)
        buttons.append(ok)
        box.append(buttons)

        def confirm():
            value = entry.get_text()
            if validator is not None:
                problem = validator(value)
                if problem:
                    error.set_text(problem)
                    return
            dialog.close()
            on_confirm(value.strip() if value.strip() else value)

        ok.connect("clicked", lambda _b: confirm())
        cancel.connect("clicked", lambda _b: dialog.close())
        entry.connect("activate", lambda _e: confirm())
        bind_keys(dialog, [("Escape", dialog.close)])
        dialog.present()
        GLib.idle_add(lambda: (entry.grab_focus(), entry.select_region(0, -1), False)[2])

    # ---- preferences / help / keys --------------------------------------- #

    def open_preferences(self) -> None:
        content = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        content.set_margin_top(6)
        content.set_margin_bottom(6)
        content.set_margin_start(6)
        content.set_margin_end(6)

        # Default view
        view_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        view_title = Gtk.Label(label=self.tr("Default view"), xalign=0)
        view_title.add_css_class("row-title")
        view_title.set_hexpand(True)
        view_row.append(view_title)
        view_seg, set_view = segmented(
            [("list", self.tr("List")), ("grid", self.tr("Grid"))],
            self.settings.get("view", "list"),
            lambda mode: (self.settings.__setitem__("view", mode),
                          self._on_view_picked(mode), self.persist()),
            icons={"list": "view-list-symbolic", "grid": "view-grid-symbolic"},
        )
        view_row.append(view_seg)
        content.append(view_row)

        # Sort dropdown
        sort_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        sort_title = Gtk.Label(label=self.tr("Default sort"), xalign=0)
        sort_title.add_css_class("row-title")
        sort_title.set_hexpand(True)
        sort_row.append(sort_title)
        sort_names = [self.tr("Name"), self.tr("Size"), self.tr("Type"), self.tr("Modified")]
        sort_keys = ["name", "size", "type", "modified"]
        dropdown = Gtk.DropDown.new_from_strings(sort_names)
        dropdown.set_selected(sort_keys.index(self.settings.get("sort", "name"))
                              if self.settings.get("sort", "name") in sort_keys else 0)

        def on_sort_changed(_dd, _pspec):
            self.settings["sort"] = sort_keys[dropdown.get_selected()]
            self.sort_label.set_text(self._sort_display_name())
            self.persist()
            self._refilter_all()

        dropdown.connect("notify::selected", on_sort_changed)
        sort_row.append(dropdown)
        content.append(sort_row)

        # Icon size scale
        icon_row = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        icon_head = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        icon_title = Gtk.Label(label=self.tr("Grid icon size"), xalign=0)
        icon_title.add_css_class("row-title")
        icon_title.set_hexpand(True)
        icon_head.append(icon_title)
        icon_value = Gtk.Label(label=f"{int(self.settings.get('icon_size', 32))} px")
        icon_value.add_css_class("count-badge")
        icon_head.append(icon_value)
        icon_row.append(icon_head)
        scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 24, 64, 2)
        scale.set_value(int(self.settings.get("icon_size", 32)))
        scale.set_draw_value(False)
        for mark in (24, 32, 48, 64):
            scale.add_mark(mark, Gtk.PositionType.BOTTOM, str(mark))
        scale.connect("value-changed", lambda s: icon_value.set_text(f"{int(s.get_value())} px"))

        def on_icon_size(s):
            self.settings["icon_size"] = int(s.get_value())
            self.persist()
            if self._icon_debounce:
                GLib.source_remove(self._icon_debounce)
            self._icon_debounce = GLib.timeout_add(220, self._apply_icon_size)

        scale.connect("value-changed", on_icon_size)
        icon_row.append(scale)
        content.append(icon_row)

        switches = [
            ("hidden", self.tr("Show hidden files"),
             self.tr("Display names starting with a dot."), self.toggle_hidden),
            ("confirm_delete", self.tr("Confirm before deleting"),
             self.tr("Ask before moving items to the Trash."), None),
            ("sidebar", self.tr("Show places sidebar"),
             self.tr("Toggle the left locations panel."), self.toggle_sidebar),
            ("double_click", self.tr("Double-click to open"),
             self.tr("When off, a single click opens items."), None),
            ("remember_location", self.tr("Remember last location"),
             self.tr("Reopen the folder used in the previous session."), None),
        ]
        for key, label, hint, extra in switches:
            row, switch = switch_row(
                label, bool(self.settings.get(key, True)),
                lambda active, k=key, cb=extra: self._pref_switch(k, active, cb),
                hint,
            )
            content.append(row)

        reset_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        reset_btn = text_icon_button(
            self.tr("Reset to defaults"), "view-refresh-symbolic",
            self.tr("Restore all file manager preferences"), "ghost")
        reset_btn.connect("clicked", lambda _b: self._reset_preferences())
        reset_row.append(reset_btn)
        content.append(reset_row)

        window = make_preferences_window(
            self.win, self.tr("Files Preferences"), content, 540, 640)
        self.prefs_window = window
        window.present()

    def _pref_switch(self, key: str, active: bool, extra) -> None:
        self.settings[key] = active
        self.persist()
        if key == "double_click":
            self._apply_click_mode()
        if extra is not None:
            extra()

    def _apply_click_mode(self) -> None:
        double = bool(self.settings.get("double_click", True))
        single_click = not double
        for tab in self.tabs:
            for pane in tab.panes:
                pane.listbox.set_activate_on_single_click(single_click)
                pane.flowbox.set_activate_on_single_click(single_click)

    def _apply_icon_size(self) -> bool:
        self._icon_debounce = 0
        self._refilter_all()
        return False

    def _reset_preferences(self) -> None:
        self.settings = dict(FILE_DEFAULTS)
        self.persist()
        self.apply_sidebar_visibility()
        self.update_toggle_buttons()
        self._apply_click_mode()
        self._refilter_all()
        if getattr(self, "prefs_window", None) is not None:
            self.prefs_window.close()
        self.open_preferences()

    def show_help(self) -> None:
        tr = self.tr
        groups = [
            (tr("Tabs and panes"), [
                ("Ctrl+T", tr("New tab")),
                ("Ctrl+W", tr("Close tab (last tab opens a fresh Home tab)")),
                ("F3", tr("Toggle split pane in the current tab")),
                ("F9", tr("Toggle places sidebar")),
                ("Ctrl+L", tr("Edit location path")),
                ("Alt+Left / Alt+Right", tr("Back / Forward in history")),
                ("Alt+Up", tr("Go to parent folder")),
            ]),
            (tr("Browsing"), [
                ("Enter / Double-click", tr("Open folder or file")),
                ("Ctrl+F", tr("Focus search")),
                ("Escape", tr("Cancel path editing or clear search")),
                ("Ctrl+H", tr("Show or hide hidden files")),
                ("F5", tr("Refresh folder")),
                ("F2", tr("Rename selected item")),
            ]),
            (tr("File operations"), [
                ("Ctrl+Shift+N", tr("New folder")),
                ("Ctrl+C / Ctrl+X / Ctrl+V", tr("Copy / Cut / Paste")),
                ("Delete", tr("Move to Trash")),
                ("Shift+Delete", tr("Delete permanently")),
                ("Right-click", tr("Context menu with archives and Properties")),
            ]),
            (tr("Application"), [
                ("Ctrl+,", tr("Preferences")),
                ("F1 / Ctrl+?", tr("Show this help")),
            ]),
        ]
        shortcuts_window(self.win, tr("Files Keyboard Shortcuts"), groups)

    def _bind_keys(self) -> None:
        tr = self.tr
        bindings = [
            ("<Ctrl>t", lambda: self.add_tab()),
            ("<Ctrl>w", self.close_tab),
            ("F3", self.toggle_split),
            ("F9", self.toggle_sidebar),
            ("F5", lambda: self.active_pane and self.active_pane.scan()),
            ("<Ctrl>h", self.toggle_hidden),
            ("<Ctrl>f", self.focus_search),
            ("<Ctrl>l", lambda: self.active_pane and self.active_pane.begin_edit_path()),
            ("<Ctrl><Shift>n", self.new_folder_dialog),
            ("F2", self.rename_selected),
            ("Delete", self.trash_selected),
            ("<Shift>Delete", self.delete_permanently),
            ("<Ctrl>c", self.copy_selected),
            ("<Ctrl>x", self.cut_selected),
            ("<Ctrl>v", self.paste),
            ("<Ctrl>comma", self.open_preferences),
            ("F1", self.show_help),
            ("<Ctrl><Shift>question", self.show_help),
            ("<Ctrl>question", self.show_help),
            ("Escape", self.on_escape),
            ("<Alt>Left", lambda: self.active_pane and self.active_pane.go_back()),
            ("<Alt>Right", lambda: self.active_pane and self.active_pane.go_forward()),
            ("<Alt>Up", lambda: self.active_pane and self.active_pane.go_up()),
        ]
        bind_keys(self.win, bindings)

    def on_escape(self) -> None:
        pane = self.active_pane
        if pane is not None and pane.path_editing:
            pane.cancel_edit_path(focus_view=True)
            return
        if self.search.get_text():
            self.search.set_text("")

    def _on_close(self, _win) -> bool:
        if self._message_id:
            GLib.source_remove(self._message_id)
        if self._icon_debounce:
            GLib.source_remove(self._icon_debounce)
        return False


def build_files(win: Gtk.ApplicationWindow, _app) -> None:
    _ = get_i18n().tr
    win.set_default_size(1040, 660)
    FilesApp(win, _)


# =========================================================================== #
# APP 2 — IMAGE VIEWER
# =========================================================================== #

def _gps_to_decimal(coords, hemisphere: str) -> float | None:
    try:
        degrees = float(coords[0]) + float(coords[1]) / 60.0 + float(coords[2]) / 3600.0
        if hemisphere and hemisphere.upper() in ("S", "W"):
            degrees = -degrees
        return degrees
    except (TypeError, ValueError, IndexError, ZeroDivisionError):
        return None


def extract_image_metadata(path: Path, pixbuf: GdkPixbuf.Pixbuf | None,
                           tr) -> tuple[list[tuple[str, str]], list[tuple[str, str]]]:
    """Return (file/image rows, EXIF rows); never raises for corrupt EXIF."""
    general: list[tuple[str, str]] = []
    exif_rows: list[tuple[str, str]] = []
    try:
        stat = path.stat()
        general.append((tr("File name"), path.name))
        general.append((tr("Folder"), str(path.parent)))
        general.append((tr("Size on disk"), fmt_size(stat.st_size)))
        general.append((tr("Modified"), fmt_date(stat.st_mtime)))
    except OSError:
        pass

    width = height = 0
    if pixbuf is not None:
        width = pixbuf.get_width()
        height = pixbuf.get_height()
        general.append((tr("Dimensions"), f"{width} x {height}"))
        if width and height:
            import math
            divisor = math.gcd(width, height) or 1
            general.append((tr("Aspect ratio"),
                            f"{width // divisor}:{height // divisor}"))
            megapixels = (width * height) / 1_000_000.0
            general.append((tr("Megapixels"), f"{megapixels:.2f} MP"))
        general.append((tr("Alpha channel"),
                        tr("Yes") if pixbuf.get_has_alpha() else tr("No")))
        general.append((tr("Color depth"),
                        f"{pixbuf.get_bits_per_sample()} bit"))

    pil_format = pil_mode = None
    try:
        from PIL import Image, ExifTags

        with Image.open(str(path)) as image:
            pil_format = image.format
            pil_mode = image.mode
            exif = None
            try:
                exif = image.getexif()
            except Exception:
                try:
                    exif = image._getexif()  # type: ignore[attr-defined]
                except Exception:
                    exif = None
            if exif:
                wanted = {
                    "Make": tr("Camera make"),
                    "Model": tr("Camera model"),
                    "LensModel": tr("Lens"),
                    "DateTimeOriginal": tr("Date taken"),
                    "DateTime": tr("Date"),
                    "ExposureTime": tr("Exposure"),
                    "FNumber": tr("Aperture"),
                    "ISOSpeedRatings": tr("ISO"),
                    "PhotographicSensitivity": tr("ISO"),
                    "FocalLength": tr("Focal length"),
                    "Orientation": tr("Orientation"),
                    "Flash": tr("Flash"),
                    "WhiteBalance": tr("White balance"),
                }
                for tag_id, value in exif.items():
                    tag_name = ExifTags.TAGS.get(tag_id, str(tag_id))
                    if tag_name not in wanted or value in (None, ""):
                        continue
                    display = str(value)
                    if tag_name == "ExposureTime":
                        try:
                            exposure = float(value)
                            if 0 < exposure < 0.5:
                                display = f"1/{round(1.0 / exposure)} s"
                            else:
                                display = f"{exposure:g} s"
                        except (TypeError, ValueError, ZeroDivisionError):
                            pass
                    elif tag_name == "FNumber":
                        try:
                            display = f"f/{float(value):g}"
                        except (TypeError, ValueError):
                            pass
                    elif tag_name == "FocalLength":
                        try:
                            display = f"{float(value):g} mm"
                        except (TypeError, ValueError):
                            pass
                    elif tag_name == "ISOSpeedRatings" or tag_name == "PhotographicSensitivity":
                        display = f"ISO {value}"
                    exif_rows.append((wanted[tag_name], display))

                # GPS block, when present.
                gps_info = None
                try:
                    gps_info = exif.get_ifd(ExifTags.IFD.GPSInfo)
                except Exception:
                    gps_info = exif.get(34853)
                if isinstance(gps_info, dict) and gps_info:
                    gps_tags = getattr(ExifTags, "GPSTAGS", {})
                    decoded = {}
                    for key, val in gps_info.items():
                        name = gps_tags.get(key, key) if isinstance(key, int) else key
                        decoded[name] = val
                    lat = _gps_to_decimal(
                        decoded.get("GPSLatitude"), decoded.get("GPSLatitudeRef", "N"))
                    lon = _gps_to_decimal(
                        decoded.get("GPSLongitude"), decoded.get("GPSLongitudeRef", "E"))
                    if lat is not None and lon is not None:
                        exif_rows.append((tr("GPS coordinates"),
                                          f"{lat:.6f}, {lon:.6f}"))
    except Exception:
        # PIL cannot open every GdkPixbuf-supported format; basic rows suffice.
        pass

    format_text = pil_format or path.suffix.lstrip(".").upper() or tr("Unknown")
    general.insert(2, (tr("Image format"), format_text))
    if pil_mode:
        general.insert(3, (tr("Color mode"), pil_mode))
    return general, exif_rows


class ImageViewerApp:
    """Feature-rich image viewer with crop, resize, EXIF and slideshow."""

    ZOOM_MIN = 0.1
    ZOOM_MAX = 8.0
    FILM_W = 110
    FILM_H = 82

    def __init__(self, win: Gtk.ApplicationWindow, tr):
        self.win = win
        self.tr = tr
        self.images: list[Path] = []
        self.index = 0
        self.folder: Path | None = None
        self.current_path: Path | None = None
        self.pix: GdkPixbuf.Pixbuf | None = None
        self.zoom = 1.0
        self.fit_mode = True
        self.modified = False
        self.crop_mode = False
        self.crop_rect: tuple[float, float, float, float] | None = None
        self.crop_aspect = 0.0
        self.slide_id = 0
        self.slide_playing = False
        self.thumb_gen = 0
        self.thumb_buttons: dict[str, Gtk.Button] = {}
        self.info_revealer: Gtk.Revealer | None = None

        self._build_ui()
        self._update_fit_button()
        self.film_btn.add_css_class("active")
        self._bind_keys()
        self._initial_folder()
        win.connect("close-request", self._on_close)

    # ---- UI construction -------------------------------------------------- #

    def _build_ui(self) -> None:
        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=7)
        root.set_margin_top(10)
        root.set_margin_bottom(8)
        root.set_margin_start(10)
        root.set_margin_end(10)
        self.win.set_child(root)

        root.append(self._build_toolbar())

        self.stack = Gtk.Stack()
        self.stack.set_hexpand(True)
        self.stack.set_vexpand(True)
        self.stack.add_named(self._build_empty_page(), "empty")
        self.stack.add_named(self._build_error_page(), "error")
        self.stack.add_named(self._build_view_page(), "view")
        root.append(self.stack)

        self.film_revealer = Gtk.Revealer()
        self.film_revealer.set_reveal_child(True)
        self.film_revealer.set_transition_type(Gtk.RevealerTransitionType.SLIDE_UP)
        film_frame = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        film_frame.add_css_class("filmstrip")
        self.film_scroll = Gtk.ScrolledWindow()
        self.film_scroll.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.NEVER)
        self.film_scroll.set_size_request(-1, 118)
        self.film_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.film_box.set_margin_top(5)
        self.film_box.set_margin_bottom(5)
        self.film_box.set_margin_start(6)
        self.film_box.set_margin_end(6)
        self.film_scroll.set_child(self.film_box)
        film_frame.append(self.film_scroll)
        self.film_revealer.set_child(film_frame)
        root.append(self.film_revealer)

        status = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        self.status_name = Gtk.Label(xalign=0)
        self.status_name.add_css_class("row-title")
        self.status_name.set_ellipsize(3)
        self.status_name.set_hexpand(True)
        status.append(self.status_name)
        self.modified_chip = Gtk.Label(label=self.tr("Modified"))
        self.modified_chip.add_css_class("chip")
        self.modified_chip.set_visible(False)
        status.append(self.modified_chip)
        self.status_meta = Gtk.Label(xalign=1)
        self.status_meta.add_css_class("dim-label")
        status.append(self.status_meta)
        root.append(status)

        self.stack.set_visible_child_name("empty")

    def _tb(self, icon: str, tooltip: str, callback, style: str = "ghost") -> Gtk.Button:
        button = icon_button(icon, tooltip, style)
        button.add_css_class("toolbar-btn")
        button.connect("clicked", lambda _b: callback())
        return button

    def _build_toolbar(self) -> Gtk.Box:
        bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=3)

        open_btn = text_icon_button(
            self.tr("Open"), "document-open-symbolic",
            self.tr("Open an image (Ctrl+O)"), "primary")
        open_btn.connect("clicked", lambda _b: self.open_dialog())
        bar.append(open_btn)
        bar.append(self._sep())

        self.prev_btn = self._tb("go-previous-symbolic",
                                 self.tr("Previous image (Left)"), self.prev_image)
        self.next_btn = self._tb("go-next-symbolic",
                                 self.tr("Next image (Right)"), self.next_image)
        bar.append(self.prev_btn)
        bar.append(self.next_btn)
        bar.append(self._sep())

        bar.append(self._tb("zoom-out-symbolic", self.tr("Zoom out (-)"),
                            lambda: self.zoom_by(1 / 1.2)))
        self.zoom_button = Gtk.Button(label="100%")
        self.zoom_button.add_css_class("ghost")
        self.zoom_button.set_tooltip_text(self.tr("Actual size (Ctrl+0)"))
        self.zoom_button.connect("clicked", lambda _b: self.actual_size())
        bar.append(self.zoom_button)
        bar.append(self._tb("zoom-in-symbolic", self.tr("Zoom in (+)"),
                            lambda: self.zoom_by(1.2)))
        self.fit_btn = self._tb("zoom-fit-best-symbolic",
                                self.tr("Fit image to window (F)"), self.toggle_fit)
        bar.append(self.fit_btn)
        bar.append(self._sep())

        bar.append(self._tb("object-rotate-left-symbolic",
                            self.tr("Rotate counter-clockwise (Ctrl+R)"),
                            lambda: self.rotate(False)))
        bar.append(self._tb("object-rotate-right-symbolic",
                            self.tr("Rotate clockwise (R)"),
                            lambda: self.rotate(True)))
        bar.append(self._tb("object-flip-horizontal-symbolic",
                            self.tr("Flip horizontal (H)"),
                            lambda: self.flip(True)))
        bar.append(self._tb("object-flip-vertical-symbolic",
                            self.tr("Flip vertical"),
                            lambda: self.flip(False)))
        bar.append(self._sep())

        self.crop_btn = text_icon_button(
            self.tr("Crop"), "edit-cut-symbolic",
            self.tr("Crop a region of the image"), "ghost")
        self.crop_btn.connect("clicked", lambda _b: self.toggle_crop())
        bar.append(self.crop_btn)

        resize_icon = resolve_icon(
            ["image-resize-symbolic", "view-fullscreen-symbolic",
             "zoom-fit-best-symbolic"], "zoom-fit-best-symbolic")
        bar.append(self._tb(resize_icon, self.tr("Resize image"), self.open_resize))

        self.info_btn = self._tb("dialog-information-symbolic",
                                 self.tr("Image information (I)"), self.toggle_info)
        bar.append(self.info_btn)

        self.wall_btn = self._tb("emblem-photos-symbolic",
                                 self.tr("Set as wallpaper"), self.set_wallpaper)
        bar.append(self.wall_btn)

        self.slide_btn = Gtk.Button()
        self.slide_icon = Gtk.Image.new_from_icon_name("media-playback-start-symbolic")
        self.slide_icon.set_pixel_size(17)
        self.slide_btn.set_child(self.slide_icon)
        self.slide_btn.add_css_class("ghost")
        self.slide_btn.add_css_class("toolbar-btn")
        self.slide_btn.set_tooltip_text(self.tr("Start slideshow (3 seconds)"))
        self.slide_btn.connect("clicked", lambda _b: self.toggle_slideshow())
        bar.append(self.slide_btn)

        self.film_btn = self._tb("video-x-generic-symbolic",
                                 self.tr("Toggle filmstrip"), self.toggle_filmstrip)
        self.film_btn.get_child().set_from_icon_name("emblem-photos-symbolic")
        bar.append(self.film_btn)

        bar.append(self._tb("edit-delete-symbolic",
                            self.tr("Move to Trash (Delete)"), self.delete_current))
        bar.append(self._tb("help-browser-symbolic",
                            self.tr("Keyboard shortcuts"), self.show_help))
        return bar

    @staticmethod
    def _sep() -> Gtk.Separator:
        sep = Gtk.Separator(orientation=Gtk.Orientation.VERTICAL)
        sep.set_margin_start(4)
        sep.set_margin_end(4)
        return sep

    def _build_empty_page(self) -> Gtk.Widget:
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
        card.add_css_class("card")
        card.set_valign(Gtk.Align.CENTER)
        card.set_halign(Gtk.Align.CENTER)
        card.set_size_request(420, 280)
        icon = Gtk.Image.new_from_icon_name("emblem-photos-symbolic")
        icon.set_pixel_size(72)
        card.append(icon)
        title = Gtk.Label(label=self.tr("No images to display"))
        title.add_css_class("h1")
        card.append(title)
        body = Gtk.Label(label=self.tr(
            "Open an image and the whole folder will become browsable, "
            "or save screenshots into ~/Pictures/Screenshots."))
        body.add_css_class("muted")
        body.set_wrap(True)
        body.set_max_width_chars(48)
        card.append(body)
        open_btn = text_icon_button(self.tr("Open Image"), "document-open-symbolic",
                                    "", "primary")
        open_btn.connect("clicked", lambda _b: self.open_dialog())
        card.append(open_btn)
        return card

    def _build_error_page(self) -> Gtk.Widget:
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        card.add_css_class("card")
        card.set_valign(Gtk.Align.CENTER)
        card.set_halign(Gtk.Align.CENTER)
        card.set_size_request(440, 260)
        icon = Gtk.Image.new_from_icon_name("dialog-warning-symbolic")
        icon.set_pixel_size(60)
        card.append(icon)
        self.error_title = Gtk.Label(label=self.tr("Could not load image"))
        self.error_title.add_css_class("h1")
        card.append(self.error_title)
        self.error_body = Gtk.Label(xalign=0)
        self.error_body.add_css_class("muted")
        self.error_body.set_wrap(True)
        self.error_body.set_max_width_chars(52)
        card.append(self.error_body)
        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        row.set_halign(Gtk.Align.CENTER)
        open_btn = text_icon_button(self.tr("Open Another"), "document-open-symbolic",
                                     "", "primary")
        open_btn.connect("clicked", lambda _b: self.open_dialog())
        row.append(open_btn)
        self.error_next = text_icon_button(self.tr("Next Image"), "go-next-symbolic",
                                           "", "ghost")
        self.error_next.connect("clicked", lambda _b: self.next_image())
        row.append(self.error_next)
        card.append(row)
        return card

    def _build_view_page(self) -> Gtk.Widget:
        outer = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)

        self.image_overlay_main = Gtk.Overlay()
        self.image_overlay_main.set_hexpand(True)
        self.image_overlay_main.set_vexpand(True)

        frame = Gtk.Frame()
        frame.add_css_class("view")
        self.scroll = Gtk.ScrolledWindow()
        self.scroll.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.AUTOMATIC)
        self.image_overlay = Gtk.Overlay()
        self.picture = Gtk.Picture()
        self.picture.set_can_shrink(False)
        self.picture.set_halign(Gtk.Align.START)
        self.picture.set_valign(Gtk.Align.START)
        self.image_overlay.set_child(self.picture)

        self.crop_area = Gtk.DrawingArea()
        self.crop_area.set_visible(False)
        self.crop_area.set_halign(Gtk.Align.START)
        self.crop_area.set_valign(Gtk.Align.START)
        self.crop_area.set_draw_func(self._draw_crop)
        self._attach_crop_gestures()
        self.image_overlay.add_overlay(self.crop_area)

        self.scroll.set_child(self.image_overlay)
        frame.set_child(self.scroll)
        self.image_overlay_main.set_child(frame)

        # Floating crop action bar.
        self.crop_bar = Gtk.Revealer()
        crop_card = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        crop_card.add_css_class("card")
        crop_card.set_margin_top(8)
        aspect_btn = Gtk.MenuButton()
        aspect_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=5)
        aspect_box.append(Gtk.Label(label=self.tr("Aspect")))
        arrow = Gtk.Image.new_from_icon_name("pan-down-symbolic")
        arrow.set_pixel_size(12)
        aspect_box.append(arrow)
        aspect_btn.set_child(aspect_box)
        aspect_btn.set_popover(self._build_aspect_popover())
        crop_card.append(aspect_btn)
        self.crop_dims = Gtk.Label(label="")
        self.crop_dims.add_css_class("count-badge")
        crop_card.append(self.crop_dims)
        apply_btn = text_icon_button(self.tr("Apply crop"), "object-crop-symbolic",
                                     "", "primary")
        apply_btn.connect("clicked", lambda _b: self.apply_crop())
        crop_card.append(apply_btn)
        cancel_btn = text_icon_button(self.tr("Cancel"), "window-close-symbolic",
                                      "", "ghost")
        cancel_btn.connect("clicked", lambda _b: self.toggle_crop(force_off=True))
        crop_card.append(cancel_btn)
        self.crop_bar.set_child(crop_card)
        self.crop_bar.set_halign(Gtk.Align.CENTER)
        self.crop_bar.set_valign(Gtk.Align.START)
        self.image_overlay_main.add_overlay(self.crop_bar)

        outer.append(self.image_overlay_main)

        # Info sidebar.
        self.info_revealer = Gtk.Revealer()
        self.info_revealer.set_transition_type(Gtk.RevealerTransitionType.SLIDE_LEFT)
        info_scroll = Gtk.ScrolledWindow()
        info_scroll.set_size_request(286, -1)
        self.info_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        self.info_box.set_margin_top(4)
        self.info_box.set_margin_bottom(4)
        self.info_box.set_margin_start(4)
        self.info_box.set_margin_end(8)
        info_scroll.set_child(self.info_box)
        self.info_revealer.set_child(info_scroll)
        outer.append(self.info_revealer)
        return outer

    def _build_aspect_popover(self) -> Gtk.Popover:
        popover = Gtk.Popover()
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        box.add_css_class("popover-list")
        for value, label in (
            (0.0, self.tr("Free")),
            (1.0, "1:1"),
            (4.0 / 3.0, "4:3"),
            (16.0 / 9.0, "16:9"),
            (3.0 / 2.0, "3:2"),
        ):
            box.append(menu_row("", label, lambda v=value: self.set_crop_aspect(v)))
        popover.set_child(box)
        return popover

    # ---- keyboard --------------------------------------------------------- #

    def _bind_keys(self) -> None:
        bindings = [
            ("Left", self.prev_image),
            ("Right", self.next_image),
            ("<Ctrl>o", self.open_dialog),
            ("plus", self.zoom_in),
            ("equal", self.zoom_in),
            ("<Ctrl>plus", self.zoom_in),
            ("<Ctrl>equal", self.zoom_in),
            ("minus", self.zoom_out),
            ("<Ctrl>minus", self.zoom_out),
            ("0", self.actual_size),
            ("<Ctrl>0", self.actual_size),
            ("f", self.toggle_fit),
            ("r", lambda: self.rotate(True)),
            ("<Ctrl>r", lambda: self.rotate(False)),
            ("h", lambda: self.flip(True)),
            ("i", self.toggle_info),
            ("Delete", self.delete_current),
            ("F1", self.show_help),
            ("<Ctrl><Shift>question", self.show_help),
            ("Escape", self.on_escape),
        ]
        bind_keys(self.win, bindings)

    def on_escape(self) -> None:
        if self.crop_mode:
            self.toggle_crop(force_off=True)

    # ---- initial folder / opening ---------------------------------------- #

    def _initial_folder(self) -> None:
        candidates = [PICTURES, Path.home() / "Pictures", Path.home()]
        for folder in candidates:
            try:
                if folder.is_dir() and any(
                        p.suffix.lower() in IMAGE_EXTS for p in folder.iterdir()):
                    self.load_folder(folder)
                    return
            except OSError:
                continue
        self.stack.set_visible_child_name("empty")

    def open_dialog(self) -> None:
        dialog = Gtk.FileDialog()
        dialog.set_title(self.tr("Open an image"))
        image_filter = Gtk.FileFilter()
        image_filter.set_name(self.tr("Images"))
        for ext in sorted(IMAGE_EXTS):
            image_filter.add_pattern(f"*{ext}")
        image_filter.add_mime_type("image/*")
        dialog.set_default_filter(image_filter)
        if self.folder is not None:
            dialog.set_initial_folder(Gio.File.new_for_path(str(self.folder)))

        def on_finish(dlg, result):
            try:
                gio_file = dlg.open_finish(result)
            except GLib.Error:
                return
            if gio_file is not None and gio_file.get_path():
                path = Path(gio_file.get_path())
                self.load_folder(path.parent, select=path)

        dialog.open(self.win, None, on_finish)

    def load_folder(self, folder: Path, select: Path | None = None) -> None:
        try:
            images = sorted(
                (p for p in folder.iterdir()
                 if p.is_file() and p.suffix.lower() in IMAGE_EXTS),
                key=lambda p: p.name.casefold(),
            )
        except OSError as exc:
            self.show_error(self.tr("Cannot read folder"), str(exc))
            return
        self.folder = folder
        self.images = images
        if select is not None and select in images:
            self.index = images.index(select)
        else:
            self.index = 0
        self.rebuild_filmstrip()
        self.load_current()

    # ---- filmstrip -------------------------------------------------------- #

    def rebuild_filmstrip(self) -> None:
        self.thumb_gen += 1
        generation = self.thumb_gen
        self.thumb_buttons.clear()
        while self.film_box.get_first_child() is not None:
            self.film_box.remove(self.film_box.get_first_child())
        targets = self.images[:FILMSTRIP_LIMIT]
        chunk = 4
        pos = 0

        def add_chunk() -> bool:
            nonlocal pos
            if generation != self.thumb_gen:
                return False
            end = min(pos + chunk, len(targets))
            for path in targets[pos:end]:
                button = self._build_thumb_button(path)
                self.thumb_buttons[str(path)] = button
                self.film_box.append(button)
            pos = end
            if pos < len(targets):
                GLib.idle_add(add_chunk)
            else:
                self.update_filmstrip_active()
            return False

        GLib.idle_add(add_chunk)

    def _build_thumb_button(self, path: Path) -> Gtk.Button:
        button = Gtk.Button()
        button.add_css_class("film-thumb")
        button.set_tooltip_text(path.name)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        image = Gtk.Image()
        image.set_size_request(self.FILM_W, self.FILM_H)
        thumb = self._make_thumbnail(path)
        if thumb is not None:
            image.set_from_pixbuf(thumb)
        else:
            image.set_from_icon_name("image-x-generic-symbolic")
            image.set_pixel_size(36)
        box.append(image)
        label = Gtk.Label(label=path.name)
        label.set_ellipsize(3)
        label.set_max_width_chars(15)
        label.set_width_chars(15)
        label.add_css_class("dim-label")
        box.append(label)
        button.set_child(box)
        button.connect("clicked", lambda _b, p=path: self.jump_to(p))
        return button

    def _make_thumbnail(self, path: Path) -> GdkPixbuf.Pixbuf | None:
        try:
            info = GdkPixbuf.Pixbuf.get_file_info(str(path))
            if info is None or info[0] is None:
                return GdkPixbuf.Pixbuf.new_from_file_at_scale(
                    str(path), self.FILM_W, self.FILM_H, True)
            _format, width, height = info
            if width <= 0 or height <= 0:
                return None
            scale = max(self.FILM_W / width, self.FILM_H / height)
            scaled_w = max(self.FILM_W, int(width * scale))
            scaled_h = max(self.FILM_H, int(height * scale))
            scaled = GdkPixbuf.Pixbuf.new_from_file_at_scale(
                str(path), scaled_w, scaled_h, False)
            x = max(0, (scaled.get_width() - self.FILM_W) // 2)
            y = max(0, (scaled.get_height() - self.FILM_H) // 2)
            sub = scaled.new_subpixbuf(x, y, self.FILM_W, self.FILM_H)
            return sub.copy() if sub is not None else None
        except (GLib.Error, OSError):
            return None

    def update_filmstrip_active(self) -> None:
        current = str(self.images[self.index]) if 0 <= self.index < len(self.images) else ""
        for path_text, button in self.thumb_buttons.items():
            if path_text == current:
                button.add_css_class("active")
            else:
                button.remove_css_class("active")

    def jump_to(self, path: Path) -> None:
        self.stop_slideshow()
        if path in self.images:
            self.index = self.images.index(path)
            self.load_current()

    def toggle_filmstrip(self) -> None:
        reveal = not self.film_revealer.get_reveal_child()
        self.film_revealer.set_reveal_child(reveal)
        if reveal:
            self.film_btn.add_css_class("active")
        else:
            self.film_btn.remove_css_class("active")

    # ---- loading / rendering --------------------------------------------- #

    def show_error(self, title: str, body: str) -> None:
        self.error_title.set_text(title)
        self.error_body.set_text(body)
        self.error_next.set_visible(bool(self.images))
        self.stack.set_visible_child_name("error")

    def load_current(self) -> None:
        if not self.images:
            self.pix = None
            self.stack.set_visible_child_name("empty")
            self._update_status()
            return
        path = self.images[self.index]
        self.current_path = path
        try:
            pixbuf = GdkPixbuf.Pixbuf.new_from_file(str(path))
            oriented = pixbuf.apply_embedded_orientation()
            if oriented is not None:
                pixbuf = oriented
        except GLib.Error as exc:
            self.pix = None
            self.show_error(self.tr("Could not load image"),
                            f"{path.name}\n{exc.message}")
            self._update_status()
            return
        self.pix = pixbuf
        self.modified = False
        self.zoom = 1.0
        self.exit_crop()
        self.stack.set_visible_child_name("view")
        self._update_status()
        self.populate_info()
        self.update_filmstrip_active()
        if self.fit_mode:
            GLib.idle_add(self.fit_to_window)
        else:
            self.apply_zoom()

    def _update_status(self) -> None:
        if self.current_path is not None:
            self.status_name.set_text(self.current_path.name)
        else:
            self.status_name.set_text("")
        if self.pix is not None:
            self.status_meta.set_text(
                f"{self.pix.get_width()} x {self.pix.get_height()}")
        else:
            self.status_meta.set_text("")
        self.modified_chip.set_visible(self.modified)
        self.update_title()

    def update_title(self) -> None:
        if self.current_path is None:
            self.win.set_title(self.tr("Image Viewer"))
        else:
            dot = "*" if self.modified else ""
            self.win.set_title(f"{dot}{self.current_path.name} - {self.tr('Image Viewer')}")

    def apply_zoom(self) -> None:
        if self.pix is None:
            return
        width = self.pix.get_width()
        height = self.pix.get_height()
        self.zoom = min(self.ZOOM_MAX, max(self.ZOOM_MIN, self.zoom))
        display_w = max(1, int(width * self.zoom))
        display_h = max(1, int(height * self.zoom))
        try:
            scaled = self.pix.scale_simple(
                display_w, display_h, GdkPixbuf.InterpType.BILINEAR)
            texture = Gdk.Texture.new_for_pixbuf(scaled)
        except GLib.Error:
            return
        self.picture.set_paintable(texture)
        self.picture.set_size_request(display_w, display_h)
        self.image_overlay.set_size_request(display_w, display_h)
        self.crop_area.set_size_request(display_w, display_h)
        self.zoom_button.set_label(f"{int(round(self.zoom * 100))}%")
        self.crop_area.queue_draw()

    def fit_to_window(self) -> bool:
        if self.pix is None or self.stack.get_visible_child_name() != "view":
            return False
        width = self.scroll.get_width()
        height = self.scroll.get_height()
        if width <= 1:
            width = self.win.get_width() - 40
            height = self.win.get_height() - 220
        avail_w = max(80, width - 18)
        avail_h = max(80, height - 18)
        scale = min(avail_w / self.pix.get_width(),
                    avail_h / self.pix.get_height())
        self.zoom = min(self.ZOOM_MAX, max(self.ZOOM_MIN, scale))
        self.fit_mode = True
        self._update_fit_button()
        self.apply_zoom()
        return False

    def actual_size(self) -> None:
        if self.pix is None:
            return
        self.fit_mode = False
        self.zoom = 1.0
        self._update_fit_button()
        self.apply_zoom()

    def zoom_by(self, factor: float) -> None:
        if self.pix is None:
            return
        self.fit_mode = False
        self._update_fit_button()
        self.zoom = min(self.ZOOM_MAX, max(self.ZOOM_MIN, self.zoom * factor))
        self.apply_zoom()

    def zoom_in(self) -> None:
        if self.pix is None:
            return
        self.fit_mode = False
        self._update_fit_button()
        self.zoom = min(self.ZOOM_MAX, self.zoom * 1.2)
        self.apply_zoom()

    def zoom_out(self) -> None:
        if self.pix is None:
            return
        self.fit_mode = False
        self._update_fit_button()
        self.zoom = max(self.ZOOM_MIN, self.zoom / 1.2)
        self.apply_zoom()

    def toggle_fit(self) -> None:
        if self.fit_mode:
            self.actual_size()
        else:
            self.fit_to_window()

    def _update_fit_button(self) -> None:
        if self.fit_mode:
            self.fit_btn.add_css_class("active")
        else:
            self.fit_btn.remove_css_class("active")

    # ---- navigation ------------------------------------------------------- #

    def prev_image(self) -> None:
        self.stop_slideshow()
        if self.images:
            self.index = (self.index - 1) % len(self.images)
            self.load_current()

    def next_image(self) -> None:
        self.stop_slideshow()
        if self.images:
            self.index = (self.index + 1) % len(self.images)
            self.load_current()

    # ---- rotate / flip ---------------------------------------------------- #

    def rotate(self, clockwise: bool) -> None:
        if self.pix is None:
            return
        rotation = (GdkPixbuf.PixbufRotation.CLOCKWISE if clockwise
                    else GdkPixbuf.PixbufRotation.COUNTERCLOCKWISE)
        self.pix = self.pix.rotate_simple(rotation)
        self._mark_edited()

    def flip(self, horizontal: bool) -> None:
        if self.pix is None:
            return
        self.pix = self.pix.flip(horizontal)
        self._mark_edited()

    def _mark_edited(self) -> None:
        self.modified = True
        self.exit_crop()
        if self.fit_mode:
            self.fit_to_window()
        else:
            self.apply_zoom()
        self._update_status()
        self.populate_info()

    # ---- crop ------------------------------------------------------------- #

    def toggle_crop(self, force_off: bool = False) -> None:
        if self.pix is None:
            return
        if self.crop_mode or force_off:
            self.exit_crop()
        else:
            self.crop_mode = True
            self.crop_rect = (0.12, 0.12, 0.76, 0.76)
            self.crop_aspect = 0.0
            self.crop_area.set_visible(True)
            self.crop_bar.set_reveal_child(True)
            self.crop_btn.add_css_class("active")
            self._update_crop_dims()
            self.crop_area.queue_draw()

    def exit_crop(self) -> None:
        self.crop_mode = False
        self.crop_rect = None
        if hasattr(self, "crop_area"):
            self.crop_area.set_visible(False)
        if hasattr(self, "crop_bar"):
            self.crop_bar.set_reveal_child(False)
        if hasattr(self, "crop_btn"):
            self.crop_btn.remove_css_class("active")

    def set_crop_aspect(self, ratio: float) -> None:
        self.crop_aspect = ratio
        if self.crop_rect is not None and self.pix is not None and ratio > 0:
            x, y, w, h = self.crop_rect
            image_aspect = self.pix.get_width() / max(1, self.pix.get_height())
            # Normalized width/height ratio implied by the requested pixel ratio.
            norm_ratio = ratio / image_aspect
            cx = x + w / 2
            cy = y + h / 2
            if w / max(h, 1e-6) > norm_ratio:
                new_h = h
                new_w = h * norm_ratio
            else:
                new_w = w
                new_h = w / norm_ratio
            new_w = min(new_w, 1.0)
            new_h = min(new_h, 1.0)
            nx = min(max(cx - new_w / 2, 0.0), 1.0 - new_w)
            ny = min(max(cy - new_h / 2, 0.0), 1.0 - new_h)
            self.crop_rect = (nx, ny, new_w, new_h)
            self._update_crop_dims()
            self.crop_area.queue_draw()

    def _attach_crop_gestures(self) -> None:
        drag = Gtk.GestureDrag()
        drag.connect("drag-begin", self._crop_drag_begin)
        drag.connect("drag-update", self._crop_drag_update)
        self.crop_area.add_controller(drag)

    def _crop_drag_begin(self, gesture, start_x: float, start_y: float) -> None:
        self._drag_start = (start_x, start_y)

    def _crop_drag_update(self, gesture, offset_x: float, offset_y: float) -> None:
        if not self.crop_mode or self.pix is None:
            return
        start = getattr(self, "_drag_start", None)
        if start is None:
            ok, sx, sy = gesture.get_start_point()
            if not ok:
                return
            start = (sx, sy)
        width = max(1, self.crop_area.get_width())
        height = max(1, self.crop_area.get_height())
        x0, y0 = start
        x1 = min(max(x0 + offset_x, 0), width)
        y1 = min(max(y0 + offset_y, 0), height)
        left = max(0, min(x0, x1))
        top = max(0, min(y0, y1))
        rw = abs(x1 - x0)
        rh = abs(y1 - y0)
        if self.crop_aspect > 0:
            pixel_aspect = self.crop_aspect
            if rw / max(rh, 1e-6) > pixel_aspect:
                rw = rh * pixel_aspect
            else:
                rh = rw / pixel_aspect
        rw = min(rw, width - left)
        rh = min(rh, height - top)
        self.crop_rect = (left / width, top / height, rw / width, rh / height)
        self._update_crop_dims()
        self.crop_area.queue_draw()

    def _update_crop_dims(self) -> None:
        if self.crop_rect is None or self.pix is None:
            self.crop_dims.set_text("")
            return
        _x, _y, w, h = self.crop_rect
        pw = max(1, int(round(w * self.pix.get_width())))
        ph = max(1, int(round(h * self.pix.get_height())))
        self.crop_dims.set_text(f"{pw} x {ph}")

    def _draw_crop(self, _area, cr, width: int, height: int) -> None:
        if not self.crop_mode or self.crop_rect is None:
            return
        nx, ny, nw, nh = self.crop_rect
        x = nx * width
        y = ny * height
        rw = nw * width
        rh = nh * height
        cr.set_source_rgba(0.03, 0.04, 0.07, 0.52)
        # Four rectangles leave the selection hole unobscured.
        cr.rectangle(0, 0, width, y)
        cr.rectangle(0, y + rh, width, max(0, height - y - rh))
        cr.rectangle(0, y, x, rh)
        cr.rectangle(x + rw, y, max(0, width - x - rw), rh)
        cr.fill()
        cr.set_source_rgba(0.54, 0.78, 1.0, 0.95)
        cr.set_line_width(1.6)
        cr.rectangle(x + 0.5, y + 0.5, rw - 1, rh - 1)
        cr.stroke()
        # Rule of thirds.
        cr.set_line_width(1.0)
        cr.set_source_rgba(1, 1, 1, 0.45)
        for fraction in (1 / 3, 2 / 3):
            cr.move_to(x + rw * fraction, y)
            cr.line_to(x + rw * fraction, y + rh)
            cr.move_to(x, y + rh * fraction)
            cr.line_to(x + rw, y + rh * fraction)
        cr.stroke()

    def apply_crop(self) -> None:
        if self.pix is None or self.crop_rect is None:
            return
        nx, ny, nw, nh = self.crop_rect
        iw = self.pix.get_width()
        ih = self.pix.get_height()
        x = max(0, int(round(nx * iw)))
        y = max(0, int(round(ny * ih)))
        w = max(1, min(iw - x, int(round(nw * iw))))
        h = max(1, min(ih - y, int(round(nh * ih))))
        try:
            sub = self.pix.new_subpixbuf(x, y, w, h)
            cropped = sub.copy() if sub is not None else None
        except GLib.Error as exc:
            info_dialog(self.win, self.tr("Crop failed"), exc.message)
            return
        if cropped is None:
            info_dialog(self.win, self.tr("Crop failed"),
                        self.tr("The selected region could not be cropped."))
            return
        self.pix = cropped
        self.modified = True
        self.exit_crop()
        self.fit_to_window()
        self._update_status()
        self.populate_info()

    # ---- resize ----------------------------------------------------------- #

    def open_resize(self) -> None:
        if self.pix is None:
            return
        tr = self.tr
        width = self.pix.get_width()
        height = self.pix.get_height()
        dialog = Gtk.Window()
        dialog.set_title(tr("Resize Image"))
        dialog.set_transient_for(self.win)
        dialog.set_modal(True)
        dialog.set_default_size(380, 300)
        dialog.add_css_class("zde-app")
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        for margin in ("top", "bottom", "start", "end"):
            getattr(box, f"set_margin_{margin}")(18)
        dialog.set_child(box)

        heading = Gtk.Label(label=tr("Resize Image"), xalign=0)
        heading.add_css_class("h1")
        box.append(heading)

        grid = Gtk.Grid()
        grid.set_row_spacing(10)
        grid.set_column_spacing(10)
        box.append(grid)
        grid.attach(Gtk.Label(label=tr("Width (px)"), xalign=0), 0, 0, 1, 1)
        width_spin = Gtk.SpinButton.new_with_range(1, 20000, 1)
        width_spin.set_value(width)
        grid.attach(width_spin, 1, 0, 1, 1)
        grid.attach(Gtk.Label(label=tr("Height (px)"), xalign=0), 0, 1, 1, 1)
        height_spin = Gtk.SpinButton.new_with_range(1, 20000, 1)
        height_spin.set_value(height)
        grid.attach(height_spin, 1, 1, 1, 1)

        keep_row, keep_switch = switch_row(
            tr("Keep aspect ratio"), True, lambda _active: None)
        box.append(keep_row)

        presets = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        presets.append(Gtk.Label(label=tr("Presets:")))
        for target_width in (1920, 1280, 800):
            button = Gtk.Button(label=str(target_width))
            button.add_css_class("ghost")

            def apply_preset(_b, tw=target_width):
                width_spin.set_value(tw)
                if keep_switch.get_active():
                    height_spin.set_value(round(tw * height / width))

            button.connect("clicked", apply_preset)
            presets.append(button)
        box.append(presets)

        buttons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        buttons.set_halign(Gtk.Align.END)
        cancel = Gtk.Button(label=tr("Cancel"))
        apply_btn = Gtk.Button(label=tr("Apply"))
        apply_btn.add_css_class("primary")
        buttons.append(cancel)
        buttons.append(apply_btn)
        box.append(buttons)

        syncing = {"value": False}

        def on_width(_spin):
            if keep_switch.get_active() and not syncing["value"]:
                syncing["value"] = True
                height_spin.set_value(round(width_spin.get_value() * height / width))
                syncing["value"] = False

        def on_height(_spin):
            if keep_switch.get_active() and not syncing["value"]:
                syncing["value"] = True
                width_spin.set_value(round(height_spin.get_value() * width / height))
                syncing["value"] = False

        width_spin.connect("value-changed", on_width)
        height_spin.connect("value-changed", on_height)
        cancel.connect("clicked", lambda _b: dialog.close())

        def confirm():
            new_w = max(1, int(width_spin.get_value()))
            new_h = max(1, int(height_spin.get_value()))
            try:
                resized = self.pix.scale_simple(
                    new_w, new_h, GdkPixbuf.InterpType.BILINEAR)
            except GLib.Error as exc:
                info_dialog(self.win, tr("Resize failed"), exc.message)
                return
            self.pix = resized
            self.modified = True
            dialog.close()
            self.fit_to_window()
            self._update_status()
            self.populate_info()

        apply_btn.connect("clicked", lambda _b: confirm())
        dialog.present()

    # ---- save as ---------------------------------------------------------- #

    def save_as(self, after_save=None) -> None:
        if self.pix is None or self.current_path is None:
            if after_save is not None:
                after_save(None)
            return
        tr = self.tr
        dialog = Gtk.FileDialog()
        dialog.set_title(tr("Save Image As"))
        stem = self.current_path.stem + "-edited"
        dialog.set_initial_name(stem + ".png")
        dialog.set_initial_folder(Gio.File.new_for_path(str(self.current_path.parent)))
        filters = Gio.ListStore.new(Gtk.FileFilter)
        for name, patterns in (
            (tr("PNG image"), ["*.png"]),
            (tr("JPEG image"), ["*.jpg", "*.jpeg"]),
            (tr("WebP image"), ["*.webp"]),
        ):
            filt = Gtk.FileFilter()
            filt.set_name(name)
            for pattern in patterns:
                filt.add_pattern(pattern)
            filters.append(filt)
        dialog.set_filters(filters)
        dialog.set_default_filter(filters.get_item(0))

        def on_finish(dlg, result):
            try:
                gio_file = dlg.save_finish(result)
            except GLib.Error:
                if after_save is not None:
                    after_save(None)
                return
            if gio_file is None or not gio_file.get_path():
                if after_save is not None:
                    after_save(None)
                return
            target = Path(gio_file.get_path())
            if target.resolve() == self.current_path.resolve():
                info_dialog(self.win, tr("Choose a new file name"),
                            tr("The original image is never overwritten silently. "
                               "Pick a different name or folder."))
                if after_save is not None:
                    after_save(None)
                return
            ext = target.suffix.lower().lstrip(".")
            if ext in ("jpg", "jpeg"):
                self._quality_dialog(tr("JPEG quality"), 90,
                                     lambda q: self._write_image(target, "jpeg", q,
                                                                  after_save))
            elif ext == "webp":
                self._quality_dialog(tr("WebP quality"), 90,
                                     lambda q: self._write_image(target, "webp", q,
                                                                  after_save))
            else:
                if not target.suffix:
                    target = target.with_suffix(".png")
                self._write_image(target, "png", 90, after_save)

        dialog.save(self.win, None, on_finish)

    def _quality_dialog(self, title: str, default: int, on_ok) -> None:
        dialog = Gtk.Window()
        dialog.set_title(title)
        dialog.set_transient_for(self.win)
        dialog.set_modal(True)
        dialog.set_default_size(340, 170)
        dialog.add_css_class("zde-app")
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        box.set_margin_top(18)
        box.set_margin_bottom(16)
        box.set_margin_start(20)
        box.set_margin_end(20)
        dialog.set_child(box)
        label = Gtk.Label(label=title, xalign=0)
        label.add_css_class("h1")
        box.append(label)
        scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 1, 100, 1)
        scale.set_value(default)
        scale.set_draw_value(True)
        box.append(scale)
        buttons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        buttons.set_halign(Gtk.Align.END)
        cancel = Gtk.Button(label=self.tr("Cancel"))
        ok = Gtk.Button(label=self.tr("Save"))
        ok.add_css_class("primary")
        buttons.append(cancel)
        buttons.append(ok)
        box.append(buttons)
        cancel.connect("clicked", lambda _b: dialog.close())

        def confirm():
            value = int(scale.get_value())
            dialog.close()
            on_ok(value)

        ok.connect("clicked", lambda _b: confirm())
        dialog.present()

    def _write_image(self, target: Path, image_type: str, quality: int,
                     after_save=None) -> None:
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            if image_type == "png":
                self.pix.savev(str(target), "png", [], [])
            else:
                self.pix.savev(str(target), image_type,
                               ["quality"], [str(quality)])
        except (GLib.Error, OSError) as exc:
            info_dialog(self.win, self.tr("Save failed"), str(exc))
            if after_save is not None:
                after_save(None)
            return
        self.modified = False
        self._adopt_saved_file(target)
        self._update_status()
        self.populate_info()
        self.set_status_message(self.tr("Saved a copy to {}").format(target.name))
        if after_save is not None:
            after_save(target)

    def _adopt_saved_file(self, target: Path) -> None:
        """Make a freshly saved copy the current image when it shares a folder."""
        self.current_path = target
        if self.folder is not None and target.parent == self.folder:
            if target not in self.images:
                self.images = sorted(
                    set(self.images + [target]),
                    key=lambda item: item.name.casefold(),
                )
            self.index = self.images.index(target)
            self.rebuild_filmstrip()

    def set_status_message(self, text: str) -> None:
        # The viewer status row doubles as a transient message surface.
        self.status_meta.set_text(text)
        GLib.timeout_add_seconds(5, lambda: (self._update_status(), False)[1])

    # ---- info sidebar ----------------------------------------------------- #

    def toggle_info(self) -> None:
        reveal = not self.info_revealer.get_reveal_child()
        self.info_revealer.set_reveal_child(reveal)
        if reveal:
            self.info_btn.add_css_class("active")
            self.populate_info()
        else:
            self.info_btn.remove_css_class("active")

    def populate_info(self) -> None:
        if self.info_revealer is None or not self.info_revealer.get_reveal_child():
            return
        while self.info_box.get_first_child() is not None:
            self.info_box.remove(self.info_box.get_first_child())
        if self.current_path is None:
            return
        general, exif_rows = extract_image_metadata(
            self.current_path, self.pix, self.tr)
        self.info_box.append(self._info_section(self.tr("File"), general))
        if exif_rows:
            self.info_box.append(self._info_section(self.tr("EXIF"), exif_rows))
        self.info_box.append(self._info_actions())

    def _info_section(self, title: str, rows: list[tuple[str, str]]) -> Gtk.Widget:
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=7)
        card.add_css_class("card")
        heading = Gtk.Label(label=title, xalign=0)
        heading.add_css_class("section-title")
        card.append(heading)
        grid = Gtk.Grid()
        grid.set_row_spacing(6)
        grid.set_column_spacing(10)
        card.append(grid)
        for index, (key, value) in enumerate(rows):
            key_label = Gtk.Label(label=key, xalign=0)
            key_label.add_css_class("dim-label")
            key_label.set_valign(Gtk.Align.START)
            value_label = Gtk.Label(label=value, xalign=0, wrap=True)
            value_label.set_selectable(True)
            value_label.set_hexpand(True)
            grid.attach(key_label, 0, index, 1, 1)
            grid.attach(value_label, 1, index, 1, 1)
        return card

    def _info_actions(self) -> Gtk.Widget:
        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        card.add_css_class("card")
        copy_path = text_icon_button(
            self.tr("Copy file path"), "edit-copy-symbolic", "", "ghost")
        copy_path.connect("clicked", lambda _b: (
            clipboard_set_text(str(self.current_path)),
            self.set_status_message(self.tr("Path copied to clipboard"))))
        card.append(copy_path)
        open_folder = text_icon_button(
            self.tr("Open containing folder"), "folder-open-symbolic", "", "ghost")
        open_folder.connect("clicked", lambda _b: _xdg_open(self.current_path.parent))
        card.append(open_folder)
        return card

    # ---- wallpaper -------------------------------------------------------- #

    def set_wallpaper(self) -> None:
        if self.current_path is None:
            return
        if self.modified:
            dialog = Gtk.AlertDialog()
            dialog.set_message(self.tr("Unsaved edits"))
            dialog.set_detail(self.tr(
                "The current image has unsaved edits. Save a copy first, or "
                "use the original file as the wallpaper."))
            dialog.set_buttons([
                self.tr("Cancel"), self.tr("Use Original"),
                self.tr("Save As..."),
            ])
            dialog.set_cancel_button(0)

            def choose(dlg, result):
                try:
                    choice = dlg.choose_finish(result)
                except GLib.Error:
                    return
                if choice == 1:
                    self.apply_wallpaper(self.current_path)
                elif choice == 2:
                    self.save_as(after_save=lambda p: p and self.apply_wallpaper(p))

            dialog.choose(self.win, None, choose)
        else:
            self.apply_wallpaper(self.current_path)

    def apply_wallpaper(self, image_path: Path) -> None:
        settings_path = Path.home() / ".config" / "zde" / "settings.json"
        data: dict = {}
        try:
            if settings_path.is_file():
                loaded = json.loads(settings_path.read_text("utf-8"))
                if isinstance(loaded, dict):
                    data = loaded
        except (OSError, ValueError):
            data = {}
        data["wallpaper"] = str(image_path)
        try:
            settings_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = settings_path.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), "utf-8")
            os.replace(tmp, settings_path)
        except OSError as exc:
            info_dialog(self.win, self.tr("Could not save wallpaper"), str(exc))
            return
        ipc_send({"cmd": "reload_settings"})
        info_dialog(
            self.win, self.tr("Wallpaper saved"),
            self.tr("Wallpaper saved. It applies to the desktop immediately when "
                    "the shell reloads its settings (or next login)."))

    # ---- trash ------------------------------------------------------------ #

    def delete_current(self) -> None:
        if self.current_path is None:
            return
        path = self.current_path

        def work():
            Gio.File.new_for_path(str(path)).trash(None)

        def done(_result, error):
            if error is not None:
                info_dialog(self.win, self.tr("Delete failed"), str(error))
                return
            if path in self.images:
                removed_index = self.images.index(path)
                self.images.remove(path)
                if self.images:
                    self.index = min(removed_index, len(self.images) - 1)
                    self.rebuild_filmstrip()
                    self.load_current()
                else:
                    self.images = []
                    self.index = 0
                    self.pix = None
                    self.rebuild_filmstrip()
                    self.stack.set_visible_child_name("empty")

        self.run_viewer_job(self.tr("Moving to Trash..."), work, done)

    def run_viewer_job(self, message: str, work, done) -> None:
        # Viewer has no spinner of its own; thread errors still surface.
        def runner():
            error = None
            try:
                work()
            except Exception as exc:
                error = exc
            GLib.idle_add(lambda: (done(None, error), False)[1])

        run_daemon_thread(runner)

    # ---- slideshow -------------------------------------------------------- #

    def toggle_slideshow(self) -> None:
        if self.slide_playing:
            self.stop_slideshow()
            return
        if len(self.images) < 2:
            info_dialog(self.win, self.tr("Slideshow"),
                        self.tr("Open a folder with at least two images to start "
                                "a slideshow."))
            return
        self.slide_playing = True
        self.slide_icon.set_from_icon_name("media-playback-pause-symbolic")
        self.slide_btn.set_tooltip_text(self.tr("Stop slideshow"))
        self.slide_id = GLib.timeout_add_seconds(3, self._slideshow_tick)

    def _slideshow_tick(self) -> bool:
        if not self.slide_playing:
            return False
        if self.images:
            self.index = (self.index + 1) % len(self.images)
            self.load_current()
        return True

    def stop_slideshow(self) -> None:
        if self.slide_id:
            GLib.source_remove(self.slide_id)
            self.slide_id = 0
        self.slide_playing = False
        if hasattr(self, "slide_icon"):
            self.slide_icon.set_from_icon_name("media-playback-start-symbolic")
            self.slide_btn.set_tooltip_text(self.tr("Start slideshow (3 seconds)"))

    # ---- help / close ----------------------------------------------------- #

    def show_help(self) -> None:
        tr = self.tr
        groups = [
            (tr("Navigation"), [
                ("Left / Right", tr("Previous / next image (wraps around)")),
                ("Ctrl+O", tr("Open an image")),
                ("Delete", tr("Move current image to Trash")),
            ]),
            (tr("Zoom and view"), [
                ("+ / - or Ctrl++ / Ctrl+-", tr("Zoom in / out")),
                ("0 or Ctrl+0", tr("Actual size (100%)")),
                ("F", tr("Toggle fit-to-window")),
                ("I", tr("Toggle the information sidebar")),
            ]),
            (tr("Editing"), [
                ("R", tr("Rotate clockwise")),
                ("Ctrl+R", tr("Rotate counter-clockwise")),
                ("H", tr("Flip horizontal")),
                ("Esc", tr("Cancel crop")),
            ]),
            (tr("Slideshow"), [
                (tr("Toolbar play button"), tr("Advances every 3 seconds")),
            ]),
        ]
        shortcuts_window(self.win, tr("Image Viewer Shortcuts"), groups)

    def _on_close(self, _win) -> bool:
        self.stop_slideshow()
        self.thumb_gen += 1
        return False


def build_viewer(win: Gtk.ApplicationWindow, _app) -> None:
    _ = get_i18n().tr
    win.set_default_size(980, 700)
    ImageViewerApp(win, _)


# =========================================================================== #
# APP 3 — MEDIA PLAYER
# =========================================================================== #

MEDIA_DEFAULTS = {
    "volume": 0.8,
    "muted": False,
    "rate": 1.0,
    "loop_mode": "off",
    "shuffle": False,
    "eq": [0.0, 0.0, 0.0],
    "playlist": [],
    "subtitle_dir": "",
}

PLAYBACK_RATES = [0.5, 0.75, 1.0, 1.25, 1.5, 2.0]


class PlaybinBackend:
    """GStreamer playbin with scaletempo + 3-band equalizer audio filter."""

    supports_effects = True

    def __init__(self, app: "MediaPlayerApp"):
        self.app = app
        self.rate = 1.0
        self.pending_subtitle: str | None = None
        self.pb = Gst.ElementFactory.make("playbin", "mira-player")
        if self.pb is None:
            raise RuntimeError("GStreamer playbin element is unavailable")

        # Audio processing bin: equalizer -> scaletempo -> audioconvert.
        self.audio_bin = Gst.Bin.new("mira-audio-filter")
        self.eq = Gst.ElementFactory.make("equalizer-3bands", "mira-eq")
        self.scaletempo = Gst.ElementFactory.make("scaletempo", "mira-tempo")
        self.audioconvert = Gst.ElementFactory.make("audioconvert", "mira-convert")
        if self.eq and self.scaletempo and self.audioconvert:
            # Note: Gst.Bin.add_many is varargs and unavailable through GI.
            self.audio_bin.add(self.eq)
            self.audio_bin.add(self.scaletempo)
            self.audio_bin.add(self.audioconvert)
            self.eq.link(self.scaletempo)
            self.scaletempo.link(self.audioconvert)
            sink_pad = self.eq.get_static_pad("sink")
            src_pad = self.audioconvert.get_static_pad("src")
            self.audio_bin.add_pad(Gst.GhostPad.new("sink", sink_pad))
            self.audio_bin.add_pad(Gst.GhostPad.new("src", src_pad))
            self.pb.set_property("audio-filter", self.audio_bin)

        # Optional GTK4 video sink (ships with gst-plugin-gtk4 on MiraOS ISO).
        self.video_sink = None
        factory = Gst.ElementFactory.find("gtk4paintablesink")
        if factory is not None:
            self.video_sink = Gst.ElementFactory.make("gtk4paintablesink", "mira-vsink")
            if self.video_sink is not None:
                self.pb.set_property("video-sink", self.video_sink)
                self.video_sink.connect("notify::paintable", self._on_paintable)

        self.pb.set_property("volume", float(app.settings.get("volume", 0.8)))
        self.pb.set_property("mute", bool(app.settings.get("muted", False)))

        bus = self.pb.get_bus()
        bus.add_signal_watch()
        bus.connect("message", self._on_bus_message)

    def _on_paintable(self, sink, _pspec) -> None:
        try:
            paintable = sink.get_property("paintable")
        except GLib.Error:
            paintable = None
        if paintable is not None:
            GLib.idle_add(lambda: (self.app.set_video_paintable(paintable), False)[1])

    def _on_bus_message(self, _bus, message) -> None:
        if message is None:
            return
        if message.type == Gst.MessageType.EOS:
            self.app.on_track_eos()
        elif message.type == Gst.MessageType.ERROR:
            error, debug = message.parse_error()
            detail = error.message if error is not None else "Playback error"
            if debug:
                detail = f"{detail} ({debug})"
            self.app.on_backend_error(detail)

    def load(self, uri: str, autoplay: bool = True) -> None:
        if self.pending_subtitle:
            self._apply_subtitle_property(self.pending_subtitle)
        self.pb.set_property("uri", uri)
        self.pb.set_state(Gst.State.PLAYING if autoplay else Gst.State.PAUSED)
        if autoplay:
            GLib.timeout_add(180, self._apply_rate_timeout)

    def play(self) -> None:
        self.pb.set_state(Gst.State.PLAYING)
        self._apply_rate()

    def pause(self) -> None:
        self.pb.set_state(Gst.State.PAUSED)

    def toggle(self) -> bool:
        _ret, state, _pending = self.pb.get_state(0)
        if state == Gst.State.PLAYING:
            self.pause()
            return False
        self.play()
        return True

    def seek_seconds(self, seconds: float) -> None:
        try:
            self.pb.seek_simple(
                Gst.Format.TIME,
                Gst.SeekFlags.FLUSH | Gst.SeekFlags.KEY_UNIT,
                int(max(0, seconds) * Gst.SECOND),
            )
        except GLib.Error:
            pass

    def position(self) -> float:
        try:
            ok, value = self.pb.query_position(Gst.Format.TIME)
            if ok:
                return value / Gst.SECOND
        except GLib.Error:
            pass
        return 0.0

    def duration(self) -> float:
        try:
            ok, value = self.pb.query_duration(Gst.Format.TIME)
            if ok:
                return value / Gst.SECOND
        except GLib.Error:
            pass
        return 0.0

    def set_volume(self, value: float) -> None:
        try:
            self.pb.set_property("volume", max(0.0, min(1.0, value)))
        except GLib.Error:
            pass

    def set_muted(self, muted: bool) -> None:
        try:
            self.pb.set_property("mute", bool(muted))
        except GLib.Error:
            pass

    def set_rate(self, rate: float) -> None:
        self.rate = float(rate)
        self._apply_rate()

    def _apply_rate_timeout(self) -> bool:
        self._apply_rate()
        return False

    def _apply_rate(self) -> None:
        try:
            _ret, state, _pending = self.pb.get_state(0)
            if state not in (Gst.State.PLAYING, Gst.State.PAUSED):
                GLib.timeout_add(160, self._apply_rate_timeout)
                return
            self.pb.seek(
                self.rate, Gst.Format.TIME, Gst.SeekFlags.FLUSH,
                Gst.SeekType.NONE, 0, Gst.SeekType.NONE, -1,
            )
        except GLib.Error:
            # Some sinks refuse trick-mode rates; playback still works at 1x.
            pass

    def set_eq(self, bass: float, mid: float, treble: float) -> None:
        if not self.eq:
            return
        for name, value in (("band0", bass), ("band1", mid), ("band2", treble)):
            try:
                self.eq.set_property(name, float(value))
            except GLib.Error:
                pass

    def _apply_subtitle_property(self, path: str) -> None:
        try:
            self.pb.set_property("suburi", GLib.filename_to_uri(str(path), None))
            flags = int(self.pb.get_property("flags"))
            self.pb.set_property("flags", flags | 0x4)  # GST_PLAY_FLAG_TEXT
        except (GLib.Error, TypeError):
            pass

    def set_subtitle(self, path: str | None) -> None:
        self.pending_subtitle = path
        if path is None:
            return
        self._apply_subtitle_property(path)
        # Flush the pipeline so the new suburi is picked up mid-playback.
        position_ns = int(self.position() * Gst.SECOND)
        try:
            self.pb.seek(
                self.rate, Gst.Format.TIME, Gst.SeekFlags.FLUSH,
                Gst.SeekType.SET, position_ns, Gst.SeekType.NONE, 0,
            )
        except GLib.Error:
            pass

    def stop(self) -> None:
        try:
            self.pb.set_state(Gst.State.NULL)
        except GLib.Error:
            pass


class GtkVideoBackend:
    """Fallback backend using Gtk.Video / Gtk.MediaStream (no effects)."""

    supports_effects = False

    def __init__(self, app: "MediaPlayerApp", video: Gtk.Video):
        self.app = app
        self.video = video
        self.stream: Gtk.MediaStream | None = None
        self._ended_connected = False
        self.video.connect("notify::media-stream", self._on_stream_changed)
        self._on_stream_changed()

    def _on_stream_changed(self, *_args) -> None:
        stream = self.video.get_media_stream()
        if stream is None or stream is self.stream:
            return
        self.stream = stream
        if not self._ended_connected:
            stream.connect("notify::ended", self._on_ended)
            self._ended_connected = True
        stream.set_volume(float(self.app.settings.get("volume", 0.8)))
        stream.set_muted(bool(self.app.settings.get("muted", False)))

    def _on_ended(self, stream, _pspec) -> None:
        try:
            if stream.get_ended():
                self.app.on_track_eos()
        except GLib.Error:
            pass

    def load(self, uri: str, autoplay: bool = True) -> None:
        self.video.set_file(Gio.File.new_for_uri(uri))
        self._on_stream_changed()
        if autoplay:
            self.play()

    def play(self) -> None:
        if self.stream is not None:
            self.stream.play()

    def pause(self) -> None:
        if self.stream is not None:
            self.stream.pause()

    def toggle(self) -> bool:
        if self.stream is None:
            return False
        if self.stream.get_playing():
            self.stream.pause()
            return False
        self.stream.play()
        return True

    def seek_seconds(self, seconds: float) -> None:
        if self.stream is not None:
            self.stream.seek(int(max(0, seconds) * 1_000_000))

    def position(self) -> float:
        if self.stream is not None:
            try:
                return self.stream.get_timestamp() / 1_000_000.0
            except GLib.Error:
                return 0.0
        return 0.0

    def duration(self) -> float:
        if self.stream is not None:
            try:
                return self.stream.get_duration() / 1_000_000.0
            except GLib.Error:
                return 0.0
        return 0.0

    def set_volume(self, value: float) -> None:
        if self.stream is not None:
            self.stream.set_volume(max(0.0, min(1.0, value)))

    def set_muted(self, muted: bool) -> None:
        if self.stream is not None:
            self.stream.set_muted(bool(muted))

    def set_rate(self, _rate: float) -> None:
        return None

    def set_eq(self, _b: float, _m: float, _t: float) -> None:
        return None

    def set_subtitle(self, _path: str | None) -> None:
        return None

    def stop(self) -> None:
        try:
            if self.stream is not None:
                self.stream.pause()
            self.video.set_file(None)
        except GLib.Error:
            pass


class MediaPlayerApp:
    """Playlist-driven media player with GStreamer and Gtk.Video backends."""

    def __init__(self, win: Gtk.ApplicationWindow, tr):
        Gst.init(None)
        self.win = win
        self.tr = tr
        self.settings = load_app_settings("media", MEDIA_DEFAULTS)
        for key, value in MEDIA_DEFAULTS.items():
            self.settings.setdefault(key, value)

        self.items: list[Path] = []
        saved = self.settings.get("playlist", [])
        if isinstance(saved, list):
            for raw in saved:
                try:
                    path = Path(str(raw))
                    if path.is_file():
                        self.items.append(path)
                except (TypeError, ValueError, OSError):
                    continue
        self.index = 0 if self.items else -1
        self.loop_mode = str(self.settings.get("loop_mode", "off"))
        if self.loop_mode not in ("off", "all", "one"):
            self.loop_mode = "off"
        self.shuffle = bool(self.settings.get("shuffle", False))
        self.volume = float(self.settings.get("volume", 0.8))
        self.muted = bool(self.settings.get("muted", False))
        self.rate = float(self.settings.get("rate", 1.0))
        eq = self.settings.get("eq", [0.0, 0.0, 0.0])
        self.eq = [float(eq[0]) if len(eq) > 0 else 0.0,
                   float(eq[1]) if len(eq) > 1 else 0.0,
                   float(eq[2]) if len(eq) > 2 else 0.0]

        self.backend = None
        self.using_custom_sink = False
        self._syncing_scale = False
        self._poll_id = 0
        self.row_duration: dict[str, Gtk.Label] = {}

        self._build_ui()
        self._init_backend()
        self._bind_keys()
        self._rebuild_playlist()
        if 0 <= self.index < len(self.items):
            self.load_current(autoplay=False)
        self._poll_id = GLib.timeout_add(MEDIA_POLL_MS, self._poll)
        win.connect("close-request", self._on_close)

    # ---- UI --------------------------------------------------------------- #

    def _build_ui(self) -> None:
        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        root.set_margin_top(10)
        root.set_margin_bottom(8)
        root.set_margin_start(10)
        root.set_margin_end(10)
        self.win.set_child(root)

        root.append(self._build_toolbar())

        self.status_label = Gtk.Label(xalign=0)
        self.status_label.add_css_class("dim-label")
        self.status_label.set_ellipsize(3)
        root.append(self.status_label)

        paned = Gtk.Paned(orientation=Gtk.Orientation.HORIZONTAL)
        paned.set_vexpand(True)
        paned.set_hexpand(True)
        root.append(paned)

        paned.set_start_child(self._build_stage())
        self.playlist_revealer = Gtk.Revealer()
        self.playlist_revealer.set_reveal_child(True)
        self.playlist_revealer.set_transition_type(Gtk.RevealerTransitionType.SLIDE_LEFT)
        self.playlist_revealer.set_child(self._build_playlist())
        self.playlist_revealer.set_size_request(300, -1)
        paned.set_end_child(self.playlist_revealer)
        GLib.idle_add(lambda: paned.set_position(max(520, self.win.get_width() - 320)))

    def _icon_button(self, icon: str, tooltip: str, callback) -> Gtk.Button:
        button = icon_button(icon, tooltip, "ghost")
        button.add_css_class("toolbar-btn")
        button.connect("clicked", lambda _b: callback())
        return button

    def _build_toolbar(self) -> Gtk.Box:
        bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)

        open_files = text_icon_button(
            self.tr("Open Files"), "document-open-symbolic",
            self.tr("Open audio or video files (Ctrl+O)"), "primary")
        open_files.connect("clicked", lambda _b: self.open_files_dialog())
        bar.append(open_files)

        add_folder = text_icon_button(
            self.tr("Add Folder"), "folder-new-symbolic",
            self.tr("Add all media files from a folder"), "ghost")
        add_folder.connect("clicked", lambda _b: self.add_folder_dialog())
        bar.append(add_folder)

        self.title_label = Gtk.Label(label=self.tr("No track loaded"))
        self.title_label.set_hexpand(True)
        self.title_label.set_xalign(0)
        self.title_label.set_ellipsize(3)
        self.title_label.add_css_class("row-title")
        self.title_label.set_margin_start(10)
        bar.append(self.title_label)

        # Loop mode cycle button.
        self.loop_btn = Gtk.Button()
        loop_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=5)
        self.loop_icon = Gtk.Image.new_from_icon_name("media-playlist-repeat-symbolic")
        self.loop_icon.set_pixel_size(16)
        loop_box.append(self.loop_icon)
        self.loop_mode_label = Gtk.Label(label=self.tr("Off"))
        loop_box.append(self.loop_mode_label)
        self.loop_btn.set_child(loop_box)
        self.loop_btn.add_css_class("ghost")
        self.loop_btn.connect("clicked", lambda _b: self.cycle_loop_mode())
        bar.append(self.loop_btn)

        self.shuffle_btn = self._icon_button(
            "media-playlist-shuffle-symbolic",
            self.tr("Shuffle"), self.toggle_shuffle)
        bar.append(self.shuffle_btn)

        subtitle_icon = resolve_icon(
            ["media-view-subtitles-symbolic", "cc-symbolic",
             "text-x-generic-symbolic"], "text-x-generic-symbolic")
        self.subtitle_btn = self._icon_button(
            subtitle_icon, self.tr("Load subtitles (.srt, .ass, .vtt)"),
            self.subtitle_dialog)
        bar.append(self.subtitle_btn)

        self.eq_btn = Gtk.MenuButton()
        eq_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=5)
        eq_icon = Gtk.Image.new_from_icon_name("audio-volume-high-symbolic")
        eq_icon.set_pixel_size(16)
        eq_box.append(eq_icon)
        eq_box.append(Gtk.Label(label=self.tr("EQ")))
        self.eq_btn.set_child(eq_box)
        self.eq_btn.add_css_class("ghost")
        self.eq_btn.set_tooltip_text(self.tr("Equalizer"))
        self.eq_btn.set_popover(self._build_eq_popover())
        bar.append(self.eq_btn)

        self.speed_btn = Gtk.MenuButton()
        speed_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        self.speed_label = Gtk.Label(label=f"{self.rate:g}x")
        speed_box.append(self.speed_label)
        arrow = Gtk.Image.new_from_icon_name("pan-down-symbolic")
        arrow.set_pixel_size(11)
        speed_box.append(arrow)
        self.speed_btn.set_child(speed_box)
        self.speed_btn.add_css_class("ghost")
        self.speed_btn.set_tooltip_text(self.tr("Playback speed"))
        self.speed_btn.set_popover(self._build_speed_popover())
        bar.append(self.speed_btn)

        self.playlist_toggle_btn = self._icon_button(
            "view-list-symbolic", self.tr("Toggle playlist"),
            self.toggle_playlist)
        self.playlist_toggle_btn.add_css_class("active")
        bar.append(self.playlist_toggle_btn)

        self.fullscreen_btn = self._icon_button(
            "view-fullscreen-symbolic", self.tr("Fullscreen (F)"),
            self.toggle_fullscreen)
        bar.append(self.fullscreen_btn)

        bar.append(self._icon_button(
            "dialog-information-symbolic",
            self.tr("Keyboard shortcuts"), self.show_help))

        self._update_loop_button()
        self._update_shuffle_button()
        return bar

    def _build_stage(self) -> Gtk.Widget:
        overlay = Gtk.Overlay()
        overlay.set_hexpand(True)
        overlay.set_vexpand(True)

        frame = Gtk.Frame()
        frame.add_css_class("view")
        self.video_stack = Gtk.Stack()
        self.video_stack.set_hexpand(True)
        self.video_stack.set_vexpand(True)
        self.picture = Gtk.Picture()
        self.picture.set_hexpand(True)
        self.picture.set_vexpand(True)
        self.video = Gtk.Video()
        self.video.set_hexpand(True)
        self.video.set_vexpand(True)
        self.video.set_autoplay(False)
        self.video_stack.add_named(self.picture, "picture")
        self.video_stack.add_named(self.video, "video")
        frame.set_child(self.video_stack)
        overlay.set_child(frame)

        controls = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        controls.add_css_class("card")
        controls.set_margin_start(10)
        controls.set_margin_end(10)
        controls.set_margin_bottom(10)
        controls.set_margin_top(6)
        controls.set_valign(Gtk.Align.END)
        controls.set_halign(Gtk.Align.FILL)

        self.play_btn = Gtk.Button()
        self.play_icon = Gtk.Image.new_from_icon_name("media-playback-start-symbolic")
        self.play_icon.set_pixel_size(20)
        self.play_btn.set_child(self.play_icon)
        self.play_btn.add_css_class("primary")
        self.play_btn.set_tooltip_text(self.tr("Play or pause (Space)"))
        self.play_btn.connect("clicked", lambda _b: self.toggle_playback())
        controls.append(self.play_btn)

        controls.append(self._mini_button(
            "media-skip-backward-symbolic", self.tr("Previous (P)"), self.prev_track))
        controls.append(self._mini_button(
            "media-skip-forward-symbolic", self.tr("Next (N)"), self.next_track))

        self.current_time = Gtk.Label(label="0:00")
        self.current_time.add_css_class("mono")
        self.current_time.set_width_chars(5)
        controls.append(self.current_time)

        self.seek_scale = Gtk.Scale.new_with_range(
            Gtk.Orientation.HORIZONTAL, 0.0, 1.0, 0.1)
        self.seek_scale.set_hexpand(True)
        self.seek_scale.set_draw_value(False)
        self.seek_scale.connect("value-changed", self._on_seek_changed)
        controls.append(self.seek_scale)

        self.duration_label = Gtk.Label(label="0:00")
        self.duration_label.add_css_class("mono")
        self.duration_label.set_width_chars(5)
        controls.append(self.duration_label)

        self.volume_btn = Gtk.MenuButton()
        self.volume_icon = Gtk.Image.new_from_icon_name("audio-volume-high-symbolic")
        self.volume_icon.set_pixel_size(17)
        self.volume_btn.set_child(self.volume_icon)
        self.volume_btn.add_css_class("ghost")
        self.volume_btn.set_tooltip_text(self.tr("Volume (Up/Down, M mute)"))
        self.volume_btn.set_popover(self._build_volume_popover())
        controls.append(self.volume_btn)

        full = self._mini_button(
            "view-fullscreen-symbolic", self.tr("Fullscreen (F)"),
            self.toggle_fullscreen)
        controls.append(full)

        overlay.add_overlay(controls)
        return overlay

    def _mini_button(self, icon: str, tooltip: str, callback) -> Gtk.Button:
        button = Gtk.Button()
        image = Gtk.Image.new_from_icon_name(icon)
        image.set_pixel_size(17)
        button.set_child(image)
        button.add_css_class("ghost")
        button.set_tooltip_text(tooltip)
        button.connect("clicked", lambda _b: callback())
        return button

    def _build_volume_popover(self) -> Gtk.Popover:
        popover = Gtk.Popover()
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        box.set_margin_top(8)
        box.set_margin_bottom(8)
        box.set_margin_start(10)
        box.set_margin_end(10)
        title = Gtk.Label(label=self.tr("Volume"), xalign=0)
        title.add_css_class("section-title")
        box.append(title)
        self.volume_scale = Gtk.Scale.new_with_range(
            Gtk.Orientation.HORIZONTAL, 0.0, 1.0, 0.02)
        self.volume_scale.set_value(self.volume)
        self.volume_scale.set_draw_value(True)
        self.volume_scale.set_value_pos(Gtk.PositionType.RIGHT)
        self.volume_scale.connect("value-changed", self._on_volume_changed)
        box.append(self.volume_scale)
        self.mute_btn = Gtk.Button(label=self.tr("Mute"))
        self.mute_btn.add_css_class("ghost")
        self.mute_btn.connect("clicked", lambda _b: self.toggle_mute())
        box.append(self.mute_btn)
        popover.set_child(box)
        return popover

    def _build_speed_popover(self) -> Gtk.Popover:
        popover = Gtk.Popover()
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        box.add_css_class("popover-list")
        group = None
        for rate in PLAYBACK_RATES:
            check = Gtk.CheckButton(label=f"{rate:g}x")
            if group is None:
                group = check
            else:
                check.set_group(group)
            check.set_active(abs(self.rate - rate) < 0.01)

            def on_toggled(button, value=rate):
                if button.get_active():
                    self.set_rate(value)

            check.connect("toggled", on_toggled)
            box.append(check)
        popover.set_child(box)
        return popover

    def _build_eq_popover(self) -> Gtk.Popover:
        popover = Gtk.Popover()
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        box.set_margin_top(10)
        box.set_margin_bottom(10)
        box.set_margin_start(12)
        box.set_margin_end(12)
        title = Gtk.Label(label=self.tr("Equalizer"), xalign=0)
        title.add_css_class("section-title")
        box.append(title)
        self.eq_scales = []
        labels = [self.tr("Bass"), self.tr("Mid"), self.tr("Treble")]
        for index, label_text in enumerate(labels):
            row = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            head = Gtk.Label(label=label_text, xalign=0)
            head.add_css_class("dim-label")
            row.append(head)
            scale = Gtk.Scale.new_with_range(
                Gtk.Orientation.HORIZONTAL, -24.0, 12.0, 0.5)
            scale.set_value(self.eq[index])
            scale.set_draw_value(True)
            scale.set_size_request(240, -1)
            scale.connect("value-changed", lambda s, i=index: self._on_eq_changed(i, s))
            row.append(scale)
            box.append(row)
            self.eq_scales.append(scale)
        reset = Gtk.Button(label=self.tr("Reset EQ"))
        reset.add_css_class("ghost")
        reset.connect("clicked", lambda _b: self._reset_eq())
        box.append(reset)
        popover.set_child(box)
        if not PlaybinBackend.supports_effects:
            # Updated after backend construction in _init_backend too.
            pass
        return popover

    def _build_playlist(self) -> Gtk.Widget:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        box.add_css_class("card")
        box.set_margin_start(4)

        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        title = Gtk.Label(label=self.tr("Playlist"), xalign=0)
        title.add_css_class("h1")
        header.append(title)
        self.playlist_count = Gtk.Label(label="0")
        self.playlist_count.add_css_class("count-badge")
        header.append(self.playlist_count)
        spacer = Gtk.Box()
        spacer.set_hexpand(True)
        header.append(spacer)
        add_btn = self._mini_button("list-add-symbolic",
                                    self.tr("Add media files"), self.open_files_dialog)
        header.append(add_btn)
        clear_btn = self._mini_button("list-remove-symbolic",
                                      self.tr("Clear playlist"), self.clear_playlist)
        header.append(clear_btn)
        box.append(header)

        self.playlist_scroll = Gtk.ScrolledWindow()
        self.playlist_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self.playlist_list = Gtk.ListBox()
        self.playlist_list.set_selection_mode(Gtk.SelectionMode.SINGLE)
        self.playlist_list.connect("row-activated", self._on_playlist_activated)
        self.playlist_scroll.set_child(self.playlist_list)
        box.append(self.playlist_scroll)

        self.playlist_empty = Gtk.Label(
            label=self.tr("No tracks yet. Open files or add a folder."))
        self.playlist_empty.add_css_class("dim-label")
        self.playlist_empty.set_wrap(True)
        self.playlist_empty.set_margin_top(20)
        self.playlist_empty.set_margin_bottom(20)
        box.append(self.playlist_empty)
        return box

    # ---- backend selection ----------------------------------------------- #

    def _init_backend(self) -> None:
        if Gst.ElementFactory.find("gtk4paintablesink") is not None:
            try:
                self.backend = PlaybinBackend(self)
                self.using_custom_sink = (
                    self.backend.video_sink is not None)
                self.video_stack.set_visible_child_name("picture")
                self._set_status(self.tr("Using the GStreamer playback engine."))
                return
            except Exception as exc:  # any sink/filter construction failure -> fallback
                self.backend = None
                self.using_custom_sink = False
                self._set_status(str(exc))
        # Fallback: Gtk.Video (no speed / EQ).
        self.backend = GtkVideoBackend(self, self.video)
        self.using_custom_sink = False
        self.video_stack.set_visible_child_name("video")
        tooltip = self.tr("Install gst-plugin-gtk4 for playback speed and equalizer")
        self.speed_btn.set_sensitive(False)
        self.speed_btn.set_tooltip_text(tooltip)
        self.eq_btn.set_sensitive(False)
        self.eq_btn.set_tooltip_text(tooltip)
        self._set_status(tooltip)

    def set_video_paintable(self, paintable) -> None:
        try:
            self.picture.set_paintable(paintable)
        except GLib.Error:
            pass

    # ---- keys ------------------------------------------------------------- #

    def _bind_keys(self) -> None:
        bindings = [
            ("space", self._key_toggle),
            ("Left", self._key_seek_back),
            ("Right", self._key_seek_forward),
            ("Up", self._key_volume_up),
            ("Down", self._key_volume_down),
            ("n", self.next_track),
            ("p", self.prev_track),
            ("m", self.toggle_mute),
            ("f", self.toggle_fullscreen),
            ("<Ctrl>o", self.open_files_dialog),
            ("Escape", self._key_escape),
        ]
        bind_keys(self.win, bindings)

    def _key_toggle(self) -> None:
        focus = self.win.get_focus()
        if isinstance(focus, (Gtk.Button, Gtk.Editable)):
            return
        self.toggle_playback()

    def _key_seek_back(self) -> None:
        if isinstance(self.win.get_focus(), Gtk.Scale):
            return
        self.seek_by(-5)

    def _key_seek_forward(self) -> None:
        if isinstance(self.win.get_focus(), Gtk.Scale):
            return
        self.seek_by(5)

    def _key_volume_up(self) -> None:
        if isinstance(self.win.get_focus(), Gtk.Scale):
            return
        self.set_volume(self.volume + 0.05)

    def _key_volume_down(self) -> None:
        if isinstance(self.win.get_focus(), Gtk.Scale):
            return
        self.set_volume(self.volume - 0.05)

    def _key_escape(self) -> None:
        if self.win.is_fullscreen():
            self.win.unfullscreen()

    # ---- playlist management --------------------------------------------- #

    def _set_status(self, text: str) -> None:
        if hasattr(self, "status_label"):
            self.status_label.set_text(text)

    def _persist_playlist(self) -> None:
        self.settings["playlist"] = [str(p) for p in self.items]
        self.settings["volume"] = self.volume
        self.settings["muted"] = self.muted
        self.settings["rate"] = self.rate
        self.settings["loop_mode"] = self.loop_mode
        self.settings["shuffle"] = self.shuffle
        self.settings["eq"] = self.eq
        save_app_settings("media", self.settings)

    def add_files(self, paths: list[Path], play_first: bool = True) -> None:
        added = 0
        for path in paths:
            try:
                if path.is_file() and path not in self.items:
                    self.items.append(path)
                    added += 1
            except OSError:
                continue
        if added:
            if self.index < 0:
                self.index = 0
            self._rebuild_playlist()
            self._persist_playlist()
            if play_first and paths:
                first = next((p for p in paths if p in self.items), None)
                if first is not None:
                    self.index = self.items.index(first)
                    self.load_current()
            self._set_status(self.tr("Added {n} media file(s).").format(n=added))
        else:
            self._set_status(self.tr("No new media files were added."))

    def add_folder(self, folder: Path) -> None:
        def work():
            found = []
            try:
                for child in sorted(folder.iterdir(),
                                    key=lambda p: p.name.casefold()):
                    if child.is_file() and child.suffix.lower() in MEDIA_EXTS:
                        found.append(child)
            except OSError as exc:
                GLib.idle_add(lambda: self._set_status(str(exc)))
                return []
            return found

        def done(result, _error):
            if result:
                self.add_files(result, play_first=False)
            else:
                self._set_status(self.tr("No supported media files in that folder."))

        def runner():
            found = work()
            GLib.idle_add(lambda: (done(found, None), False)[1])

        run_daemon_thread(runner)

    def clear_playlist(self) -> None:
        if self.backend is not None:
            self.backend.stop()
        self.items.clear()
        self.index = -1
        self.row_duration.clear()
        self._rebuild_playlist()
        self._persist_playlist()
        self.title_label.set_text(self.tr("No track loaded"))
        self._set_status(self.tr("Playlist cleared."))

    def remove_at_index(self, index: int) -> None:
        if not (0 <= index < len(self.items)):
            return
        removed_current = index == self.index
        self.items.pop(index)
        if index < self.index:
            self.index -= 1
        elif removed_current:
            self.index = min(index, len(self.items) - 1)
        self._rebuild_playlist()
        self._persist_playlist()
        if removed_current:
            if 0 <= self.index < len(self.items):
                self.load_current()
            else:
                if self.backend is not None:
                    self.backend.stop()
                self.title_label.set_text(self.tr("No track loaded"))
                self._set_play_icon(False)

    def _rebuild_playlist(self) -> None:
        while self.playlist_list.get_first_child() is not None:
            self.playlist_list.remove(self.playlist_list.get_first_child())
        self.row_duration.clear()
        for index, path in enumerate(self.items):
            row = Gtk.ListBoxRow()
            row.index = index  # type: ignore[attr-defined]
            box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            box.set_margin_top(3)
            box.set_margin_bottom(3)
            note = Gtk.Image.new_from_icon_name("audio-x-generic-symbolic")
            note.set_pixel_size(16)
            box.append(note)
            text_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
            text_box.set_hexpand(True)
            title = Gtk.Label(label=path.stem, xalign=0)
            title.add_css_class("row-title")
            title.set_ellipsize(3)
            text_box.append(title)
            duration = Gtk.Label(label="--:--", xalign=0)
            duration.add_css_class("row-sub")
            text_box.append(duration)
            self.row_duration[str(path)] = duration
            box.append(text_box)
            remove = self._mini_button(
                "list-remove-symbolic", self.tr("Remove from playlist"),
                lambda _b, i=index: self.remove_at_index(i))
            box.append(remove)
            row.set_child(box)
            self.playlist_list.append(row)
        self.playlist_count.set_text(str(len(self.items)))
        self.playlist_empty.set_visible(not self.items)
        if 0 <= self.index < len(self.items):
            row = self.playlist_list.get_row_at_index(self.index)
            if row is not None:
                self.playlist_list.select_row(row)

    def _on_playlist_activated(self, _listbox, row: Gtk.ListBoxRow) -> None:
        index = getattr(row, "index", None)
        if index is not None:
            self.index = index
            self.load_current()

    def toggle_playlist(self) -> None:
        reveal = not self.playlist_revealer.get_reveal_child()
        self.playlist_revealer.set_reveal_child(reveal)
        if reveal:
            self.playlist_toggle_btn.add_css_class("active")
        else:
            self.playlist_toggle_btn.remove_css_class("active")

    # ---- file dialogs ----------------------------------------------------- #

    def _media_filter(self) -> Gtk.FileFilter:
        filt = Gtk.FileFilter()
        filt.set_name(self.tr("Audio and video"))
        filt.add_mime_type("audio/*")
        filt.add_mime_type("video/*")
        for ext in sorted(MEDIA_EXTS):
            filt.add_pattern(f"*{ext}")
        return filt

    def open_files_dialog(self) -> None:
        dialog = Gtk.FileDialog()
        dialog.set_title(self.tr("Open media files"))
        dialog.set_default_filter(self._media_filter())
        dialog.open_multiple(self.win, None, self._on_files_chosen)

    def _on_files_chosen(self, dialog, result) -> None:
        try:
            files = dialog.open_multiple_finish(result)
        except GLib.Error:
            return
        paths = []
        if files is not None:
            for gio_file in files:
                path_text = gio_file.get_path()
                if path_text:
                    paths.append(Path(path_text))
        if paths:
            self.add_files(paths)

    def add_folder_dialog(self) -> None:
        dialog = Gtk.FileDialog()
        dialog.set_title(self.tr("Add media folder"))

        def on_folder(dlg, result):
            try:
                gio_file = dlg.select_folder_finish(result)
            except GLib.Error:
                return
            if gio_file is not None and gio_file.get_path():
                self.add_folder(Path(gio_file.get_path()))

        dialog.select_folder(self.win, None, on_folder)

    def subtitle_dialog(self) -> None:
        dialog = Gtk.FileDialog()
        dialog.set_title(self.tr("Select subtitles"))
        filt = Gtk.FileFilter()
        filt.set_name(self.tr("Subtitles"))
        for pattern in ("*.srt", "*.ass", "*.vtt"):
            filt.add_pattern(pattern)
        dialog.set_default_filter(filt)
        last_dir = self.settings.get("subtitle_dir", "")
        if last_dir and Path(last_dir).is_dir():
            dialog.set_initial_folder(Gio.File.new_for_path(last_dir))

        def on_chosen(dlg, result):
            try:
                gio_file = dlg.open_finish(result)
            except GLib.Error:
                return
            if gio_file is None or not gio_file.get_path():
                return
            path = Path(gio_file.get_path())
            self.settings["subtitle_dir"] = str(path.parent)
            self._persist_playlist()
            if self.backend is not None:
                self.backend.set_subtitle(str(path))
            self._set_status(self.tr("Subtitles: {}").format(path.name))

        dialog.open(self.win, None, on_chosen)

    # ---- playback control ------------------------------------------------- #

    def load_current(self, autoplay: bool = True) -> None:
        if not (0 <= self.index < len(self.items)) or self.backend is None:
            return
        path = self.items[self.index]
        self.title_label.set_text(path.name)
        self.title_label.set_tooltip_text(str(path))
        uri = path.as_uri()
        self.backend.set_eq(*self.eq)
        self.backend.load(uri, autoplay=autoplay)
        if autoplay:
            self._set_play_icon(True)
        else:
            self._set_play_icon(False)
        self._highlight_current_row()

    def _highlight_current_row(self) -> None:
        if 0 <= self.index < len(self.items):
            row = self.playlist_list.get_row_at_index(self.index)
            if row is not None:
                self.playlist_list.select_row(row)

    def toggle_playback(self) -> None:
        if self.backend is None:
            return
        if not self.items:
            self.open_files_dialog()
            return
        if self.index < 0:
            self.index = 0
            self.load_current()
            return
        playing = self.backend.toggle()
        self._set_play_icon(playing)

    def _set_play_icon(self, playing: bool) -> None:
        icon = ("media-playback-pause-symbolic" if playing
                else "media-playback-start-symbolic")
        self.play_icon.set_from_icon_name(icon)

    def seek_by(self, delta: float) -> None:
        if self.backend is None or self.index < 0:
            return
        target = self.backend.position() + delta
        self.backend.seek_seconds(max(0, target))

    def _on_seek_changed(self, scale) -> None:
        if self._syncing_scale or self.backend is None:
            return
        self.backend.seek_seconds(scale.get_value())

    def next_track(self) -> None:
        if not self.items:
            return
        if self.shuffle and len(self.items) > 1:
            import random
            candidate = self.index
            while candidate == self.index:
                candidate = random.randrange(len(self.items))
            self.index = candidate
        else:
            self.index = (self.index + 1) % len(self.items)
        self.load_current()

    def prev_track(self) -> None:
        if not self.items:
            return
        if self.backend is not None and self.backend.position() > 3.0:
            self.backend.seek_seconds(0)
            return
        self.index = (self.index - 1) % len(self.items)
        self.load_current()

    def on_track_eos(self) -> None:
        if self.loop_mode == "one":
            if self.backend is not None:
                self.backend.seek_seconds(0)
                self.backend.play()
            self._set_play_icon(True)
            return
        if self.shuffle and len(self.items) > 1:
            import random
            candidate = self.index
            while candidate == self.index:
                candidate = random.randrange(len(self.items))
            self.index = candidate
            self.load_current()
            return
        if self.index + 1 < len(self.items):
            self.index += 1
            self.load_current()
        elif self.loop_mode == "all":
            self.index = 0
            self.load_current()
        else:
            self._set_play_icon(False)
            if self.backend is not None:
                self._syncing_scale = True
                self.seek_scale.set_value(0)
                self._syncing_scale = False
                self.current_time.set_text("0:00")

    def on_backend_error(self, message: str) -> None:
        self._set_status(self.tr("Playback error: {}").format(message))
        self._set_play_icon(False)

    # ---- volume / rate / eq / loop ---------------------------------------- #

    def set_volume(self, value: float) -> None:
        self.volume = max(0.0, min(1.0, value))
        self.muted = False
        if hasattr(self, "volume_scale"):
            self._syncing_scale = True
            self.volume_scale.set_value(self.volume)
            self._syncing_scale = False
        if self.backend is not None:
            self.backend.set_volume(self.volume)
            self.backend.set_muted(False)
        self._update_volume_icon()
        self._persist_playlist()

    def _on_volume_changed(self, scale) -> None:
        if self._syncing_scale:
            return
        self.set_volume(scale.get_value())

    def toggle_mute(self) -> None:
        self.muted = not self.muted
        if self.backend is not None:
            self.backend.set_muted(self.muted)
        self._update_volume_icon()
        self._persist_playlist()

    def _update_volume_icon(self) -> None:
        if not hasattr(self, "volume_icon"):
            return
        if self.muted or self.volume <= 0.01:
            name = "audio-volume-muted-symbolic"
        elif self.volume < 0.4:
            name = "audio-volume-low-symbolic"
        else:
            name = "audio-volume-high-symbolic"
        self.volume_icon.set_from_icon_name(name)

    def set_rate(self, rate: float) -> None:
        self.rate = float(rate)
        self.speed_label.set_text(f"{self.rate:g}x")
        if self.backend is not None and self.backend.supports_effects:
            self.backend.set_rate(self.rate)
        self._persist_playlist()

    def _on_eq_changed(self, index: int, scale) -> None:
        self.eq[index] = float(scale.get_value())
        if self.backend is not None and self.backend.supports_effects:
            self.backend.set_eq(*self.eq)
        self._persist_playlist()

    def _reset_eq(self) -> None:
        self.eq = [0.0, 0.0, 0.0]
        for scale in getattr(self, "eq_scales", []):
            scale.set_value(0.0)
        if self.backend is not None and self.backend.supports_effects:
            self.backend.set_eq(0.0, 0.0, 0.0)
        self._persist_playlist()

    def cycle_loop_mode(self) -> None:
        order = {"off": "all", "all": "one", "one": "off"}
        self.loop_mode = order[self.loop_mode]
        self._update_loop_button()
        self._persist_playlist()

    def _update_loop_button(self) -> None:
        labels = {"off": self.tr("Off"), "all": self.tr("All"), "one": self.tr("One")}
        self.loop_mode_label.set_text(labels[self.loop_mode])
        if self.loop_mode == "off":
            self.loop_btn.remove_css_class("active")
        else:
            self.loop_btn.add_css_class("active")
        self.loop_btn.set_tooltip_text(
            self.tr("Loop mode: {} (click to cycle)").format(labels[self.loop_mode]))

    def toggle_shuffle(self) -> None:
        self.shuffle = not self.shuffle
        self._update_shuffle_button()
        self._persist_playlist()

    def _update_shuffle_button(self) -> None:
        if self.shuffle:
            self.shuffle_btn.add_css_class("active")
        else:
            self.shuffle_btn.remove_css_class("active")
        self.shuffle_btn.set_tooltip_text(
            self.tr("Shuffle: {}").format(
                self.tr("On") if self.shuffle else self.tr("Off")))

    # ---- fullscreen / poll / help ----------------------------------------- #

    def toggle_fullscreen(self) -> None:
        if self.win.is_fullscreen():
            self.win.unfullscreen()
        else:
            self.win.fullscreen()

    def _poll(self) -> bool:
        if self.backend is None or not self.items or self.index < 0:
            return True
        try:
            position = self.backend.position()
            duration = self.backend.duration()
        except GLib.Error:
            return True
        if duration > 0 and abs(self.seek_scale.get_upper() - duration) > 1.0:
            self.seek_scale.set_range(0.0, duration)
        if not self._syncing_scale:
            self._syncing_scale = True
            self.seek_scale.set_value(position)
            self._syncing_scale = False
        self.current_time.set_text(fmt_clock(position))
        self.duration_label.set_text(fmt_clock(duration))
        if 0 <= self.index < len(self.items):
            label = self.row_duration.get(str(self.items[self.index]))
            if label is not None and duration > 1:
                label.set_text(fmt_clock(duration))
        return True

    def show_help(self) -> None:
        tr = self.tr
        groups = [
            (tr("Playback"), [
                ("Space", tr("Play / pause")),
                ("Left / Right", tr("Seek backward / forward 5 seconds")),
                ("Up / Down", tr("Volume up / down")),
                ("N / P", tr("Next / previous track")),
                ("M", tr("Mute / unmute")),
                ("F", tr("Toggle fullscreen")),
                ("Escape", tr("Exit fullscreen")),
                ("Ctrl+O", tr("Open media files")),
            ]),
            (tr("Playlist"), [
                (tr("Double-click / Enter"), tr("Play the selected track")),
                (tr("Shuffle button"), tr("Random next track")),
                (tr("Loop button"), tr("Cycle Off / All / One")),
            ]),
            (tr("Effects"), [
                (tr("Speed menu"), tr("0.5x to 2.0x playback rate")),
                (tr("EQ button"), tr("3-band equalizer")),
                (tr("Subtitles button"), tr("Load .srt / .ass / .vtt files")),
            ]),
        ]
        shortcuts_window(self.win, tr("Media Player Shortcuts"), groups)

    def _on_close(self, _win) -> bool:
        if self._poll_id:
            GLib.source_remove(self._poll_id)
            self._poll_id = 0
        self._persist_playlist()
        if self.backend is not None:
            self.backend.stop()
        return False


def build_media(win: Gtk.ApplicationWindow, _app) -> None:
    _ = get_i18n().tr
    win.set_default_size(1020, 640)
    MediaPlayerApp(win, _)


# =========================================================================== #
# APP 4 — SCREENSHOT
# =========================================================================== #

SHOT_DEFAULTS = {
    "delay": 0,
    "format": "png",
    "cursor": True,
    "copy": True,
    "preview": True,
    "save_dir": str(PICTURES),
}


class ScreenshotApp:
    """Compositor/grim screenshot capture with conversion and history."""

    HISTORY_LIMIT = 10

    def __init__(self, win: Gtk.ApplicationWindow, tr):
        self.win = win
        self.tr = tr
        self.settings = load_app_settings("shot", SHOT_DEFAULTS)
        for key, value in SHOT_DEFAULTS.items():
            self.settings.setdefault(key, value)
        self.mode = "full"
        self.save_dir = self._ensure_save_dir(Path(str(self.settings.get("save_dir"))))
        self.history: list[Path] = []
        self.latest: Path | None = None
        self.busy = False
        self.count_id = 0
        self.countdown_left = 0
        self.poll_id = 0
        self.poll_tries = 0
        self.poll_before = 0.0

        self._build_ui()
        self._bind_keys()
        self._refresh_dir_label()
        win.connect("close-request", self._on_close)

    # ---- setup ------------------------------------------------------------ #

    def _ensure_save_dir(self, preferred: Path) -> Path:
        try:
            preferred.mkdir(parents=True, exist_ok=True)
            return preferred
        except OSError:
            try:
                PICTURES.mkdir(parents=True, exist_ok=True)
                self.settings["save_dir"] = str(PICTURES)
                save_app_settings("shot", self.settings)
                return PICTURES
            except OSError:
                return Path(GLib.get_tmp_dir())

    def _persist(self) -> None:
        self.settings["save_dir"] = str(self.save_dir)
        save_app_settings("shot", self.settings)

    def _build_ui(self) -> None:
        outer = Gtk.ScrolledWindow()
        outer.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=9)
        root.set_margin_top(14)
        root.set_margin_bottom(14)
        root.set_margin_start(16)
        root.set_margin_end(16)
        outer.set_child(root)
        self.win.set_child(outer)

        header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=9)
        icon = Gtk.Image.new_from_icon_name("camera-photo-symbolic")
        icon.set_pixel_size(24)
        header.append(icon)
        title = Gtk.Label(label=self.tr("Screenshot"), xalign=0)
        title.add_css_class("h1")
        header.append(title)
        root.append(header)

        # ---- Preview stack ----
        self.preview_stack = Gtk.Stack()
        self.preview_stack.set_size_request(-1, 214)
        self.preview_stack.add_named(self._build_preview_empty(), "empty")
        preview_frame = Gtk.Frame()
        preview_frame.add_css_class("view")
        self.preview_picture = Gtk.Picture()
        self.preview_picture.set_content_fit(Gtk.ContentFit.CONTAIN)
        self.preview_picture.set_vexpand(True)
        preview_frame.set_child(self.preview_picture)
        self.preview_stack.add_named(preview_frame, "image")
        root.append(self.preview_stack)

        # ---- Mode ----
        mode_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        mode_label = Gtk.Label(label=self.tr("Capture"), xalign=0)
        mode_label.add_css_class("section-title")
        mode_label.set_width_chars(9)
        mode_row.append(mode_label)
        mode_seg, self.mode_set_active = segmented(
            [("full", self.tr("Full Screen")), ("region", self.tr("Region"))],
            self.mode, self._on_mode_picked)
        mode_row.append(mode_seg)
        root.append(mode_row)

        # ---- Delay ----
        delay_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        delay_label = Gtk.Label(label=self.tr("Delay"), xalign=0)
        delay_label.add_css_class("section-title")
        delay_label.set_width_chars(9)
        delay_row.append(delay_label)
        current_delay = str(int(self.settings.get("delay", 0)))
        delay_seg, self.delay_set_active = segmented(
            [("0", "0s"), ("3", "3s"), ("5", "5s"), ("10", "10s")],
            current_delay if current_delay in ("0", "3", "5", "10") else "0",
            self._on_delay_picked)
        delay_row.append(delay_seg)
        self.countdown_label = Gtk.Label()
        self.countdown_label.add_css_class("warn")
        delay_row.append(self.countdown_label)
        self.cancel_count_btn = Gtk.Button(label=self.tr("Cancel"))
        self.cancel_count_btn.add_css_class("danger")
        self.cancel_count_btn.set_visible(False)
        self.cancel_count_btn.connect("clicked", lambda _b: self.cancel_countdown())
        delay_row.append(self.cancel_count_btn)
        root.append(delay_row)

        # ---- Format ----
        format_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        format_label = Gtk.Label(label=self.tr("Format"), xalign=0)
        format_label.add_css_class("section-title")
        format_label.set_width_chars(9)
        format_row.append(format_label)
        current_format = str(self.settings.get("format", "png"))
        format_seg, _format_set = segmented(
            [("png", "PNG"), ("jpeg", "JPEG"), ("webp", "WebP")],
            current_format if current_format in ("png", "jpeg", "webp") else "png",
            self._on_format_picked)
        format_row.append(format_seg)
        root.append(format_row)

        # ---- Switches ----
        options_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        options_card.add_css_class("card")
        cursor_row, self.cursor_switch = switch_row(
            self.tr("Include mouse pointer"),
            bool(self.settings.get("cursor", True)),
            lambda active: self._switch_changed("cursor", active),
            self.tr("Best effort with grim; the compositor capture may omit the cursor."))
        options_card.append(cursor_row)
        copy_row, self.copy_switch = switch_row(
            self.tr("Copy to clipboard after capture"),
            bool(self.settings.get("copy", True)),
            lambda active: self._switch_changed("copy", active))
        options_card.append(copy_row)
        preview_row, self.preview_switch = switch_row(
            self.tr("Show preview after capture"),
            bool(self.settings.get("preview", True)),
            lambda active: self._switch_changed("preview", active))
        options_card.append(preview_row)
        root.append(options_card)

        # ---- Save location ----
        location_card = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        location_card.add_css_class("card")
        folder_icon = Gtk.Image.new_from_icon_name("folder-download-symbolic")
        folder_icon.set_pixel_size(18)
        location_card.append(folder_icon)
        self.dir_label = Gtk.Label(xalign=0)
        self.dir_label.set_hexpand(True)
        self.dir_label.set_ellipsize(3)
        location_card.append(self.dir_label)
        change_btn = text_icon_button(self.tr("Change"), "folder-new-symbolic",
                                      self.tr("Choose save folder"))
        change_btn.connect("clicked", lambda _b: self.choose_folder())
        location_card.append(change_btn)
        root.append(location_card)

        # ---- Capture button + status ----
        action_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        self.capture_btn = text_icon_button(
            self.tr("Capture Screenshot"), "camera-photo-symbolic",
            self.tr("Capture now (or after the selected delay)"), "primary")
        self.capture_btn.set_hexpand(True)
        self.capture_btn.connect("clicked", lambda _b: self.start_capture())
        action_row.append(self.capture_btn)
        root.append(action_row)

        self.status_label = Gtk.Label(xalign=0)
        self.status_label.add_css_class("dim-label")
        self.status_label.set_wrap(True)
        root.append(self.status_label)

        # ---- History ----
        history_title = Gtk.Label(label=self.tr("History"), xalign=0)
        history_title.add_css_class("section-title")
        root.append(history_title)
        history_frame = Gtk.Frame()
        history_frame.add_css_class("view")
        history_frame.set_size_request(-1, 132)
        self.history_list = Gtk.ListBox()
        self.history_list.set_selection_mode(Gtk.SelectionMode.NONE)
        history_scroll = Gtk.ScrolledWindow()
        history_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        history_scroll.set_child(self.history_list)
        history_frame.set_child(history_scroll)
        root.append(history_frame)

        # ---- Footer buttons ----
        footer = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        open_folder = text_icon_button(
            self.tr("Open Screenshots Folder"), "folder-open-symbolic",
            self.tr("Open the save location in the file manager"))
        open_folder.connect("clicked", lambda _b: self.open_save_folder())
        footer.append(open_folder)
        copy_last = text_icon_button(
            self.tr("Copy Last"), "edit-copy-symbolic",
            self.tr("Copy the most recent screenshot to the clipboard"))
        copy_last.connect("clicked", lambda _b: self.copy_last())
        footer.append(copy_last)
        spacer = Gtk.Box()
        spacer.set_hexpand(True)
        footer.append(spacer)
        help_btn = self._icon_button("dialog-information-symbolic",
                                     self.tr("Keyboard shortcuts"), self.show_help)
        footer.append(help_btn)
        root.append(footer)

        self.preview_stack.set_visible_child_name("empty")

    def _build_preview_empty(self) -> Gtk.Widget:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        box.set_valign(Gtk.Align.CENTER)
        box.set_halign(Gtk.Align.CENTER)
        icon = Gtk.Image.new_from_icon_name("camera-photo-symbolic")
        icon.set_pixel_size(54)
        box.append(icon)
        label = Gtk.Label(label=self.tr("No screenshot yet"))
        label.add_css_class("muted")
        box.append(label)
        return box

    def _icon_button(self, icon: str, tooltip: str, callback) -> Gtk.Button:
        button = icon_button(icon, tooltip, "ghost")
        button.connect("clicked", lambda _b: callback())
        return button

    def _bind_keys(self) -> None:
        bind_keys(self.win, [
            ("Escape", self._escape),
            ("F1", self.show_help),
            ("<Ctrl><Shift>question", self.show_help),
        ])

    def _escape(self) -> None:
        if self.count_id:
            self.cancel_countdown()

    # ---- settings callbacks ---------------------------------------------- #

    def _on_mode_picked(self, mode: str) -> None:
        self.mode = mode
        self.mode_set_active(mode)

    def _on_delay_picked(self, value: str) -> None:
        self.settings["delay"] = int(value)
        self._persist()
        self.delay_set_active(value)

    def _on_format_picked(self, value: str) -> None:
        self.settings["format"] = value
        self._persist()

    def _switch_changed(self, key: str, active: bool) -> None:
        self.settings[key] = bool(active)
        self._persist()

    def _refresh_dir_label(self) -> None:
        self.dir_label.set_text(str(self.save_dir))

    def choose_folder(self) -> None:
        dialog = Gtk.FileDialog()
        dialog.set_title(self.tr("Choose Screenshots Folder"))
        try:
            dialog.set_initial_folder(Gio.File.new_for_path(str(self.save_dir)))
        except GLib.Error:
            pass

        def on_folder(dlg, result):
            try:
                gio_file = dlg.select_folder_finish(result)
            except GLib.Error:
                return
            if gio_file is None or not gio_file.get_path():
                return
            chosen = Path(gio_file.get_path())
            try:
                chosen.mkdir(parents=True, exist_ok=True)
            except OSError as exc:
                info_dialog(self.win, self.tr("Folder unavailable"), str(exc))
                return
            self.save_dir = chosen
            self._persist()
            self._refresh_dir_label()
            self.set_status(self.tr("Screenshots will be saved to {}").format(chosen))

        dialog.select_folder(self.win, None, on_folder)

    # ---- status / busy ---------------------------------------------------- #

    def set_status(self, text: str) -> None:
        self.status_label.set_text(text)

    def _set_busy(self, busy: bool, text: str = "") -> None:
        self.busy = busy
        self.capture_btn.set_sensitive(not busy)
        if text:
            self.set_status(text)

    # ---- countdown -------------------------------------------------------- #

    def start_capture(self) -> None:
        if self.busy or self.count_id:
            return
        delay = int(self.settings.get("delay", 0))
        if delay > 0:
            self.countdown_left = delay
            self.countdown_label.set_text(
                self.tr("Capturing in {n}...").format(n=delay))
            self.cancel_count_btn.set_visible(True)
            self.capture_btn.set_sensitive(False)
            self.count_id = GLib.timeout_add_seconds(1, self._countdown_tick)
        else:
            self.do_capture()

    def _countdown_tick(self) -> bool:
        self.countdown_left -= 1
        if self.countdown_left > 0:
            self.countdown_label.set_text(
                self.tr("Capturing in {n}...").format(n=self.countdown_left))
            return True
        self.count_id = 0
        self.countdown_label.set_text("")
        self.cancel_count_btn.set_visible(False)
        self.capture_btn.set_sensitive(True)
        self.do_capture()
        return False

    def cancel_countdown(self) -> None:
        if self.count_id:
            GLib.source_remove(self.count_id)
            self.count_id = 0
        self.countdown_left = 0
        self.countdown_label.set_text(self.tr("Countdown cancelled."))
        self.cancel_count_btn.set_visible(False)
        self.capture_btn.set_sensitive(True)

    # ---- capture dispatch ------------------------------------------------- #

    def do_capture(self) -> None:
        if self.busy:
            return
        self._set_busy(True, self.tr("Requesting screenshot..."))
        if self.mode == "region":
            self.capture_region()
        else:
            self.capture_full()

    def capture_full(self) -> None:
        self.poll_before = self._newest_zde_mtime()
        delivered = _ipc_screenshot()
        if delivered:
            self.poll_tries = 0
            self.poll_id = GLib.timeout_add(
                SCREENSHOT_POLL_MS, self._poll_compositor_file)
        else:
            self.set_status(self.tr("Compositor unavailable, trying grim..."))
            run_daemon_thread(self._grim_full_worker)

    def _newest_zde_mtime(self) -> float:
        newest = 0.0
        try:
            for path in PICTURES.glob("zde-*.png"):
                try:
                    newest = max(newest, path.stat().st_mtime)
                except OSError:
                    continue
        except OSError:
            pass
        return newest

    def _poll_compositor_file(self) -> bool:
        self.poll_tries += 1
        candidate = None
        try:
            for path in PICTURES.glob("zde-*.png"):
                try:
                    if path.stat().st_mtime > self.poll_before:
                        if candidate is None or path.stat().st_mtime > candidate.stat().st_mtime:
                            candidate = path
                except OSError:
                    continue
        except OSError:
            pass
        if candidate is not None:
            self.poll_id = 0
            self.set_status(self.tr("Compositor capture received, processing..."))
            self.post_capture(candidate)
            return False
        if self.poll_tries >= SCREENSHOT_POLL_TRIES:
            self.poll_id = 0
            self.set_status(self.tr("Timed out waiting for the compositor; trying grim..."))
            run_daemon_thread(self._grim_full_worker)
            return False
        return True

    def _temp_png(self, prefix: str = "mira-shot") -> Path:
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
        return Path(GLib.get_tmp_dir()) / f"{prefix}-{os.getpid()}-{stamp}.png"

    def _grim_full_worker(self) -> None:
        if shutil.which("grim") is None:
            GLib.idle_add(self._capture_unavailable_dialog)
            return
        target = self._temp_png("grim-full")
        command = ["grim"]
        if bool(self.settings.get("cursor", True)):
            command.append("-c")
        command.append(str(target))
        try:
            proc = subprocess.run(command, capture_output=True, text=True, timeout=12)
        except (OSError, subprocess.SubprocessError) as exc:
            GLib.idle_add(self._capture_failed_dialog, str(exc))
            return
        if proc.returncode == 0 and target.exists() and target.stat().st_size > 0:
            GLib.idle_add(self.post_capture, target)
        else:
            detail = proc.stderr.strip() or self.tr("grim did not produce an image.")
            GLib.idle_add(self._capture_failed_dialog, detail)

    def capture_region(self) -> None:
        if shutil.which("grim") is None or shutil.which("slurp") is None:
            self._set_busy(False)
            info_dialog(
                self.win, self.tr("Region capture unavailable"),
                self.tr("Region selection requires grim and slurp on a Wayland "
                        "session. Install both packages, or use Full Screen."))
            return

        def worker():
            target = self._temp_png("grim-region")
            try:
                selection = subprocess.run(
                    ["slurp"], capture_output=True, text=True, timeout=120)
                if selection.returncode != 0:
                    GLib.idle_add(self._region_cancelled)
                    return
                geometry = selection.stdout.strip()
                if not geometry:
                    GLib.idle_add(self._region_cancelled)
                    return
                command = ["grim", "-g", geometry]
                if bool(self.settings.get("cursor", True)):
                    command.append("-c")
                command.append(str(target))
                capture = subprocess.run(
                    command, capture_output=True, text=True, timeout=30)
                if capture.returncode == 0 and target.exists() and target.stat().st_size > 0:
                    GLib.idle_add(self.post_capture, target)
                else:
                    detail = capture.stderr.strip() or self.tr("grim capture failed.")
                    GLib.idle_add(self._capture_failed_dialog, detail)
            except (OSError, subprocess.SubprocessError) as exc:
                GLib.idle_add(self._capture_failed_dialog, str(exc))

        run_daemon_thread(worker)

    def _region_cancelled(self) -> bool:
        self._set_busy(False, self.tr("Region selection cancelled."))
        return False

    def _capture_unavailable_dialog(self) -> bool:
        self._set_busy(False)
        info_dialog(
            self.win, self.tr("Capture unavailable"),
            self.tr("Start the MiraOS/ZDE compositor for IPC capture, or install "
                    "grim (and slurp for regions) for Wayland screen capture."))
        return False

    def _capture_failed_dialog(self, detail: str) -> bool:
        self._set_busy(False)
        info_dialog(self.win, self.tr("Screenshot failed"), detail)
        return False

    # ---- post processing -------------------------------------------------- #

    def _destination_for(self) -> Path:
        ext = str(self.settings.get("format", "png")).lower()
        if ext == "jpeg":
            ext = "jpg"
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        base = f"MiraOS_{stamp}"
        candidate = self.save_dir / f"{base}.{ext}"
        counter = 1
        while candidate.exists():
            candidate = self.save_dir / f"{base}_{counter}.{ext}"
            counter += 1
        return candidate

    def post_capture(self, source) -> bool:
        """Idle entry point: convert the capture in a worker thread."""
        source = Path(source)

        def runner():
            try:
                destination, pixbuf = self._convert_capture(source)
                error = None
            except Exception as exc:  # surfaced in an info dialog on the UI thread
                destination, pixbuf, error = None, None, exc
            GLib.idle_add(self._post_capture_ui, destination, pixbuf, error)

        run_daemon_thread(runner)
        return False

    def _convert_capture(self, source: Path):
        """Copy/convert a captured image. Runs on a worker thread."""
        destination = self._destination_for()
        image_format = str(self.settings.get("format", "png")).lower()
        if image_format == "png":
            # Never rename compositor originals: copy them into the pattern.
            shutil.copy2(str(source), str(destination))
            pixbuf = GdkPixbuf.Pixbuf.new_from_file(str(destination))
        else:
            pixbuf = GdkPixbuf.Pixbuf.new_from_file(str(source))
            options_keys: list[str] = []
            options_values: list[str] = []
            if image_format in ("jpeg", "webp"):
                options_keys = ["quality"]
                options_values = ["90"]
            save_format = "jpeg" if image_format == "jpg" else image_format
            pixbuf.savev(str(destination), save_format,
                         options_keys, options_values)

        # Remove only our own temporary grim captures.
        tmp_root = str(Path(GLib.get_tmp_dir()))
        if str(source).startswith(tmp_root):
            try:
                source.unlink()
            except OSError:
                pass
        return destination, pixbuf

    def _post_capture_ui(self, destination, pixbuf, error) -> bool:
        if error is not None or destination is None:
            self._set_busy(False)
            info_dialog(self.win, self.tr("Could not save screenshot"),
                        str(error) if error else self.tr("Unknown error"))
            return False
        self.latest = destination
        if bool(self.settings.get("copy", True)) and pixbuf is not None:
            clipboard_set_pixbuf(pixbuf)
        if bool(self.settings.get("preview", True)):
            self._show_preview(pixbuf)

        if destination not in self.history:
            self.history.insert(0, destination)
            self.history = self.history[: self.HISTORY_LIMIT]
            self._rebuild_history()

        play_system_sound("screen-capture")
        self._set_busy(False, self.tr("Saved: {}").format(destination.name))
        return False

    def _show_preview(self, pixbuf: GdkPixbuf.Pixbuf | None) -> None:
        if pixbuf is None:
            return
        try:
            texture = Gdk.Texture.new_for_pixbuf(pixbuf)
            self.preview_picture.set_paintable(texture)
            self.preview_stack.set_visible_child_name("image")
        except GLib.Error:
            pass

    def _rebuild_history(self) -> None:
        while self.history_list.get_first_child() is not None:
            self.history_list.remove(self.history_list.get_first_child())
        for path in self.history:
            self.history_list.append(self._build_history_row(path))

    def _build_history_row(self, path: Path) -> Gtk.ListBoxRow:
        row = Gtk.ListBoxRow()
        box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=9)
        box.set_margin_top(4)
        box.set_margin_bottom(4)
        box.set_margin_start(6)
        box.set_margin_end(6)

        thumb = Gtk.Image.new_from_icon_name("image-x-generic-symbolic")
        thumb.set_pixel_size(44)
        box.append(thumb)
        self._load_history_thumb(thumb, path)

        text_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
        text_box.set_hexpand(True)
        name = Gtk.Label(label=path.name, xalign=0)
        name.add_css_class("row-title")
        name.set_ellipsize(3)
        text_box.append(name)
        try:
            stat = path.stat()
            sub_text = f"{fmt_size(stat.st_size)}  -  {fmt_date(stat.st_mtime)}"
        except OSError:
            sub_text = ""
        sub = Gtk.Label(label=sub_text, xalign=0)
        sub.add_css_class("row-sub")
        sub.set_ellipsize(3)
        text_box.append(sub)
        box.append(text_box)

        copy_btn = self._history_icon("edit-copy-symbolic",
                                      self.tr("Copy image"),
                                      lambda: self.copy_path_image(path))
        open_btn = self._history_icon("image-x-generic-symbolic",
                                      self.tr("Open image"),
                                      lambda: _xdg_open(path))
        folder_btn = self._history_icon("folder-open-symbolic",
                                        self.tr("Reveal in Files"),
                                        lambda: _xdg_open(path.parent))
        box.append(copy_btn)
        box.append(open_btn)
        box.append(folder_btn)
        row.set_child(box)
        return row

    def _load_history_thumb(self, image: Gtk.Image, path: Path) -> None:
        def worker():
            try:
                pix = GdkPixbuf.Pixbuf.new_from_file_at_scale(
                    str(path), 52, 52, True)
            except GLib.Error:
                pix = None

            def apply():
                if pix is not None:
                    image.set_from_pixbuf(pix)
                return False

            GLib.idle_add(apply)

        run_daemon_thread(worker)

    def _history_icon(self, icon: str, tooltip: str, callback) -> Gtk.Button:
        button = Gtk.Button()
        image = Gtk.Image.new_from_icon_name(icon)
        image.set_pixel_size(15)
        button.set_child(image)
        button.add_css_class("flat")
        button.set_tooltip_text(tooltip)
        button.connect("clicked", lambda _b: callback())
        return button

    # ---- footer actions --------------------------------------------------- #

    def open_save_folder(self) -> None:
        try:
            self.save_dir.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            info_dialog(self.win, self.tr("Cannot open folder"), str(exc))
            return
        _xdg_open(self.save_dir)

    def copy_last(self) -> None:
        path = self.latest
        if path is None and self.history:
            path = self.history[0]
        if path is None or not path.exists():
            self.set_status(self.tr("No screenshot to copy yet."))
            return
        self.copy_path_image(path)

    def copy_path_image(self, path: Path) -> None:
        try:
            pixbuf = GdkPixbuf.Pixbuf.new_from_file(str(path))
        except GLib.Error as exc:
            self.set_status(self.tr("Could not read image: {}").format(exc.message))
            return
        if clipboard_set_pixbuf(pixbuf):
            self.set_status(self.tr("Copied {} to the clipboard.").format(path.name))
        else:
            self.set_status(self.tr("Clipboard is unavailable."))

    def show_help(self) -> None:
        tr = self.tr
        groups = [
            (tr("Capture"), [
                (tr("Full Screen"), tr("Uses the ZDE compositor IPC, then grim fallback")),
                (tr("Region"), tr("Drag a region with slurp (grim + slurp required)")),
                (tr("Delay 0/3/5/10s"), tr("Countdown can be cancelled with Escape")),
            ]),
            (tr("After capture"), [
                (tr("PNG / JPEG / WebP"), tr("Converted copies; originals are preserved")),
                (tr("Copy switch"), tr("Places the image on the clipboard")),
                (tr("History rows"), tr("Copy, open or reveal the last 10 captures")),
            ]),
            (tr("Shortcuts"), [
                ("Escape", tr("Cancel an active countdown")),
                ("F1 / Ctrl+?", tr("Show this help")),
            ]),
        ]
        shortcuts_window(self.win, tr("Screenshot Shortcuts"), groups)

    def _on_close(self, _win) -> bool:
        if self.count_id:
            GLib.source_remove(self.count_id)
        if self.poll_id:
            GLib.source_remove(self.poll_id)
        return False


def build_shot(win: Gtk.ApplicationWindow, _app) -> None:
    _ = get_i18n().tr
    win.set_default_size(560, 620)
    ScreenshotApp(win, _)



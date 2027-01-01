"""zde-files, zde-viewer, zde-media, zde-shot."""

from __future__ import annotations

import json
import os
import shutil
import socket
import struct
import subprocess
from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("GdkPixbuf", "2.0")
from gi.repository import GdkPixbuf, GLib, Gtk  # noqa: E402

from .common import get_i18n, run_foot  # noqa: E402

PICTURES = Path.home() / "Pictures" / "Screenshots"
IMAGE_EXTS = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".svg"}


# --------------------------------- Files ------------------------------------ #
def build_files(win: Gtk.ApplicationWindow, _app) -> None:
    win.set_default_size(940, 600)
    state = {"cwd": Path.home(), "clip": None, "filter": ""}

    root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
    root.set_margin_top(12); root.set_margin_bottom(12)
    root.set_margin_start(12); root.set_margin_end(12)
    win.set_child(root)

    # ---- Toolbar ----
    toolbar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
    back = Gtk.Button(label="‹"); up = Gtk.Button(label="↑"); home = Gtk.Button(label="⌂")
    for b in (back, up, home):
        b.add_css_class("ghost"); toolbar.append(b)
    search = Gtk.SearchEntry(); search.set_placeholder_text("Filter current folder…")
    search.set_width_chars(18)
    toolbar.append(search)
    root.append(toolbar)

    # ---- Breadcrumbs ----
    crumb_scroll = Gtk.ScrolledWindow()
    crumb_scroll.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.NEVER)
    crumbs = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=2)
    crumb_scroll.set_child(crumbs)
    root.append(crumb_scroll)

    actions = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
    copy_b = Gtk.Button(label="Copy"); cut_b = Gtk.Button(label="Cut"); paste_b = Gtk.Button(label="Paste")
    extract_b = Gtk.Button(label="Extract")
    for b in (copy_b, cut_b, paste_b, extract_b):
        b.add_css_class("ghost"); actions.append(b)
    root.append(actions)

    # ---- Columns: places | list | preview ----
    body = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
    body.set_vexpand(True)
    root.append(body)

    places = Gtk.ListBox(); places.add_css_class("zde-app-list")
    places.set_size_request(150, -1)
    for label, path in (
        ("Home", Path.home()), ("Downloads", Path.home() / "Downloads"),
        ("Documents", Path.home() / "Documents"), ("Pictures", Path.home() / "Pictures"),
        ("Music", Path.home() / "Music"), ("Videos", Path.home() / "Videos"),
    ):
        if path.exists():
            row = Gtk.ListBoxRow(); row._zde_path = path  # type: ignore[attr-defined]
            row.set_child(Gtk.Label(label=label, xalign=0))
            places.append(row)
    pframe = Gtk.Frame(); pframe.set_child(places); pframe.add_css_class("card")
    body.append(pframe)

    store = Gtk.ListStore(str, str, str)
    view = Gtk.TreeView(model=store)
    for i, t in enumerate(("Name", "Type", "Path")):
        view.append_column(Gtk.TreeViewColumn(t, Gtk.CellRendererText(), text=i))
    scroll = Gtk.ScrolledWindow(); scroll.set_hexpand(True); scroll.set_vexpand(True)
    scroll.set_child(view)
    frame = Gtk.Frame(); frame.set_child(scroll); frame.add_css_class("card")
    body.append(frame)

    # Side preview
    preview = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
    preview.set_size_request(220, -1)
    pv_frame = Gtk.Frame(); pv_frame.add_css_class("card"); pv_frame.set_vexpand(True)
    pv_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
    pv_box.set_margin_top(8); pv_box.set_margin_bottom(8); pv_box.set_margin_start(8); pv_box.set_margin_end(8)
    pv_pic = Gtk.Picture(); pv_pic.set_vexpand(True); pv_pic.set_can_shrink(True)
    pv_info = Gtk.Label(xalign=0); pv_info.set_wrap(True); pv_info.add_css_class("muted")
    pv_box.append(pv_pic); pv_box.append(pv_info)
    pv_frame.set_child(pv_box)
    preview.append(pv_frame)
    body.append(preview)

    status = Gtk.Label(xalign=0); status.add_css_class("muted")
    root.append(status)

    def selected_path() -> Path | None:
        model, it = view.get_selection().get_selected()
        if it is None:
            return None
        return Path(model.get_value(it, 2))

    def render_crumbs():
        while crumbs.get_first_child():
            crumbs.remove(crumbs.get_first_child())
        p = state["cwd"]
        parts = [Path("/")] + list(p.parts[1:])
        acc = Path("/")
        for i, part in enumerate(parts):
            if i > 0:
                acc = acc / part
            target = acc
            label = "Root" if str(part) == "/" else str(part)
            b = Gtk.Button(label=label)
            b.add_css_class("zde-cc-link")
            b.connect("clicked", lambda _b, t=target: navigate(t))
            crumbs.append(b)

    def update_preview(path: Path | None):
        pv_pic.set_paintable(None)
        if path is None:
            pv_info.set_text("")
            return
        try:
            st = path.stat()
            meta = f"{path.name}\n{path.suffix or 'folder'}\n{st.st_size/1024:.1f} KB"
        except OSError:
            meta = path.name
        if path.suffix.lower() in IMAGE_EXTS and path.is_file():
            try:
                pix = GdkPixbuf.Pixbuf.new_from_file_at_scale(str(path), 200, 180, True)
                from gi.repository import Gdk
                pv_pic.set_paintable(Gdk.Texture.new_for_pixbuf(pix))
            except GLib.Error:
                pv_pic.set_paintable(None)
        pv_info.set_text(meta)

    def refresh():
        cwd: Path = state["cwd"]
        render_crumbs()
        store.clear()
        q = state["filter"].casefold()
        try:
            entries = sorted(cwd.iterdir(), key=lambda p: (not p.is_dir(), p.name.casefold()))
        except (OSError, PermissionError):
            entries = []
        for p in entries:
            if q and q not in p.name.casefold():
                continue
            kind = "Folder" if p.is_dir() else (p.suffix.lstrip(".").upper() or "File")
            store.append([p.name + ("/" if p.is_dir() else ""), kind, str(p)])
        status.set_text(f"{len(store)} items — {cwd}")

    def navigate(path: Path):
        try:
            if path.is_dir():
                state["cwd"] = path.resolve()
                refresh()
        except OSError:
            pass

    def activate(_tv, tree_path, _col):
        it = view.get_model().get_iter(tree_path)[1]
        path = Path(view.get_model().get_value(it, 2))
        if path.is_dir():
            navigate(path)
        else:
            subprocess.Popen(["xdg-open", str(path)], start_new_session=True,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    view.connect("row-activated", activate)
    view.get_selection().connect("changed", lambda _s: update_preview(selected_path()))
    places.connect("row-activated", lambda _lb, row: navigate(row._zde_path))
    up.connect("clicked", lambda _b: navigate(state["cwd"].parent))
    home.connect("clicked", lambda _b: navigate(Path.home()))
    back.connect("clicked", lambda _b: navigate(state["cwd"].parent))
    search.connect("search-changed", lambda e: (state.__setitem__("filter", e.get_text()), refresh()))

    def copy(op):
        p = selected_path()
        if p:
            state["clip"] = (op, [p])

    copy_b.connect("clicked", lambda _b: copy("copy"))
    cut_b.connect("clicked", lambda _b: copy("cut"))

    def paste(_b):
        clip = state["clip"]
        if not clip:
            return
        op, paths = clip
        dest = state["cwd"]
        for src in paths:
            target = dest / src.name
            try:
                if op == "copy":
                    if src.is_dir():
                        shutil.copytree(src, target, dirs_exist_ok=True)
                    else:
                        shutil.copy2(src, target)
                else:
                    shutil.move(str(src), str(target))
            except (OSError, shutil.Error) as e:
                status.set_text(f"Error: {e}")
        if op == "cut":
            state["clip"] = None
        refresh()

    paste_b.connect("clicked", paste)

    def extract(_b):
        p = selected_path()
        if not p:
            return
        out = p.with_suffix("") if p.suffix else p
        try:
            if p.suffix == ".zip":
                shutil.unpack_archive(str(p), str(out), "zip")
            elif p.suffix in (".tar", ".gz", ".tgz", ".xz", ".bz2"):
                shutil.unpack_archive(str(p), str(out))
            status.set_text(f"Extracted to {out}")
            refresh()
        except (OSError, shutil.ReadError) as e:
            status.set_text(f"Extract failed: {e}")

    extract_b.connect("clicked", extract)
    refresh()


def build_viewer(win: Gtk.ApplicationWindow, _app) -> None:
    win.set_default_size(900, 640)
    state = {"images": [], "index": 0, "zoom": 1.0, "pix": None}

    root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
    root.set_margin_top(10); root.set_margin_bottom(10)
    root.set_margin_start(10); root.set_margin_end(10)
    win.set_child(root)

    bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
    open_b = Gtk.Button(label="Open Image")
    prev_b = Gtk.Button(label="◀"); next_b = Gtk.Button(label="▶")
    zin = Gtk.Button(label="＋"); zout = Gtk.Button(label="－"); rot = Gtk.Button(label="↻")
    for b in (open_b, prev_b, next_b, zout, zin, rot):
        b.add_css_class("ghost"); bar.append(b)
    root.append(bar)

    pic = Gtk.Picture(); pic.set_can_shrink(False)
    scroll = Gtk.ScrolledWindow(); scroll.set_vexpand(True); scroll.set_hexpand(True)
    scroll.set_child(pic)
    frame = Gtk.Frame(); frame.set_child(scroll); frame.add_css_class("card")
    root.append(frame)
    info = Gtk.Label(xalign=0); info.add_css_class("muted"); root.append(info)

    def load_index():
        if not state["images"]:
            return
        path: Path = state["images"][state["index"]]
        try:
            pix = GdkPixbuf.Pixbuf.new_from_file(str(path))
        except GLib.Error:
            return
        state["pix"] = pix
        apply_view()
        info.set_text(f"{path.name}  ({pix.get_width()}×{pix.get_height()})")

    def apply_view():
        pix = state["pix"]
        if pix is None:
            return
        z = state["zoom"]
        w, h = max(1, int(pix.get_width() * z)), max(1, int(pix.get_height() * z))
        scaled = pix.scale_simple(w, h, GdkPixbuf.InterpType.BILINEAR)
        from gi.repository import Gdk
        pic.set_paintable(Gdk.Texture.new_for_pixbuf(scaled))
        pic.set_size_request(w, h)

    def open_folder(path: Path):
        folder = path if path.is_dir() else path.parent
        state["images"] = sorted(
            p for p in folder.iterdir() if p.suffix.lower() in IMAGE_EXTS
        )
        if not path.is_dir() and path in state["images"]:
            state["index"] = state["images"].index(path)
        else:
            state["index"] = 0
        state["zoom"] = 1.0
        load_index()

    def choose(_b):
        dlg = Gtk.FileDialog(); dlg.set_title("Choose an image")
        f = Gtk.FileFilter(); f.add_mime_type("image/*"); dlg.set_default_filter(f)
        dlg.open(win, None, on_file)

    def on_file(dialog, result):
        try:
            file = dialog.open_finish(result)
        except GLib.Error:
            return
        if file and file.get_path():
            open_folder(Path(file.get_path()))

    open_b.connect("clicked", choose)
    prev_b.connect("clicked", lambda _b: (state.__setitem__("index", (state["index"] - 1) % max(1, len(state["images"]))), load_index()))
    next_b.connect("clicked", lambda _b: (state.__setitem__("index", (state["index"] + 1) % max(1, len(state["images"]))), load_index()))
    zin.connect("clicked", lambda _b: (state.__setitem__("zoom", min(6.0, state["zoom"] * 1.2)), apply_view()))
    zout.connect("clicked", lambda _b: (state.__setitem__("zoom", max(0.1, state["zoom"] / 1.2)), apply_view()))

    def rotate(_b):
        if state["pix"] is not None:
            state["pix"] = state["pix"].rotate_simple(GdkPixbuf.PixbufRotation.CLOCKWISE)
            apply_view()

    rot.connect("clicked", rotate)

    # Open the Pictures folder if it exists.
    start = PICTURES if PICTURES.exists() else Path.home()
    imgs = [p for p in start.iterdir() if p.suffix.lower() in IMAGE_EXTS] if start.is_dir() else []
    if imgs:
        state["images"] = sorted(imgs)
        load_index()


# --------------------------------- Media ------------------------------------ #
def build_media(win: Gtk.ApplicationWindow, _app) -> None:
    win.set_default_size(760, 520)
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
    box.set_margin_top(14); box.set_margin_bottom(14)
    box.set_margin_start(14); box.set_margin_end(14)
    win.set_child(box)
    box.append(_title(" Media Player"))

    video = Gtk.Video()
    video.set_vexpand(True)
    frame = Gtk.Frame(); frame.set_child(video); frame.add_css_class("card")
    box.append(frame)
    controls = Gtk.MediaControls()
    controls.set_media_stream(video.get_media_stream())
    box.append(controls)

    def choose(_b):
        dlg = Gtk.FileDialog(); dlg.set_title("Choose an audio or video file")
        f = Gtk.FileFilter(); f.add_mime_type("audio/*"); f.add_mime_type("video/*")
        dlg.set_default_filter(f)
        dlg.open(win, None, on_file)

    def on_file(dialog, result):
        try:
            file = dialog.open_finish(result)
        except GLib.Error:
            return
        if file:
            video.set_file(file)
            video.play()

    b = Gtk.Button(label="Open Media File")
    b.add_css_class("primary"); b.connect("clicked", choose)
    box.append(b)
    hint = Gtk.Label(xalign=0); hint.add_css_class("muted")
    hint.set_text("Uses the GStreamer built into GTK4 — no background service after closing.")
    box.append(hint)


# ---------------------------------- Shot ------------------------------------ #
def _ipc_screenshot() -> bool:
    sock = os.environ.get("ZDE_IPC_SOCKET")
    path = Path(sock) if sock else Path(os.environ.get("XDG_RUNTIME_DIR", "/tmp")) / "zde" / "ipc.sock"
    try:
        s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        s.settimeout(2.0); s.connect(str(path))
        body = json.dumps({"cmd": "screenshot"}).encode()
        s.sendall(struct.pack("<IBBH", len(body), 1, 1, 0) + body)
        s.close()
        return True
    except OSError:
        return False


def build_shot(win: Gtk.ApplicationWindow, _app) -> None:
    win.set_default_size(460, 420)
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
    box.set_margin_top(20); box.set_margin_bottom(20)
    box.set_margin_start(20); box.set_margin_end(20)
    win.set_child(box)
    box.append(_title(" ZDE Screenshots"))

    status = Gtk.Label(label="Ready — saved to ~/Pictures/Screenshots")
    status.set_wrap(True); status.add_css_class("muted")
    box.append(status)

    timer = Gtk.SpinButton.new_with_range(0, 30, 1)
    timer.set_value(0)
    trow = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
    trow.append(Gtk.Label(label="Timer (seconds):")); trow.append(timer)
    box.append(trow)

    def do_full():
        ok = _ipc_screenshot()
        status.set_text("Screenshot command sent " if ok else "Could not connect to the compositor — start ZDE first.")

    def full(_b):
        delay = int(timer.get_value())
        if delay <= 0:
            do_full()
        else:
            status.set_text(f"In {delay} seconds…")
            GLib.timeout_add_seconds(delay, lambda: (do_full(), False)[1])

    b1 = Gtk.Button(label="Capture Full Screen")
    b1.add_css_class("primary"); b1.connect("clicked", full)
    box.append(b1)

    def region(_b):
        if shutil.which("grim") and shutil.which("slurp"):
            out = PICTURES / f"region-{os.getpid()}.png"
            PICTURES.mkdir(parents=True, exist_ok=True)
            run_foot(f"grim -g \"$(slurp)\" {out}")
        else:
            status.set_text("Region selection requires grim + slurp (Wayland). Install them from the repositories.")

    b2 = Gtk.Button(label="Selected Region (grim/slurp)")
    b2.add_css_class("ghost"); b2.connect("clicked", region)
    box.append(b2)

    def copy_last(_b):
        if not shutil.which("wl-copy"):
            status.set_text("wl-copy is not available (wl-clipboard).")
            return
        shots = sorted(PICTURES.glob("zde-*.png"), key=lambda p: p.stat().st_mtime) if PICTURES.exists() else []
        if not shots:
            status.set_text("No screenshots yet.")
            return
        with open(shots[-1], "rb") as f:
            subprocess.Popen(["wl-copy"], stdin=f)
        status.set_text("Latest screenshot copied to clipboard ")

    b3 = Gtk.Button(label="Copy Last Screenshot to Clipboard")
    b3.add_css_class("ghost"); b3.connect("clicked", copy_last)
    box.append(b3)

    b4 = Gtk.Button(label="Open Screenshots Folder")
    b4.add_css_class("ghost")
    b4.connect("clicked", lambda _b: subprocess.Popen(["xdg-open", str(PICTURES)],
              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
    box.append(b4)


def _title(text: str) -> Gtk.Label:
    lbl = Gtk.Label(label=get_i18n().tr(text.strip()))
    lbl.add_css_class("h1"); lbl.set_xalign(0)
    return lbl

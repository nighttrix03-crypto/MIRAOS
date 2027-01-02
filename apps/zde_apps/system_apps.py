"""zde-notes, zde-calc, zde-monitor, zde-drivers, zde-cleaner."""

from __future__ import annotations

import os
import shutil
import subprocess
import threading
from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import GLib, Gtk  # noqa: E402

from .common import blood_metrics, run_foot  # noqa: E402

ZDE_DATA = Path.home() / ".local/share/zde"


# --------------------------------- Notes ------------------------------------ #
def build_notes(win: Gtk.ApplicationWindow, _app) -> None:
    ZDE_DATA.mkdir(parents=True, exist_ok=True)
    note_file = ZDE_DATA / "notes.md"

    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
    box.set_margin_top(14); box.set_margin_bottom(14)
    box.set_margin_start(14); box.set_margin_end(14)
    win.set_child(box)

    head = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
    title = Gtk.Label(label=get_i18n().tr("Notes"))
    title.add_css_class("h1"); title.set_hexpand(True); title.set_xalign(0)
    status = Gtk.Label(label="Autosaved")
    status.add_css_class("muted")
    head.append(title); head.append(status)
    box.append(head)

    view = Gtk.TextView()
    view.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
    view.set_left_margin(10); view.set_right_margin(10)
    view.set_top_margin(8); view.set_bottom_margin(8)
    buf = view.get_buffer()
    buf.set_text(note_file.read_text("utf-8") if note_file.exists() else "# My Notes\n\n")
    scroll = Gtk.ScrolledWindow(); scroll.set_vexpand(True); scroll.set_child(view)
    frame = Gtk.Frame(); frame.set_child(scroll); frame.add_css_class("card")
    box.append(frame)

    timer = {"id": 0}

    def save_now(*_a):
        start, end = buf.get_bounds()
        text = buf.get_text(start, end, True)
        tmp = note_file.with_suffix(".md.tmp")
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, note_file)
        status.set_label("Saved ")
        return False

    def schedule(*_a):
        status.set_label("Saving…")
        if timer["id"]:
            GLib.source_remove(timer["id"])
        timer["id"] = GLib.timeout_add(700, save_now)

    buf.connect("changed", schedule)
    win.connect("close-request", lambda *_: save_now())


# --------------------------------- Calc ------------------------------------- #
def build_calc(win: Gtk.ApplicationWindow, _app) -> None:
    win.set_default_size(360, 560)
    outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
    outer.set_margin_top(16); outer.set_margin_bottom(16)
    outer.set_margin_start(16); outer.set_margin_end(16)
    win.set_child(outer)

    screen = Gtk.Label(label="0")
    screen.add_css_class("calc-screen")
    screen.set_xalign(1); screen.set_ellipsize(3)
    outer.append(screen)

    state = {"expr": ""}

    def render():
        screen.set_label(state["expr"] or "0")

    def press(value: str):
        if value == "C":
            state["expr"] = ""
        elif value == "⌫":
            state["expr"] = state["expr"][:-1]
        elif value == "=":
            state["expr"] = evaluate(state["expr"])
        else:
            state["expr"] += value
        render()

    grid = Gtk.Grid()
    grid.set_row_spacing(8); grid.set_column_spacing(8)
    outer.append(grid)
    keys = [
        ("C", "⌫", "(", ")", "/"),
        ("7", "8", "9", "*", "**"),
        ("4", "5", "6", "-", "%"),
        ("1", "2", "3", "+", None),
        ("0", ".", "=", None, None),
    ]
    for r, row in enumerate(keys):
        for c, key in enumerate(row):
            if key is None:
                continue
            btn = Gtk.Button(label=key)
            btn.add_css_class("calc-key")
            if key in ("/", "*", "-", "+", "%", "**"):
                btn.add_css_class("calc-op")
            if key == "=":
                btn.add_css_class("calc-eq")
            if key == "0":
                btn.set_hexpand(True)
            btn.connect("clicked", lambda _b, k=key: press(k))
            if key == "0":
                grid.attach(btn, c, r, 2, 1)
            elif key == "=":
                grid.attach(btn, c, r, 1, 2)
            else:
                grid.attach(btn, c, r, 1, 1)


def evaluate(expr: str) -> str:
    if not expr.strip():
        return "0"
    safe = expr.replace("×", "*").replace("÷", "/").replace("−", "-").replace("^", "**")
    allowed = set("0123456789+-*/%.() ")
    if any(ch not in allowed for ch in safe):
        return "Error"
    try:
        result = eval(safe, {"__builtins__": {}}, {})  # noqa: S307 - restricted characters
        if isinstance(result, float):
            if result.is_integer():
                return str(int(result))
            return f"{result:.8g}"
        return str(result)
    except Exception:
        return "Error"


# -------------------------------- Monitor ----------------------------------- #
def _cpu_times():
    with open("/proc/stat") as f:
        parts = f.readline().split()[1:]
    nums = list(map(int, parts))
    idle = nums[3] + (nums[4] if len(nums) > 4 else 0)
    total = sum(nums)
    return idle, total


def _mem():
    info = {}
    for line in Path("/proc/meminfo").read_text().splitlines():
        k, _, rest = line.partition(":")
        info[k] = int(rest.strip().split()[0])  # kB
    total = info.get("MemTotal", 0)
    avail = info.get("MemAvailable", info.get("MemFree", 0))
    return total, total - avail


def build_monitor(win: Gtk.ApplicationWindow, _app) -> None:
    win.set_default_size(680, 560)
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
    box.set_margin_top(14); box.set_margin_bottom(14)
    box.set_margin_start(14); box.set_margin_end(14)
    win.set_child(box)

    title = Gtk.Label(label=get_i18n().tr("System Monitor"))
    title.add_css_class("h1"); title.set_xalign(0)
    box.append(title)

    cards = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
    cpu_lbl = Gtk.Label(label="CPU\n—")
    ram_lbl = Gtk.Label(label="RAM\n—")
    zram_lbl = Gtk.Label(label="ZRAM\n—")
    temp_lbl = Gtk.Label(label="Temp\n—")
    for lbl in (cpu_lbl, ram_lbl, zram_lbl, temp_lbl):
        lbl.add_css_class("card"); lbl.set_hexpand(True)
        lbl.set_justify(Gtk.Justification.CENTER)
        cards.append(lbl)
    box.append(cards)

    # Colored bars + live graph (last 40 samples).
    meters = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
    cpu_bar = Gtk.ProgressBar(); cpu_bar.set_show_text(True); cpu_bar.set_text("CPU")
    ram_bar = Gtk.ProgressBar(); ram_bar.set_show_text(True); ram_bar.set_text("RAM")
    meters.append(cpu_bar); meters.append(ram_bar)
    box.append(meters)

    hist = {"cpu": [0.0] * 40, "ram": [0.0] * 40}
    graph = Gtk.DrawingArea()
    graph.set_content_height(96)
    graph.add_css_class("card")

    def draw_graph(_area, cr, w, h):
        cr.set_source_rgba(0, 0, 0, 0)
        cr.paint()
        pad = 8
        iw, ih = w - 2 * pad, h - 2 * pad
        cr.set_line_width(1)
        cr.set_source_rgba(1, 1, 1, 0.08)
        for g in range(5):
            y = pad + ih * g / 4
            cr.move_to(pad, y); cr.line_to(pad + iw, y); cr.stroke()

        def line(data, rgb):
            cr.set_source_rgb(*rgb)
            cr.set_line_width(2.2)
            for i, v in enumerate(data):
                x = pad + iw * i / (len(data) - 1)
                y = pad + ih * (1 - max(0.0, min(1.0, v)))
                if i == 0:
                    cr.move_to(x, y)
                else:
                    cr.line_to(x, y)
            cr.stroke()

        line(hist["cpu"], (0.537, 0.706, 0.980))   # #89b4fa
        line(hist["ram"], (0.651, 0.890, 0.631))   # #a6e3a1

    graph.set_draw_func(draw_graph)
    box.append(graph)

    row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
    h = Gtk.Label(label="Processes (top memory)")
    h.add_css_class("card-title"); h.set_hexpand(True); h.set_xalign(0)
    row.append(h)
    box.append(row)

    store = Gtk.ListStore(int, str, float)  # pid, name, rss_mb
    view = Gtk.TreeView(model=store)
    for i, name in enumerate(("PID", "Process", "RAM MiB")):
        rend = Gtk.CellRendererText()
        col = Gtk.TreeViewColumn(name, rend, text=i)
        view.append_column(col)
    scroll = Gtk.ScrolledWindow(); scroll.set_vexpand(True)
    scroll.set_child(view)
    frame = Gtk.Frame(); frame.set_child(scroll); frame.add_css_class("card")
    box.append(frame)

    kill_btn = Gtk.Button(label="End Selected Process")
    kill_btn.add_css_class("danger")
    box.append(kill_btn)

    prev = _cpu_times()

    def selected_pid():
        sel = view.get_selection()
        model, it = sel.get_selected()
        if it is None:
            return None
        return model.get_value(it, 0)

    def kill(_b):
        pid = selected_pid()
        if pid:
            try:
                os.kill(pid, 15)
            except OSError:
                pass

    kill_btn.connect("clicked", kill)

    def refresh():
        nonlocal prev
        idle, total = _cpu_times()
        d_idle, d_total = idle - prev[0], total - prev[1]
        prev = (idle, total)
        cpu = 100.0 * (1 - d_idle / d_total) if d_total else 0.0
        mt, mu = _mem()
        ram_frac = (mu / mt) if mt else 0.0
        cpu_lbl.set_label(f"CPU\n{cpu:4.1f}%")
        ram_lbl.set_label(f"Memory\n{mu/1024:.0f} / {mt/1024:.0f} MiB")
        cpu_bar.set_fraction(cpu / 100.0)
        cpu_bar.set_text(f"CPU {cpu:.0f}%")
        ram_bar.set_fraction(ram_frac)
        ram_bar.set_text(f"RAM {mu/1024:.0f}/{mt/1024:.0f} MiB")
        hist["cpu"] = (hist["cpu"] + [cpu / 100.0])[-40:]
        hist["ram"] = (hist["ram"] + [ram_frac])[-40:]
        graph.queue_draw()
        # ZRAM
        ztxt = "Off"
        try:
            sw = Path("/proc/swaps").read_text().splitlines()[1:]
            z = [ln for ln in sw if "zram" in ln]
            if z:
                ztxt = f"{len(z)} device(s)"
        except OSError:
            pass
        zram_lbl.set_label(f"ZRAM\n{ztxt}")

        procs = []
        for p in Path("/proc").iterdir():
            if not p.name.isdigit():
                continue
            try:
                status = (p / "status").read_text()
                name = next((l.split(":", 1)[1].strip() for l in status.splitlines()
                             if l.startswith("Name:")), p.name)
                rss_kb = next((int(l.split()[1]) for l in status.splitlines()
                               if l.startswith("VmRSS:")), 0)
                procs.append((int(p.name), name, rss_kb / 1024))
            except (OSError, StopIteration, ValueError):
                continue
        procs.sort(key=lambda x: x[2], reverse=True)
        store.clear()
        for pid, name, rss in procs[:14]:
            store.append([pid, name, round(rss, 1)])
        return True

    refresh()
    GLib.timeout_add_seconds(2, refresh)

    # Temperature comes from the Blood metrics engine when installed; the
    # 150 ms sampling window runs on a worker so the UI never stalls.
    def apply_temp(value) -> bool:
        if value is None:
            temp_lbl.set_label("Temp\n—")
        else:
            temp_lbl.set_label(f"Temp\n{value:.1f}°C")
        return False

    def refresh_temp() -> bool:
        def work():
            data = blood_metrics()
            t = None
            if data and data.get("temp_x10") is not None:
                t = data["temp_x10"] / 10.0
            GLib.idle_add(apply_temp, t)
        threading.Thread(target=work, daemon=True).start()
        return True

    refresh_temp()
    GLib.timeout_add_seconds(15, refresh_temp)


# -------------------------------- Drivers ----------------------------------- #
def build_drivers(win: Gtk.ApplicationWindow, _app) -> None:
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
    box.set_margin_top(14); box.set_margin_bottom(14)
    box.set_margin_start(14); box.set_margin_end(14)
    win.set_child(box)
    box.append(_h(" Hardware & Drivers Manager"))

    info = Gtk.Label(xalign=0); info.set_wrap(True)
    info.add_css_class("card")
    box.append(info)

    suggestions: list[str] = []
    lines = []
    try:
        lspci = subprocess.run(["lspci", "-k"], capture_output=True, text=True, timeout=3).stdout
    except (OSError, subprocess.TimeoutExpired):
        lspci = ""
    for block in lspci.split("\n\n"):
        if any(k in block for k in ("VGA", "3D controller", "Network controller", "Audio device")):
            head = block.splitlines()[0]
            lines.append("• " + head)
            if "VGA" in head or "3D" in head:
                if "Intel" in head:
                    suggestions += ["mesa-dri-drivers", "intel-media-driver", "vulkan-tools"]
            if "Network" in head and "Wi-Fi" in block or "Wireless" in block:
                suggestions += ["linux-firmware", "iwlwifi-mvm-firmware"]
            if "Audio" in head:
                suggestions += ["alsa-sof-firmware", "pipewire", "wireplumber"]
    if not lines:
        lines = ["Could not run lspci. Install pciutils: sudo dnf install pciutils"]
    info.set_text("\n".join(lines[:12]))

    sug = sorted(set(suggestions))
    card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
    card.add_css_class("card")
    lbl = Gtk.Label(xalign=0)
    lbl.set_markup("<b>Suggested Packages</b>")
    card.append(lbl)
    val = Gtk.Label(xalign=0); val.set_wrap(True)
    val.set_text(" ".join(sug) if sug else "No additional suggestions — the base drivers are present.")
    card.append(val)
    if sug:
        btn = Gtk.Button(label="Install suggestions via DNF in a foot terminal")
        btn.add_css_class("primary")
        pkgs = " ".join(sug)
        btn.connect("clicked", lambda _b: run_foot(f"sudo dnf install -y {pkgs}"))
        card.append(btn)
    box.append(card)


# -------------------------------- Cleaner ----------------------------------- #
def build_cleaner(win: Gtk.ApplicationWindow, _app) -> None:
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
    box.set_margin_top(14); box.set_margin_bottom(14)
    box.set_margin_start(14); box.set_margin_end(14)
    win.set_child(box)
    box.append(_h(" System Cleaner"))

    def dir_size(path: Path) -> int:
        total = 0
        for root, _d, files in os.walk(path):
            for f in files:
                try:
                    total += (Path(root) / f).stat().st_size
                except OSError:
                    pass
        return total

    cache = Path.home() / ".cache"
    thumb = cache / "thumbnails"
    size_lbl = Gtk.Label(xalign=0)
    size_lbl.add_css_class("card")
    size_lbl.set_text(f"Thumbnail cache: {dir_size(thumb)/1e6:.1f} MB\n"
                      f"Total cache folder: {dir_size(cache)/1e6:.0f} MB")
    box.append(size_lbl)

    def clean_user(_b):
        for target in (thumb, cache / "zde"):
            shutil.rmtree(target, ignore_errors=True)
        size_lbl.set_text("Safe cache cleaned ")

    b1 = Gtk.Button(label="Clean Safe User Cache")
    b1.add_css_class("primary"); b1.connect("clicked", clean_user)
    box.append(b1)

    b2 = Gtk.Button(label="Clean DNF cache (sudo in foot)")
    b2.add_css_class("ghost")
    b2.connect("clicked", lambda _b: run_foot("sudo dnf clean all && sudo dnf makecache"))
    box.append(b2)

    b3 = Gtk.Button(label="Empty Trash")
    b3.add_css_class("ghost")
    trash = Path.home() / ".local/share/Trash"
    b3.connect("clicked", lambda _b: shutil.rmtree(trash / "files", ignore_errors=True)
               or shutil.rmtree(trash / "info", ignore_errors=True))
    box.append(b3)

    b4 = Gtk.Button(label="Release page cache memory (drop caches — sudo)")
    b4.add_css_class("danger")
    b4.connect("clicked", lambda _b: run_foot("sudo sync && echo 3 | sudo tee /proc/sys/vm/drop_caches"))
    box.append(b4)

    note = Gtk.Label(xalign=0); note.set_wrap(True)
    note.add_css_class("muted")
    note.set_text("Your personal files are never deleted. System commands are shown to you before running in a foot terminal.")
    box.append(note)


from .common import blood_metrics, get_i18n, run_foot  # noqa: E402


def _h(text: str) -> Gtk.Label:
    lbl = Gtk.Label(label=get_i18n().tr(text.strip()))
    lbl.add_css_class("h1"); lbl.set_xalign(0)
    return lbl

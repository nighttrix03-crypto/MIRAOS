"""ZDE Software — متجر خفيف يبحث في DNF / RPM Fusion / Flatpak / Snap."""

from __future__ import annotations

import shutil
import subprocess
import threading

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import GLib, Gtk  # noqa: E402

from .common import run_foot  # noqa: E402

FEATURED = [
    ("LibreOffice + عربي/فرنسي", "libreoffice",
     "sudo dnf install -y libreoffice libreoffice-langpack-ar libreoffice-langpack-fr"),
    ("Okular (PDF)", "okular", "sudo dnf install -y okular"),
    ("Evince (PDF)", "evince", "sudo dnf install -y evince"),
    ("Obsidian", "md.obsidian.Obsidian",
     "flatpak install -y flathub md.obsidian.Obsidian"),
    ("OnlyOffice", "org.onlyoffice.desktopeditors",
     "flatpak install -y flathub org.onlyoffice.desktopeditors"),
    ("VLC", "vlc", "sudo dnf install -y vlc"),
]


def _have(cmd: str) -> bool:
    return shutil.which(cmd) is not None


def _run(argv: list[str], timeout: int = 12) -> str:
    try:
        p = subprocess.run(argv, capture_output=True, text=True, timeout=timeout)
        return p.stdout
    except (OSError, subprocess.TimeoutExpired):
        return ""


def _dnf_installed(pkg: str) -> bool:
    return bool(_run(["rpm", "-q", pkg], timeout=3).strip())


def search_dnf(query: str) -> list[dict]:
    if not _have("dnf"):
        return []
    out = _run(["dnf", "search", "--quiet", query], timeout=15)
    results: list[dict] = []
    seen: set[str] = set()
    for line in out.splitlines():
        if " : " not in line:
            continue
        name_part, desc = line.split(" : ", 1)
        name = name_part.split(".")[0].strip()
        if not name or name in seen:
            continue
        seen.add(name)
        results.append({
            "source": "DNF",
            "name": name,
            "desc": desc.strip()[:140],
            "installed": _dnf_installed(name),
            "cmd": f"sudo dnf install -y {name}",
        })
        if len(results) >= 12:
            break
    return results


def search_flatpak(query: str) -> list[dict]:
    if not _have("flatpak"):
        return []
    out = _run(["flatpak", "search", "--columns=application,name,description", query], timeout=15)
    rows = []
    for line in out.splitlines()[1:]:
        parts = line.split("\t")
        if len(parts) < 2:
            continue
        app_id, name = parts[0].strip(), parts[1].strip()
        desc = parts[2].strip() if len(parts) > 2 else ""
        if not app_id:
            continue
        installed = bool(_run(["flatpak", "info", app_id], timeout=4).strip())
        rows.append({
            "source": "Flatpak",
            "name": f"{name}  ({app_id})",
            "desc": desc[:140],
            "installed": installed,
            "cmd": f"flatpak install -y flathub {app_id}",
        })
        if len(rows) >= 8:
            break
    return rows


def search_snap(query: str) -> list[dict]:
    if not _have("snap"):
        return []
    out = _run(["snap", "find", query], timeout=12)
    rows = []
    for line in out.splitlines()[1:]:
        cols = line.split()
        if len(cols) < 2:
            continue
        name, summary = cols[0], " ".join(cols[1:])
        rows.append({
            "source": "Snap",
            "name": name,
            "desc": summary[:140],
            "installed": bool(_run(["snap", "list", name], timeout=4).strip()),
            "cmd": f"sudo snap install {name}",
        })
        if len(rows) >= 6:
            break
    return rows


def rpmfusion_enabled() -> bool:
    repos = _run(["dnf", "repolist", "--enabled"], timeout=8)
    return "rpmfusion" in repos.lower()


def build_store(win: Gtk.ApplicationWindow, _app) -> None:
    win.set_default_size(940, 640)
    root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
    root.set_margin_top(14); root.set_margin_bottom(14)
    root.set_margin_start(14); root.set_margin_end(14)
    win.set_child(root)

    head = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
    title = Gtk.Label(label=" ZDE Software")
    title.add_css_class("h1"); title.set_xalign(0); title.set_hexpand(True)
    head.append(title)
    root.append(head)

    search = Gtk.SearchEntry()
    search.set_placeholder_text("ابحث في DNF وFlatpak وSnap… (مثال: vlc, obs, telegram)")
    root.append(search)

    # شريط تقدم التثبيت داخل النافذة (نبض أثناء عمل العملية).
    progress = Gtk.ProgressBar()
    progress.set_visible(False)
    progress.set_show_text(True)
    progress.set_text("…")
    root.append(progress)
    install_status = Gtk.Label(xalign=0)
    install_status.add_css_class("muted")
    install_status.set_visible(False)
    root.append(install_status)
    pulse_id = {"id": 0}

    def _stop_pulse(ok: bool, text: str):
        if pulse_id["id"]:
            GLib.source_remove(pulse_id["id"]); pulse_id["id"] = 0
        progress.set_fraction(1.0 if ok else 0.0)
        progress.set_text(text)
        GLib.timeout_add(1800, lambda: (progress.set_visible(False),
                                        install_status.set_visible(False), False)[1])

    def install(command: str) -> None:
        # أوامر DNF تحتاج جذر: pkexec يعرض حوار مصادقة رسومي داخل الجلسة.
        cmd = command
        if cmd.startswith("sudo "):
            cmd = "pkexec " + cmd[5:]
        progress.set_visible(True); install_status.set_visible(True)
        progress.set_fraction(0.05); progress.set_text("Installing…")
        install_status.set_text("$ " + command)
        if pulse_id["id"]:
            GLib.source_remove(pulse_id["id"])
        pulse_id["id"] = GLib.timeout_add(120, lambda: (progress.pulse(), True)[1])

        def worker():
            try:
                p = subprocess.run(["/bin/sh", "-c", cmd], capture_output=True, text=True, timeout=900)
                ok = p.returncode == 0
                msg = "Installed" if ok else ("Failed: " + (p.stderr or "")[-160:])
            except subprocess.TimeoutExpired:
                ok, msg = False, "Timed out"
            GLib.idle_add(lambda: (_stop_pulse(ok, msg), False)[1])

        threading.Thread(target=worker, daemon=True).start()

    paned = Gtk.Paned(orientation=Gtk.Orientation.HORIZONTAL)
    paned.set_vexpand(True)
    root.append(paned)

    # الشريط الجانبي: المميز
    side = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
    side.set_size_request(250, -1)
    side.add_css_class("card")
    side.append(_lbl(" برامج مميزة", "card-title"))
    if not rpmfusion_enabled():
        rf = Gtk.Button(label="تفعيل RPM Fusion (للوسائط/برامج إضافية)")
        rf.add_css_class("ghost")
        rf.connect("clicked", lambda _b: run_foot(
            "sudo dnf install -y "
            "https://mirrors.rpmfusion.org/free/fedora/rpmfusion-free-release-$(rpm -E %fedora).noarch.rpm "
            "https://mirrors.rpmfusion.org/nonfree/fedora/rpmfusion-nonfree-release-$(rpm -E %fedora).noarch.rpm"
        ))
        side.append(rf)
    for label, _pkg, cmd in FEATURED:
        b = Gtk.Button(label=label)
        b.add_css_class("ghost")
        b.connect("clicked", lambda _b, c=cmd: install(c))
        side.append(b)
    side_scroll = Gtk.ScrolledWindow(); side_scroll.set_child(side)
    paned.set_start_child(side_scroll)

    # النتائج
    results_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
    results_scroll = Gtk.ScrolledWindow(); results_scroll.set_vexpand(True)
    listbox = Gtk.ListBox(); listbox.add_css_class("zde-app-list")
    results_scroll.set_child(listbox)
    results_box.append(results_scroll)
    status = Gtk.Label(xalign=0); status.add_css_class("muted")
    results_box.append(status)
    paned.set_end_child(results_box)

    def set_status(text: str):
        GLib.idle_add(lambda: status.set_text(text))

    def clear_rows():
        while True:
            r = listbox.get_first_child()
            if r is None:
                break
            listbox.remove(r)

    def add_rows(items: list[dict]):
        def update():
            for item in items:
                listbox.append(_result_row(item, install))
        GLib.idle_add(update)

    def do_search(query: str):
        set_status("جارٍ البحث في المصادر…")
        clear_rows()

        def worker():
            all_items: list[dict] = []
            for fn in (search_dnf, search_flatpak, search_snap):
                try:
                    all_items.extend(fn(query))
                except Exception:
                    continue
            if not all_items:
                set_status("لا نتائج. جرّب اسماً آخر أو فعّل RPM Fusion/Flathub.")
            else:
                set_status(f"{len(all_items)} نتيجة")
                add_rows(all_items)

        threading.Thread(target=worker, daemon=True).start()

    timer = {"id": 0}

    def on_changed(entry):
        q = entry.get_text().strip()
        if timer["id"]:
            GLib.source_remove(timer["id"])
        if len(q) < 2:
            clear_rows(); status.set_text("اكتب حرفين على الأقل للبحث.")
            return
        timer["id"] = GLib.timeout_add(350, lambda: (do_search(q), False)[1])

    search.connect("search-changed", on_changed)
    status.set_text("ابحث عن أي برنامج، أو اختر من البرامج المميزة.")


def _result_row(item: dict, on_install) -> Gtk.ListBoxRow:
    row = Gtk.ListBoxRow()
    box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
    box.add_css_class("zde-app-row")

    texts = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
    top = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
    name = Gtk.Label(xalign=0); name.set_markup(f"<b>{_esc(item['name'])}</b>")
    chip = Gtk.Label(label=item["source"]); chip.add_css_class("chip")
    top.append(name); top.append(chip)
    desc = Gtk.Label(xalign=0); desc.add_css_class("muted")
    desc.set_label(item["desc"]); desc.set_ellipsize(3)
    texts.append(top); texts.append(desc)
    texts.set_hexpand(True)
    box.append(texts)

    if item["installed"]:
        badge = Gtk.Label(label="مثبت "); badge.add_css_class("ok")
        box.append(badge)
    else:
        btn = Gtk.Button(label="Install")
        btn.add_css_class("primary")
        cmd = item["cmd"]
        btn.connect("clicked", lambda _b, c=cmd: on_install(c))
        box.append(btn)

    row.set_child(box)
    return row


def _esc(s: str) -> str:
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _lbl(text: str, cls: str) -> Gtk.Label:
    l = Gtk.Label(label=text); l.add_css_class(cls); l.set_xalign(0)
    return l

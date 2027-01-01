"""MiraOS Installer — graphical step-by-step system installer.

The UI collects language, target disk and account choices, then drives the
proven non-interactive backend (packaging/archiso/.../miraos-install or
/usr/local/bin/miraos-install) through pkexec, streaming its output.

The backend performs the destructive partitioning; this frontend never
partitions disks itself. Comments are English by project policy.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import threading
from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import GLib, Gtk  # noqa: E402

LOCALES = [
    ("en_US.UTF-8", "English (US)"),
    ("en_GB.UTF-8", "English (UK)"),
    ("ar_EG.UTF-8", "Arabic (Egypt)"),
    ("fr_FR.UTF-8", "French"),
    ("es_ES.UTF-8", "Spanish"),
    ("de_DE.UTF-8", "German"),
    ("tr_TR.UTF-8", "Turkish"),
    ("ru_RU.UTF-8", "Russian"),
    ("pt_BR.UTF-8", "Portuguese (Brazil)"),
    ("zh_CN.UTF-8", "Chinese (Simplified)"),
]


def find_backend() -> str | None:
    candidates = [
        os.environ.get("MIRA_INSTALLER_SCRIPT", ""),
        "/usr/local/bin/miraos-install",
        "/usr/bin/miraos-install",
    ]
    here = Path(__file__).resolve()
    for parent in here.parents[:6]:
        candidates.append(str(parent / "packaging/archiso/airootfs/usr/local/bin/miraos-install"))
    for c in candidates:
        if c and Path(c).is_file():
            return c
    return None


def list_disks() -> list[tuple[str, str]]:
    try:
        out = subprocess.run(
            ["lsblk", "-d", "-n", "-o", "NAME,SIZE,MODEL,TYPE"],
            capture_output=True, text=True, timeout=5,
        ).stdout.splitlines()
    except (OSError, subprocess.SubprocessError):
        return []
    disks = []
    for line in out:
        parts = line.split(None, 3)
        if len(parts) >= 4 and parts[3] == "disk":
            name, size, model = parts[0], parts[1], parts[2]
            disks.append((f"/dev/{name}", f"/dev/{name} — {size} {model}"))
    return disks


def hardware_report() -> list[tuple[str, bool, str]]:
    rows = []
    uefi = Path("/sys/firmware/efi").exists()
    rows.append(("UEFI firmware", uefi, "UEFI" if uefi else "Legacy BIOS"))
    virt = "none"
    try:
        virt = subprocess.run(["systemd-detect-virt"], capture_output=True,
                              text=True, timeout=4).stdout.strip() or "none"
    except (OSError, subprocess.SubprocessError):
        pass
    rows.append(("Virtual machine", virt != "none", virt))
    rows.append(("NetworkManager", shutil.which("NetworkManager") is not None,
                 "available" if shutil.which("NetworkManager") else "missing"))
    rows.append(("Installer backend", find_backend() is not None,
                 find_backend() or "miraos-install not found"))
    return rows


def build_installer(win: Gtk.ApplicationWindow, _app) -> None:
    win.set_default_size(760, 620)
    root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
    root.set_margin_top(22); root.set_margin_bottom(20)
    root.set_margin_start(26); root.set_margin_end(26)
    win.set_child(root)

    head = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
    logo = Gtk.Image.new_from_icon_name("miraos-logo")
    logo.set_pixel_size(46)
    head.append(logo)
    titles = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
    h = Gtk.Label(label="Install MiraOS 2.0"); h.add_css_class("h1"); h.set_xalign(0)
    s = Gtk.Label(label="Language · Hardware · Disk · Account · Install")
    s.add_css_class("muted"); s.set_xalign(0)
    titles.append(h); titles.append(s)
    head.append(titles)
    root.append(head)

    stack = Gtk.Stack(); stack.set_vexpand(True)
    root.append(stack)

    footer = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
    back = Gtk.Button(label="Back"); back.add_css_class("ghost")
    nextb = Gtk.Button(label="Next"); nextb.add_css_class("primary")
    footer.append(back); footer.append(nextb)
    root.append(footer)

    state = {"step": 0, "disk": "", "locale": "en_US.UTF-8",
             "user": "mira", "password": "mira"}

    # ---- Step 0: language ---------------------------------------------- #
    p0 = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
    p0.set_valign(Gtk.Align.CENTER)
    p0.append(Gtk.Label(label="Choose system language"))
    locale_dd = Gtk.DropDown.new_from_strings([name for _c, name in LOCALES])
    p0.append(locale_dd)
    stack.add_named(p0, "lang")

    # ---- Step 1: hardware ---------------------------------------------- #
    p1 = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
    p1.append(Gtk.Label(label="Hardware check"))
    hw_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
    hw_box.add_css_class("card")
    p1.append(hw_box)
    for label, ok, detail in hardware_report():
        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        icon = Gtk.Image.new_from_icon_name(
            "emblem-ok-symbolic" if ok else "dialog-warning-symbolic")
        row.append(icon)
        name = Gtk.Label(label=label, xalign=0); name.set_hexpand(True)
        val = Gtk.Label(label=detail, xalign=1); val.add_css_class("muted")
        row.append(name); row.append(val)
        hw_box.append(row)
    stack.add_named(p1, "hw")

    # ---- Step 2: disk --------------------------------------------------- #
    p2 = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
    p2.append(Gtk.Label(label="Target disk (all data will be erased)"))
    disks = list_disks()
    disk_labels = [label for _dev, label in disks] or ["No disks detected"]
    disk_dd = Gtk.DropDown.new_from_strings(disk_labels)
    p2.append(disk_dd)
    warn = Gtk.Label(xalign=0); warn.set_wrap(True)
    warn.add_css_class("muted")
    warn.set_text("Automatic layout: 512 MB EFI + ext4 root. Use the manual "
                  "partitioning option in the terminal installer for custom layouts.")
    p2.append(warn)
    stack.add_named(p2, "disk")

    # ---- Step 3: account ----------------------------------------------- #
    p3 = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
    grid = Gtk.Grid(); grid.set_row_spacing(10); grid.set_column_spacing(12)
    p3.append(grid)
    user_e = Gtk.Entry(); user_e.set_text("mira")
    pass_e = Gtk.PasswordEntry(); pass_e.set_property("show-peek-icon", True)
    pass_e.set_text("mira")
    host_e = Gtk.Entry(); host_e.set_text("miraos")
    for r, (lbl, w) in enumerate((("Username", user_e), ("Password", pass_e),
                                  ("Hostname", host_e))):
        lab = Gtk.Label(label=lbl, xalign=0)
        grid.attach(lab, 0, r, 1, 1)
        w.set_hexpand(True)
        grid.attach(w, 1, r, 1, 1)
    stack.add_named(p3, "account")

    # ---- Step 4: install ------------------------------------------------ #
    p4 = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
    summary = Gtk.Label(xalign=0); summary.set_wrap(True)
    p4.append(summary)
    progress = Gtk.ProgressBar(); progress.set_show_text(True); progress.set_visible(False)
    p4.append(progress)
    out = Gtk.TextView(); out.set_editable(False); out.set_monospace(True)
    out.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
    scroll = Gtk.ScrolledWindow(); scroll.set_vexpand(True)
    scroll.set_child(out)
    p4.append(scroll)
    stack.add_named(p4, "install")

    steps = ["lang", "hw", "disk", "account", "install"]

    def render():
        stack.set_visible_child_name(steps[state["step"]])
        back.set_visible(state["step"] > 0)
        if state["step"] == len(steps) - 1:
            nextb.set_label("Install")
            disk = disks[disk_dd.get_selected()][0] if disks else ""
            summary.set_markup(
                f"Ready to install <b>MiraOS 2.0</b> to <b>{disk or '?'}</b>\n"
                f"User: <b>{user_e.get_text() or 'mira'}</b> · "
                f"Locale: <b>{LOCALES[locale_dd.get_selected()][0]}</b>\n"
                "The disk will be erased. Authentication is requested by pkexec.")
        else:
            nextb.set_label("Next")

    def append_out(text: str):
        buf = out.get_buffer()
        buf.insert(buf.get_end_iter(), text)

    def run_install():
        backend = find_backend()
        disk = disks[disk_dd.get_selected()][0] if disks else ""
        if not backend or not disk:
            append_out("ERROR: installer backend or target disk missing.\n")
            return
        state.update(disk=disk, user=user_e.get_text().strip() or "mira",
                     password=pass_e.get_text() or "mira",
                     locale=LOCALES[locale_dd.get_selected()][0])
        progress.set_visible(True); progress.set_fraction(0.05)
        pulse = GLib.timeout_add(120, lambda: (progress.pulse(), True)[1])
        cmd = ["pkexec", "env",
               f"TARGET_DISK={state['disk']}", "CONFIRM_ERASE=ERASE",
               f"MIRA_USER={state['user']}", f"MIRA_PASS={state['password']}",
               f"MIRA_LOCALE={state['locale']}", backend]

        def worker():
            try:
                proc = subprocess.Popen(cmd, stdout=subprocess.PIPE,
                                         stderr=subprocess.STDOUT, text=True)
                for line in proc.stdout:
                    GLib.idle_add(lambda l=line: (append_out(l), False)[1])
                rc = proc.wait()
            except OSError as exc:
                rc, exc_text = 1, str(exc)
                GLib.idle_add(lambda: (append_out(exc_text + "\n"), False)[1])
            GLib.idle_add(lambda: finish(rc, pulse))

        threading.Thread(target=worker, daemon=True).start()

    def finish(rc: int, pulse_id: int):
        GLib.source_remove(pulse_id)
        progress.set_fraction(1.0 if rc == 0 else 0.0)
        progress.set_text("Installation complete — reboot into MiraOS" if rc == 0
                          else f"Installer exited with code {rc}")
        append_out("\nDone. Remove the USB and reboot.\n" if rc == 0
                   else "\nInstallation failed — review the log above.\n")

    def on_next(_b):
        if state["step"] == len(steps) - 1:
            nextb.set_sensitive(False)
            run_install()
            return
        state["step"] += 1
        render()

    def on_back(_b):
        if state["step"] > 0:
            state["step"] -= 1
            render()

    nextb.connect("clicked", on_next)
    back.connect("clicked", on_back)
    render()

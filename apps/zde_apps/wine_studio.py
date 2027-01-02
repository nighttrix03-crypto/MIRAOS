"""Mira Wine Studio — isolated Windows-app bottles with smart dependency scan.

Workflow for a Windows executable (.exe/.msi):

1. Scan the PE headers and imported DLL names (objdump when available, with
   a pure-Python strings fallback).
2. Map observed DLLs to the minimal set of Winetricks verbs this specific
   program is likely to need (vcrun, dotnet, d3dx, xact, corefonts, DXVK).
3. Create an isolated WINEPREFIX under
   ~/.local/share/miraos/wine-bottles/<app>/ and install only those verbs.
4. Generate a start-menu launcher and optionally apply Game Booster tuning.

Android management (Waydroid) lives on a separate page. All comments are
English by project policy.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import GLib, Gtk  # noqa: E402

from .common import get_i18n, run_foot  # noqa: E402

BOTTLES_ROOT = Path.home() / ".local/share/miraos/wine-bottles"
BIN_DIR = Path.home() / ".local/bin"
DESKTOP_DIR = Path.home() / ".local/share/applications"

# DLL name fragment -> winetricks verb. Order matters for display.
DLL_RULES: list[tuple[str, str, str]] = [
    ("vcruntime140", "vcrun2022", "Visual C++ 2015-2022 runtime"),
    ("msvcp140", "vcrun2022", "Visual C++ 2015-2022 runtime"),
    ("vcruntime140_1", "vcrun2022", "Visual C++ 2015-2022 runtime"),
    ("msvcr120", "vcrun2013", "Visual C++ 2013 runtime"),
    ("msvcp120", "vcrun2013", "Visual C++ 2013 runtime"),
    ("msvcr110", "vcrun2012", "Visual C++ 2012 runtime"),
    ("msvcr100", "vcrun2010", "Visual C++ 2010 runtime"),
    ("mscoree", "dotnet48", ".NET Framework 4.8"),
    ("d3d11", "dxvk", "Direct3D 11 via DXVK (Vulkan translation)"),
    ("d3d9", "dxvk", "Direct3D 9 via DXVK (Vulkan translation)"),
    ("d3d12", "vkd3d", "Direct3D 12 via VKD3D (Vulkan translation)"),
    ("d3dx9", "d3dx9", "DirectX 9 extensions"),
    ("d3dx10", "d3dx10", "DirectX 10 extensions"),
    ("d3dx11", "d3dx11_43", "DirectX 11 extensions"),
    ("d3dcompiler_43", "d3dcompiler_43", "D3D shader compiler"),
    ("mshtml", "winegecko", "HTML rendering (Wine Gecko)"),
    ("shdocvw", "winegecko", "HTML rendering (Wine Gecko)"),
    ("xinput1_3", "xact", "XInput / XACT audio"),
    ("xactengine", "xact", "XACT audio engine"),
    ("xaudio2", "xact", "XAudio2 runtime"),
    ("xlive", "gamesforwindows", "Games for Windows Live"),
]

ALWAYS_SUGGESTED = ["corefonts"]

# Architecture-aware extra suggestions (PE machine field -> winetricks verbs).
ARCH_SUGGESTIONS = {
    "32": [("vcrun2010", "32-bit Visual C++ runtime compatibility")],
    "64": [("vcrun2022", "64-bit Visual C++ runtime")],
}


# --------------------------------------------------------------------------- #
# PE scanning
# --------------------------------------------------------------------------- #
def scan_pe(path: Path) -> dict:
    """Return {machine, dlls: sorted list, is_msi: bool, error?}."""
    result = {"machine": "unknown", "dlls": [], "is_msi": path.suffix.lower() == ".msi"}

    # Preferred: the mira-pe-scanner Rust engine (microseconds, exact import
    # table parsed straight from the PE data directories).
    engine = shutil.which("mira-pe-scanner")
    if engine and not result["is_msi"]:
        try:
            proc = subprocess.run([engine, str(path)], capture_output=True,
                                  text=True, timeout=15)
            if proc.returncode == 0 and proc.stdout.strip():
                data = json.loads(proc.stdout)
                if "error" not in data:
                    result["machine"] = data.get("machine", "unknown")
                    result["dlls"] = sorted(data.get("dlls", []))
                    return result
        except (OSError, subprocess.SubprocessError, ValueError):
            pass

    try:
        with open(path, "rb") as f:
            head = f.read(4096)
        if head[:2] != b"MZ":
            # MSI files are OLE compound documents, not PE.
            if result["is_msi"]:
                result["note"] = "MSI installer package (dependency scan unavailable)."
                return result
            result["error"] = "Not a valid Windows PE file (missing MZ header)."
            return result
        pe_off = int.from_bytes(head[0x3C:0x40], "little")
        with open(path, "rb") as f:
            f.seek(pe_off)
            sig = f.read(4)
        if sig != b"PE\x00\x00":
            result["error"] = "Invalid PE signature."
            return result
        machine = int.from_bytes(head[pe_off + 4:pe_off + 6], "little") if pe_off + 6 <= len(head) else 0
        result["machine"] = {0x14C: "i686 (32-bit)", 0x8664: "x86_64 (64-bit)",
                             0xAA64: "ARM64"}.get(machine, hex(machine))
    except OSError as exc:
        result["error"] = str(exc)
        return result

    dlls: set[str] = set()
    # Preferred: objdump parses the import table accurately.
    if shutil.which("objdump"):
        try:
            p = subprocess.run(["objdump", "-p", str(path)], capture_output=True,
                               text=True, timeout=20)
            for line in p.stdout.splitlines():
                m = re.search(r"DLL Name:\s*(\S+\.dll)", line, re.IGNORECASE)
                if m:
                    dlls.add(m.group(1).lower())
        except (OSError, subprocess.SubprocessError):
            pass
    # Fallback / supplement: extract ASCII DLL names from the first 4 MB.
    if not dlls:
        try:
            data = path.read_bytes()[:4 * 1024 * 1024]
            for m in re.finditer(rb"[A-Za-z0-9_\-\.]{3,40}\.dll", data, re.IGNORECASE):
                dlls.add(m.group(0).decode("ascii", "ignore").lower())
        except OSError:
            pass
    result["dlls"] = sorted(dlls)
    return result


def recommend_verbs(dlls: list[str], machine: str = "unknown") -> list[tuple[str, str]]:
    """Map imported DLLs to unique (verb, reason) recommendations.

    The PE machine field (32-bit/64-bit/ARM64) adds architecture-aware
    runtime suggestions on top of the DLL-driven rules.
    """
    joined = "\n".join(dlls)
    found: dict[str, str] = {}
    for fragment, verb, reason in DLL_RULES:
        if fragment in joined and verb not in found:
            found[verb] = reason
    for verb in ALWAYS_SUGGESTED:
        found.setdefault(verb, "Common fonts for Windows apps")
    if "32" in machine:
        for verb, reason in ARCH_SUGGESTIONS["32"]:
            found.setdefault(verb, reason)
    if "64" in machine:
        for verb, reason in ARCH_SUGGESTIONS["64"]:
            found.setdefault(verb, reason)
    return sorted(found.items())


def bottle_name(exe: Path) -> str:
    stem = exe.stem.lower()
    stem = re.sub(r"[^a-z0-9]+", "-", stem).strip("-") or "app"
    return stem[:40]


# --------------------------------------------------------------------------- #
# Bottle creation and launchers
# --------------------------------------------------------------------------- #
def bottle_paths(name: str) -> dict[str, Path]:
    prefix = BOTTLES_ROOT / name
    return {
        "prefix": prefix,
        "drive_c": prefix / "drive_c",
        "launcher": BIN_DIR / f"mira-wine-{name}",
        "desktop": DESKTOP_DIR / f"mira-wine-{name}.desktop",
    }


def gamemode_marker(name: str) -> Path:
    """Sidecar file that turns Game Mode / MangoHud on for one bottle."""
    return bottle_paths(name)["prefix"] / ".mira-gamemode"


def is_gamemode(name: str) -> bool:
    return gamemode_marker(name).exists()


def set_gamemode(name: str, on: bool) -> None:
    marker = gamemode_marker(name)
    if on:
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text("1", encoding="utf-8")
    else:
        marker.unlink(missing_ok=True)


def write_launcher(name: str, exe: Path, msi: bool) -> None:
    paths = bottle_paths(name)
    BIN_DIR.mkdir(parents=True, exist_ok=True)
    DESKTOP_DIR.mkdir(parents=True, exist_ok=True)
    runner = paths["launcher"]
    main_cmd = (f'msiexec /i "{exe}" "$@"' if msi
                else f'wine "{exe}" "$@"')
    runner.write_text(
        "#!/usr/bin/env bash\n"
        f"# Mira Wine Studio bottle launcher: {name}\n"
        f'export WINEPREFIX="{paths["prefix"]}"\n'
        'export WINEDEBUG="-all"\n'
        'export DXVK_LOG_LEVEL="none"\n'
        # Game Mode: enabled per bottle via the .mira-gamemode marker file.
        'if [[ -f "$WINEPREFIX/.mira-gamemode" ]]; then\n'
        '  powerprofilesctl set performance 2>/dev/null || true\n'
        '  export __GL_SHADER_DISK_CACHE=1\n'
        '  if command -v mangohud >/dev/null 2>&1; then\n'
        f'    exec mangohud {main_cmd}\n'
        '  fi\n'
        "fi\n"
        'if [[ "${1:-}" == "--game" ]]; then\n'
        '  powerprofilesctl set performance 2>/dev/null || true\n'
        "fi\n"
        f"exec {main_cmd}\n",
        encoding="utf-8",
    )
    runner.chmod(0o755)
    paths["desktop"].write_text(
        "[Desktop Entry]\nType=Application\nVersion=1.0\n"
        f"Name={name.replace('-', ' ').title()} (Mira Wine)\n"
        f"Comment=Windows app in isolated bottle {name}\n"
        f"Exec={runner} %u\nIcon=mira-wine\nTerminal=false\n"
        "Categories=Wine;System;Emulator;\nStartupNotify=true\n",
        encoding="utf-8",
    )


def create_bottle(name: str, exe: Path, verbs: list[str], renderer: str,
                   game_boost: bool) -> None:
    paths = bottle_paths(name)
    paths["prefix"].mkdir(parents=True, exist_ok=True)
    write_launcher(name, exe, exe.suffix.lower() == ".msi")

    # A single visible terminal runs the long operations (wineboot/winetricks).
    env_prefix = f'export WINEPREFIX="{paths["prefix"]}" WINEDEBUG="-all"; '
    renderer_step = ""
    if renderer == "dxvk":
        renderer_step = "winetricks -q dxvk; "
    elif renderer == "wined3d":
        renderer_step = "export WINEDLLOVERRIDES='d3d11,d3d10,d3d9=b'; "
    verbs_str = " ".join(verbs)
    boost = "powerprofilesctl set performance 2>/dev/null; " if game_boost else ""
    command = (
        f"{boost}{env_prefix}"
        "wineboot -i; "
        f"{renderer_step}"
        f"[ -n '{verbs_str}' ] && winetricks -q {verbs_str}; "
        f"echo; echo 'Bottle ready: {name}'; sleep 2"
    )
    run_foot(command)


# --------------------------------------------------------------------------- #
# GTK UI
# --------------------------------------------------------------------------- #
def build_wine_studio(win: Gtk.ApplicationWindow, _app) -> None:
    win.set_default_size(880, 640)
    root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
    root.set_margin_top(16); root.set_margin_bottom(16)
    root.set_margin_start(18); root.set_margin_end(18)
    win.set_child(root)

    head = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
    title = Gtk.Label(label=get_i18n().tr("Mira Wine Studio"))
    title.add_css_class("h1"); title.set_xalign(0); title.set_hexpand(True)
    head.append(title)
    root.append(head)
    sub = Gtk.Label(label=get_i18n().tr(
        "Smart PE scan · isolated bottles · minimal dependencies · Android layer"))
    sub.add_css_class("muted"); sub.set_xalign(0)
    root.append(sub)

    stack = Gtk.Stack()
    stack.set_vexpand(True)
    switcher = Gtk.StackSwitcher(); switcher.set_stack(stack)
    switcher.set_halign(Gtk.Align.START)
    root.append(switcher)
    root.append(stack)

    # ------------------------- Page 1: new bottle ------------------------ #
    page_new = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
    page_new.set_margin_top(10)
    stack.add_titled(page_new, "new", get_i18n().tr("New Bottle"))

    chosen = {"path": None}
    file_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
    file_lbl = Gtk.Label(label=get_i18n().tr("No executable selected"), xalign=0)
    file_lbl.set_hexpand(True); file_lbl.set_ellipsize(3)
    pick_btn = Gtk.Button(label=get_i18n().tr("Choose .exe / .msi"))
    pick_btn.add_css_class("primary")
    file_row.append(file_lbl); file_row.append(pick_btn)
    page_new.append(file_row)

    scan_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
    scan_card.add_css_class("card")
    scan_card.set_visible(False)
    page_new.append(scan_card)

    scan_title = Gtk.Label(xalign=0); scan_title.set_markup("<b>Smart dependency scan</b>")
    scan_card.append(scan_title)
    scan_meta = Gtk.Label(xalign=0); scan_meta.add_css_class("muted")
    scan_card.append(scan_meta)
    dll_view = Gtk.TextView(); dll_view.set_editable(False); dll_view.set_monospace(True)
    dll_view.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
    dll_scroll = Gtk.ScrolledWindow(); dll_scroll.set_min_content_height(90)
    dll_scroll.set_child(dll_view)
    scan_card.append(dll_scroll)

    verbs_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
    scan_card.append(verbs_box)
    verb_checks: dict[str, Gtk.CheckButton] = {}

    opts = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=14)
    name_entry = Gtk.Entry(); name_entry.set_placeholder_text(get_i18n().tr("Bottle name"))
    name_entry.set_width_chars(18)
    opts.append(Gtk.Label(label=get_i18n().tr("Name"))); opts.append(name_entry)
    renderer_dd = Gtk.DropDown.new_from_strings(["Auto (WineD3D)", "DXVK (Vulkan)", "WineD3D (OpenGL)"])
    opts.append(Gtk.Label(label=get_i18n().tr("Renderer"))); opts.append(renderer_dd)
    game_sw = Gtk.Switch(); game_sw.set_valign(Gtk.Align.CENTER)
    opts.append(Gtk.Label(label=get_i18n().tr("Game Booster"))); opts.append(game_sw)
    page_new.append(opts)

    create_btn = Gtk.Button(label=get_i18n().tr("Create Isolated Bottle & Install"))
    create_btn.add_css_class("primary")
    create_btn.set_sensitive(False)
    page_new.append(create_btn)
    hint = Gtk.Label(xalign=0); hint.add_css_class("muted"); hint.set_wrap(True)
    hint.set_text(get_i18n().tr(
        "Wine, Winetricks and the selected runtimes install in a terminal window. "
        "Each bottle is fully isolated under ~/.local/share/miraos/wine-bottles/."))
    page_new.append(hint)

    def choose_file(_b):
        dialog = Gtk.FileDialog(title="Select a Windows executable")
        def opened(_d, result):
            try:
                f = dialog.open_finish(result)
            except GLib.Error:
                return
            if not f or not f.get_path():
                return
            path = Path(f.get_path())
            chosen["path"] = path
            file_lbl.set_text(str(path))
            name_entry.set_text(bottle_name(path))
            info = scan_pe(path)
            scan_card.set_visible(True)
            if info.get("error"):
                scan_meta.set_text(info["error"])
                dll_view.get_buffer().set_text("")
                create_btn.set_sensitive(path.suffix.lower() in (".exe", ".msi"))
                return
            scan_meta.set_text(
                f"Architecture: {info['machine']} · {len(info['dlls'])} imported DLLs"
                + (" · MSI package" if info["is_msi"] else "")
            )
            dll_view.get_buffer().set_text("\n".join(info["dlls"][:120]) or "(no import table)")
            child = verbs_box.get_first_child()
            while child:
                nxt = child.get_next_sibling(); verbs_box.remove(child); child = nxt
            verb_checks.clear()
            recs = recommend_verbs(info["dlls"], info["machine"])
            if not recs:
                recs = [(v, r) for v, r in [("corefonts", "Common fonts")]]
            for verb, reason in recs:
                cb = Gtk.CheckButton(label=f"{verb} — {reason}")
                cb.set_active(True)
                verbs_box.append(cb)
                verb_checks[verb] = cb
            create_btn.set_sensitive(True)
        dialog.open(win, None, opened)

    pick_btn.connect("clicked", choose_file)

    def do_create(_b):
        path = chosen["path"]
        if path is None:
            return
        name = name_entry.get_text().strip() or bottle_name(path)
        verbs = [v for v, cb in verb_checks.items() if cb.get_active()]
        renderer = ("auto", "dxvk", "wined3d")[renderer_dd.get_selected()]
        create_btn.set_sensitive(False)
        create_btn.set_label(get_i18n().tr("Preparing…"))
        create_bottle(name, path, verbs, renderer, game_sw.get_active())
        GLib.timeout_add(1200, lambda: (create_btn.set_sensitive(True),
                                        create_btn.set_label(get_i18n().tr("Create Isolated Bottle & Install")),
                                        refresh_bottles(), False)[2])

    create_btn.connect("clicked", do_create)

    # ------------------------- Page 2: bottles -------------------------- #
    page_list = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
    stack.add_titled(page_list, "bottles", get_i18n().tr("My Bottles"))
    list_scroll = Gtk.ScrolledWindow(); list_scroll.set_vexpand(True)
    bottles_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
    list_scroll.set_child(bottles_box)
    page_list.append(list_scroll)

    def refresh_bottles():
        child = bottles_box.get_first_child()
        while child:
            nxt = child.get_next_sibling(); bottles_box.remove(child); child = nxt
        BOTTLES_ROOT.mkdir(parents=True, exist_ok=True)
        names = sorted(p.name for p in BOTTLES_ROOT.iterdir() if p.is_dir())
        if not names:
            empty = Gtk.Label(label=get_i18n().tr("No bottles yet. Create one from the New Bottle tab."))
            empty.add_css_class("muted")
            bottles_box.append(empty)
            return
        for name in names:
            paths = bottle_paths(name)
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
            row.add_css_class("card")
            texts = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            texts.set_hexpand(True)
            lbl = Gtk.Label(xalign=0)
            lbl.set_markup(f"<b>{GLib.markup_escape_text(name)}</b>")
            texts.append(lbl)
            path_lbl = Gtk.Label(xalign=0)
            path_lbl.set_markup(
                f"<span size='small' alpha='65%'>{GLib.markup_escape_text(str(paths['prefix']))}</span>"
            )
            path_lbl.set_ellipsize(3)
            texts.append(path_lbl)
            row.append(texts)

            # Game Mode / MangoHud toggle, persisted per bottle.
            gm_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
            gm_lbl = Gtk.Label(label=get_i18n().tr("Game Mode"))
            gm_lbl.add_css_class("muted")
            gm_sw = Gtk.Switch()
            gm_sw.set_valign(Gtk.Align.CENTER)
            gm_sw.set_active(is_gamemode(name))
            gm_sw.connect("notify::active",
                          lambda s, _p, n=name: set_gamemode(n, s.get_active()))
            gm_box.append(gm_lbl); gm_box.append(gm_sw)
            row.append(gm_box)

            run_b = Gtk.Button(label=get_i18n().tr("Run"))
            run_b.add_css_class("primary")
            def run_exe(_b, n=name):
                dlg = Gtk.FileDialog(title=get_i18n().tr("Run an .exe in this bottle"))
                def opened(_d, result, n=n):
                    try:
                        f = dlg.open_finish(result)
                    except GLib.Error:
                        return
                    if f and f.get_path():
                        p = bottle_paths(n)
                        env = f'export WINEPREFIX="{p["prefix"]}"; '
                        cmd = f'wine "{f.get_path()}"'
                        if is_gamemode(n):
                            env += "export __GL_SHADER_DISK_CACHE=1; "
                            if shutil.which("mangohud"):
                                cmd = f"mangohud {cmd}"
                        run_foot(env + cmd)
                dlg.open(win, None, opened)
            run_b.connect("clicked", run_exe)
            row.append(run_b)

            # Tools popover: prefix folder, registry, wine configuration.
            tools_btn = Gtk.MenuButton()
            tools_btn.set_icon_name("utilities-system-symbolic")
            tools_btn.add_css_class("ghost")
            tools_btn.set_tooltip_text(get_i18n().tr("Bottle tools"))
            pop = Gtk.Popover()
            pop.add_css_class("zde-popover")
            pop_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
            pop_box.set_margin_top(6); pop_box.set_margin_bottom(6)
            pop_box.set_margin_start(6); pop_box.set_margin_end(6)

            def tool_item(label: str, cmd_fn) -> Gtk.Button:
                b = Gtk.Button(label=label)
                b.connect("clicked", lambda _b: cmd_fn())
                return b

            pop_box.append(tool_item(
                get_i18n().tr("Open Prefix Folder"),
                lambda p=paths["prefix"]: subprocess.Popen(
                    ["xdg-open", str(p)], start_new_session=True)))
            pop_box.append(tool_item(
                get_i18n().tr("Registry Editor"),
                lambda p=paths["prefix"]: run_foot(
                    f'export WINEPREFIX="{p}"; regedit')))
            pop_box.append(tool_item(
                get_i18n().tr("Wine Configuration"),
                lambda p=paths["prefix"]: run_foot(
                    f'export WINEPREFIX="{p}"; winecfg')))
            pop_box.append(tool_item(
                get_i18n().tr("Delete Bottle"),
                lambda n=name: (
                    shutil.rmtree(bottle_paths(n)["prefix"], ignore_errors=True),
                    [f.unlink(missing_ok=True) for f in
                     (bottle_paths(n)["launcher"], bottle_paths(n)["desktop"])],
                    pop.popdown(),
                    refresh_bottles(),
                )[3]))
            pop.set_child(pop_box)
            tools_btn.set_popover(pop)
            row.append(tools_btn)
            bottles_box.append(row)

    refresh_bottles()

    # ------------------------- Page 3: Android --------------------------- #
    page_and = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
    stack.add_titled(page_and, "android", get_i18n().tr("Android (Waydroid)"))
    and_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
    and_card.add_css_class("card")
    page_and.append(and_card)
    and_title = Gtk.Label(xalign=0); and_title.set_markup("<b>Waydroid Android Layer</b>")
    and_card.append(and_title)
    and_note = Gtk.Label(xalign=0); and_note.set_wrap(True)
    and_note.set_text("Waydroid runs Android apps in native containers on Wayland. "
                      "Initialize images once, then open the full Android UI.")
    and_card.append(and_note)
    and_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
    and_card.append(and_row)
    for label, cmd in (
        ("Install Waydroid", "pkexec pacman -S --needed --noconfirm waydroid || pkexec dnf install -y waydroid"),
        ("Initialize", "pkexec waydroid init"),
        ("Start Session", "waydroid session start"),
        ("Open Android UI", "waydroid show-full-ui"),
    ):
        b = Gtk.Button(label=label)
        b.add_css_class("primary" if label == "Open Android UI" else "ghost")
        if label == "Open Android UI":
            b.connect("clicked", lambda _b: subprocess.Popen(
                ["waydroid", "show-full-ui"], start_new_session=True,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
        else:
            b.connect("clicked", lambda _b, c=cmd: run_foot(c))
        and_row.append(b)
    page_and.append(Gtk.Label(label=""))

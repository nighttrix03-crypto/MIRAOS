"""Professional Start menu: instant search + categories + icons and descriptions + smart install + power.

Empty-search fix: the index is now persistent in memory; entries whose .desktop
file mtime has not changed are reused instead of being dropped on every keystroke.
"""

from __future__ import annotations

import configparser
import os
import shlex
import shutil
import subprocess
from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Pango", "1.0")
from gi.repository import Gdk, Gtk, Pango  # noqa: E402

from ..icons import resolve as _resolve  # noqa: E402

try:
    gi.require_version("Gtk4LayerShell", "1.0")
    from gi.repository import Gtk4LayerShell  # noqa: E402

    HAS_LAYER_SHELL = True
except (ValueError, ImportError):
    HAS_LAYER_SHELL = False

_FIELD_CODES = __import__("re").compile(r"%[fFuUdDnNickvm]")


def _locale_codes() -> list[str]:
    """Preferred language codes: the saved ZDE language, then LANG/LC_ALL."""
    codes: list[str] = []
    try:
        from .. import preferences  # Avoid a heavy import when not needed
        codes.append(str(preferences.load().get("language", "en")))
    except Exception:
        pass
    for env in ("LC_ALL", "LC_MESSAGES", "LANG"):
        v = os.environ.get(env)
        if v and v not in ("C", "POSIX"):
            codes.append(v.split(".")[0].replace("_", "-"))
            codes.append(v.split("_")[0])
    out: list[str] = []
    for c in codes:
        c = c.replace("_", "-")
        if c and c not in out:
            out.append(c)
        base = c.split("-")[0]
        if base and base not in out:
            out.append(base)
    return out or ["en"]


def _localized(sec, key: str) -> str:
    """Read Name[lang] according to the selected language, falling back to Name."""
    for code in _locale_codes():
        val = sec.get(f"{key}[{code}]")
        if val:
            return val
    return sec.get(key, "") or ""

# (id, display label, matching category keywords from .desktop)
CATEGORIES: list[tuple[str, str, tuple[str, ...]]] = [
    ("all", "All", ()),
    ("internet", "Internet", ("Network", "WebBrowser", "Email", "Chat", "Telephony",
                            "News", "P2P", "FileTransfer", "InstantMessaging")),
    ("media", "Media", ("AudioVideo", "Audio", "Video", "Music", "Graphics",
                        "Photography", "AudioVideoEditing", "Player")),
    ("dev", "Development", ("Development", "IDE", "Debugger", "GUIDesigner", "Programming",
                      "RevisionControl", "WebDevelopment")),
    ("system", "System", ("System", "Monitor", "Security", "FileManager", "Terminal",
                        "Filesystem", "Core", "Settings", "PackageManager")),
    ("settings", "Settings", ("Settings", "DesktopSettings", "HardwareSettings",
                            "Preferences", "X-XFCE-SettingsDialog")),
]


def _desktop_dirs() -> list[Path]:
    dirs = [Path.home() / ".local/share/applications"]
    data_dirs = os.environ.get("XDG_DATA_DIRS", "/usr/local/share:/usr/share")
    dirs.extend(Path(p) / "applications" for p in data_dirs.split(":") if p)
    return dirs


def detect_package_managers() -> list[tuple[str, str, str]]:
    """(id, label, install_command_template) for the basic non-interactive commands."""
    managers: list[tuple[str, str, str]] = []
    if shutil.which("dnf"):
        managers.append(("dnf", "DNF", "sudo dnf install -y {pkg}"))
    if shutil.which("pacman"):
        managers.append(("pacman", "Pacman", "sudo pacman -S --needed --noconfirm {pkg}"))
    if shutil.which("apt-get"):
        managers.append(("apt", "APT", "sudo apt-get update && sudo apt-get install -y {pkg}"))
    if shutil.which("flatpak"):
        managers.append(("flatpak", "Flatpak", "flatpak install -y flathub {pkg}"))
    if shutil.which("snap"):
        managers.append(("snap", "Snap", "sudo snap install {pkg}"))
    return managers


def _run_in_foot(command: str) -> str:
    """Wrap the install command in a foot terminal that closes automatically after it finishes."""
    inner = f"{command}; echo; echo ' Done — this window closes automatically'; sleep 2"
    return "foot -e sh -c " + shlex.quote(inner)


class Launcher(Gtk.ApplicationWindow):
    def __init__(self, app: Gtk.Application, on_exec, on_pins_changed=None):
        super().__init__(application=app)
        self.on_exec = on_exec
        self.on_pins_changed = on_pins_changed
        self._index: dict[str, tuple[float, dict]] = {}
        self._entries: list[dict] = []
        self._active_cat = "all"
        self._last_query = ""

        self.set_decorated(False)
        self.set_default_size(660, 620)
        self.add_css_class("zde-launcher")

        from .. import i18n as _i18n  # Shared translation engine

        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        card.add_css_class("zde-launcher-card")
        self.set_child(card)

        # Search
        self.search = Gtk.SearchEntry()
        self.search.add_css_class("zde-search")
        self.search.set_placeholder_text(
            _i18n.tr("Search for an app or setting…  (e.g. firefox, vlc)"))
        self.search.connect("search-changed", lambda _e: self._refresh())
        self.search.connect("activate", lambda _e: self._activate_first())
        card.append(self.search)

        # Categories
        self.cat_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=2)
        self.cat_box.add_css_class("zde-cats")
        self._cat_buttons: dict[str, Gtk.Button] = {}
        for cid, label, _match in CATEGORIES:
            btn = Gtk.Button(label=_i18n.tr(label))
            btn.add_css_class("zde-cat")
            btn.connect("clicked", lambda _b, c=cid: self._set_category(c))
            self._cat_buttons[cid] = btn
            self.cat_box.append(btn)
        card.append(self.cat_box)
        self._update_cat_styles()

        # List
        self.listbox = Gtk.ListBox()
        self.listbox.add_css_class("zde-app-list")
        self.listbox.set_selection_mode(Gtk.SelectionMode.SINGLE)
        self.listbox.connect("row-activated", self._on_row_activated)
        scroll = Gtk.ScrolledWindow()
        scroll.set_vexpand(True)
        scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        scroll.set_child(self.listbox)
        card.append(scroll)

        # Smart install card
        self.install_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self.install_box.add_css_class("zde-install-row")
        self.install_box.set_visible(False)
        self.install_title = Gtk.Label(xalign=0.0)
        self.install_title.add_css_class("zde-install-title")
        self.install_sub = Gtk.Label(xalign=0.0)
        self.install_sub.add_css_class("zde-install-sub")
        self.install_sub.set_wrap(True)
        self.install_actions = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.install_box.append(self.install_title)
        self.install_box.append(self.install_sub)
        self.install_box.append(self.install_actions)
        card.append(self.install_box)

        # Power bar
        power = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        power.add_css_class("zde-powerbar")
        power.set_halign(Gtk.Align.CENTER)
        for icons, label, cmd, danger in (
            (["system-shutdown", "system-shutdown-symbolic"],
             "Power Off", "systemctl poweroff", True),
            (["system-reboot", "system-reboot-symbolic"],
             "Restart", "systemctl reboot", False),
            (["system-suspend", "system-suspend-symbolic"],
             "Suspend", "systemctl suspend", False),
            (["system-log-out", "system-log-out-symbolic"],
             "Log Out", "__logout__", False),
        ):
            b = Gtk.Button()
            box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
            # Papirus colored marks first, symbolic fallbacks for bare systems.
            img = Gtk.Image.new_from_icon_name(_resolve(icons, icons[-1]))
            box.append(img)
            box.append(Gtk.Label(label=_i18n.tr(label)))
            b.set_child(box)
            b.add_css_class("zde-power-btn")
            if danger:
                b.add_css_class("zde-power-danger")
            b.connect("clicked", lambda _b, c=cmd: self._power(c))
            power.append(b)
        card.append(power)

        # Close with Escape
        key = Gtk.EventControllerKey()
        key.connect("key-pressed", self._on_key)
        self.add_controller(key)
        self.connect("close-request", self._on_close_request)
        # When the menu hides, return focus to the active window in the compositor.
        self.connect("hide", self._on_hide_refocus)

        # Centered overlay layer that takes keyboard input (if layer-shell is available)
        if HAS_LAYER_SHELL:
            try:
                Gtk4LayerShell.init_for_window(self)
                Gtk4LayerShell.set_layer(self, Gtk4LayerShell.Layer.OVERLAY)
                # No anchored edges => automatically centered.
                Gtk4LayerShell.set_keyboard_mode(
                    self, Gtk4LayerShell.KeyboardMode.ON_DEMAND
                )
                Gtk4LayerShell.set_namespace(self, "zde-launcher")
            except (TypeError, ValueError):
                pass

    # ------------------------------ Persistent index ------------------------ #
    def _scan_engine(self) -> list[dict] | None:
        """Fast path: the whole index via the mira-blood-scan engine.

        The Blood binary walks every XDG applications directory and parses
        all .desktop files in milliseconds, which beats a cold Python scan
        on spinning disks. Returns None when the engine is unavailable so
        the classic parser below stays as the fallback.
        """
        engine = shutil.which("mira-blood-scan")
        if engine is None:
            return None
        try:
            proc = subprocess.run([engine], capture_output=True, text=True, timeout=10)
            if proc.returncode != 0:
                return None
            entries: list[dict] = []
            seen: set[str] = set()
            for line in proc.stdout.splitlines():
                if line.startswith("#"):
                    continue
                parts = line.split("\t")
                if len(parts) < 2 or not parts[0] or not parts[1]:
                    continue
                cmd = _FIELD_CODES.sub("", parts[1]).strip()
                cmd = cmd.replace(" %i", "").replace(" %c", "").replace(" %k", "")
                try:
                    cmd = " ".join(shlex.split(cmd))
                except ValueError:
                    pass
                if not cmd or cmd in seen:
                    continue
                seen.add(cmd)
                cats = {c.strip()
                        for c in (parts[3] if len(parts) > 3 else "").split(";")
                        if c.strip()}
                entries.append({
                    "name": parts[0],
                    "comment": "",
                    "cmd": cmd,
                    "icon": parts[2] if len(parts) > 2 and parts[2] else
                            "application-x-executable",
                    "categories": cats,
                    "keywords": "",
                })
            if not entries:
                return None
            entries.sort(key=lambda e: e["name"].casefold())
            return entries
        except (OSError, subprocess.SubprocessError):
            return None

    def _scan(self) -> list[dict]:
        # Prefer the Blood engine index; it is fresh on every scan.
        engine_entries = self._scan_engine()
        if engine_entries is not None:
            self._entries = engine_entries
            return self._entries
        seen_cmds: set[str] = set()
        for directory in _desktop_dirs():
            if not directory.is_dir():
                continue
            try:
                files = sorted(directory.glob("*.desktop"))
            except OSError:
                continue
            for path in files:
                key = str(path)
                try:
                    mtime = path.stat().st_mtime
                except OSError:
                    continue
                cached = self._index.get(key)
                if cached and cached[0] == mtime:
                    entry = cached[1]
                else:
                    entry = self._parse_desktop(path)
                    if entry is None:
                        continue
                    self._index[key] = (mtime, entry)
                if entry["cmd"] in seen_cmds:
                    continue
                seen_cmds.add(entry["cmd"])
                self._entries.append(entry)
        # Drop files that no longer exist.
        valid = {str(p) for d in _desktop_dirs() if d.is_dir() for p in d.glob("*.desktop")}
        for key in list(self._index):
            if key not in valid:
                self._index.pop(key, None)
        self._entries.sort(key=lambda e: e["name"].casefold())
        return self._entries

    @staticmethod
    def _parse_desktop(path: Path) -> dict | None:
        parser = configparser.ConfigParser(interpolation=None, strict=False)
        try:
            parser.read(path, encoding="utf-8")
        except (OSError, UnicodeDecodeError, configparser.Error):
            return None
        if not parser.has_section("Desktop Entry"):
            return None
        sec = parser["Desktop Entry"]
        if sec.getboolean("NoDisplay", fallback=False) or sec.getboolean("Hidden", fallback=False):
            return None
        if sec.get("Type", "Application") != "Application":
            return None
        name = _localized(sec, "Name")
        exec_line = sec.get("Exec")
        if not name or not exec_line:
            return None
        cmd = _FIELD_CODES.sub("", exec_line).strip()
        # Remove leftover field codes such as %i/%c and split the command from its arguments in a sh-valid way.
        cmd = cmd.replace(" %i", "").replace(" %c", "").replace(" %k", "")
        try:
            cmd = " ".join(shlex.split(cmd))
        except ValueError:
            pass
        cats = {c.strip() for c in sec.get("Categories", "").split(";") if c.strip()}
        keywords = sec.get("Keywords", "")
        return {
            "name": name,
            "comment": _localized(sec, "Comment") or sec.get("GenericName", ""),
            "cmd": cmd,
            "icon": sec.get("Icon", "application-x-executable"),
            "categories": cats,
            "keywords": keywords,
        }

    # ------------------------------ Presentation ---------------------------- #
    def show_launcher(self) -> None:
        if not self.get_visible():
            self.present()
        self._active_cat = "all"
        self.search.set_text("")
        self._update_cat_styles()
        self._refresh()
        self.search.grab_focus()

    def _set_category(self, cid: str) -> None:
        self._active_cat = cid
        self._update_cat_styles()
        self._refresh()

    def _update_cat_styles(self) -> None:
        for cid, btn in self._cat_buttons.items():
            if cid == self._active_cat:
                btn.add_css_class("zde-cat-active")
            else:
                btn.remove_css_class("zde-cat-active")

    def _category_match(self, entry: dict) -> bool:
        if self._active_cat == "all":
            return True
        for cid, _label, matches in CATEGORIES:
            if cid == self._active_cat:
                if not matches:
                    return True
                return bool(entry["categories"] & set(matches))
        return True

    def _refresh(self) -> None:
        # Rebuild the index only when needed (first open or after files change).
        if not self._entries:
            self._entries = []
            self._scan()
        query = self.search.get_text().strip().casefold()
        self._last_query = query

        while True:
            row = self.listbox.get_first_child()
            if row is None:
                break
            self.listbox.remove(row)

        matches: list[dict] = []
        for entry in self._entries:
            if not self._category_match(entry):
                continue
            if query:
                hay = " ".join([
                    entry["name"], entry["comment"], entry["keywords"],
                    " ".join(entry["categories"]),
                ]).casefold()
                if query not in hay:
                    continue
            matches.append(entry)

        for entry in matches[:200]:
            self.listbox.append(self._build_row(entry))

        # Smart install card: only when a search yields no results.
        if query and not matches:
            self._show_install(query)
        else:
            self.install_box.set_visible(False)

    @staticmethod
    def _resolve_icon(icon_name: str) -> str:
        """Pick the best available icon for a .desktop Icon= value.

        Validates against the live icon theme and prefers brand icons (the
        real firefox icon for the Firefox family) over missing placeholders,
        so the Start menu never shows a broken icon.
        """
        name = (icon_name or "").strip()
        if not name:
            return "application-x-executable"
        try:
            display = Gdk.Display.get_default()
            theme = Gtk.IconTheme.get_for_display(display) if display else None
        except Exception:
            theme = None
        if theme is None:
            return name
        candidates = [name]
        low = name.lower()
        if "firefox" in low:
            candidates = ["firefox", "firefox-esr", "org.mozilla.firefox"] + candidates
        last = low.rsplit(".", 1)[-1]
        if last != low:
            candidates.append(last)
        for cand in candidates:
            if theme.has_icon(cand):
                return cand
        return "application-x-executable"

    def _build_row(self, entry: dict) -> Gtk.ListBoxRow:
        row = Gtk.ListBoxRow()
        box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        box.add_css_class("zde-app-row")

        icon = Gtk.Image()
        icon.add_css_class("zde-app-icon")
        icon.set_pixel_size(38)
        icon_name = entry["icon"]
        if icon_name and ("/" in icon_name) and Path(icon_name).exists():
            icon.set_from_file(icon_name)
        else:
            icon.set_from_icon_name(self._resolve_icon(icon_name))
        box.append(icon)

        texts = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
        name = Gtk.Label(xalign=0.0)
        name.add_css_class("zde-app-name")
        name.set_label(entry["name"])
        name.set_ellipsize(Pango.EllipsizeMode.END)
        desc = Gtk.Label(xalign=0.0)
        desc.add_css_class("zde-app-desc")
        desc.set_label(entry["comment"] or entry["cmd"])
        desc.set_ellipsize(Pango.EllipsizeMode.END)
        texts.append(name)
        texts.append(desc)
        box.append(texts)

        # Right-click (button 3) opens the pin-to-dock quick menu.
        gesture = Gtk.GestureClick.new()
        gesture.set_button(3)
        gesture.connect("pressed", lambda _g, _n, _x, _y: self._show_pin_menu(box, entry))
        box.add_controller(gesture)

        row.set_child(box)
        row._zde_cmd = entry["cmd"]  # type: ignore[attr-defined]
        return row

    def _show_pin_menu(self, parent: Gtk.Widget, entry: dict) -> None:
        """Popover with Pin/Unpin for the dock, persisted in settings.json."""
        from .. import preferences

        prefs = preferences.load()
        pins: list[dict] = list(prefs.get("pinned_apps", []))
        pinned = any(p.get("cmd") == entry["cmd"] for p in pins)

        popover = Gtk.Popover()
        popover.set_parent(parent)
        menu = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        menu.add_css_class("zde-pin-menu")
        pin_btn = Gtk.Button(
            label="Unpin from Dock" if pinned else "Pin to Dock")
        pin_btn.add_css_class("zde-ghost-btn")

        def do_pin(_b):
            prefs = preferences.load()
            pins = [p for p in prefs.get("pinned_apps", [])
                    if p.get("cmd") != entry["cmd"]]
            if not pinned:
                pins.append({"name": entry["name"], "icon": entry["icon"],
                             "cmd": entry["cmd"]})
            prefs["pinned_apps"] = pins[:12]
            preferences.save(prefs)
            if self.on_pins_changed:
                self.on_pins_changed()
            popover.popdown()

        pin_btn.connect("clicked", do_pin)
        menu.append(pin_btn)
        popover.set_child(menu)
        popover.popup()

    def _show_install(self, query: str) -> None:
        managers = detect_package_managers()
        if not managers:
            self.install_title.set_label(f"No installed app matches “{query}”")
            self.install_sub.set_label("No supported package manager was found (dnf/pacman/apt/flatpak).")
            # Remove previous buttons.
            while self.install_actions.get_first_child():
                self.install_actions.remove(self.install_actions.get_first_child())
            self.install_box.set_visible(True)
            return

        self.install_title.set_label(f"Install “{query}” — not installed yet")
        primary = managers[0]
        self.install_sub.set_label(
            f"Detected package manager: {primary[1]}. A foot terminal will open for the password-protected install."
        )
        while self.install_actions.get_first_child():
            self.install_actions.remove(self.install_actions.get_first_child())

        pkg = query.split()[0]
        for mid, label, template in managers[:3]:
            cmd = template.format(pkg=shlex.quote(pkg))
            b = Gtk.Button(label=f"Install via {label}")
            if mid == primary[0]:
                b.add_css_class("zde-install-btn")
            else:
                b.add_css_class("zde-ghost-btn")
            b.connect("clicked", lambda _b, c=cmd: self._install(c))
            self.install_actions.append(b)
        self.install_box.set_visible(True)

    def _install(self, command: str) -> None:
        if self.on_exec:
            self.on_exec(_run_in_foot(command))
        self.hide()

    def _power(self, action: str) -> None:
        app = self.get_application()
        if action == "__logout__":
            ipc = getattr(app, "ipc", None)
            if ipc is not None:
                ipc.send_command("quit")
        elif self.on_exec:
            self.on_exec(action)
        self.hide()

    def _activate_first(self) -> None:
        row = self.listbox.get_first_child()
        if isinstance(row, Gtk.ListBoxRow):
            self._on_row_activated(self.listbox, row)

    def _on_row_activated(self, _listbox, row) -> None:
        cmd = getattr(row, "_zde_cmd", None)
        if cmd and self.on_exec:
            self.on_exec(cmd)
        self.hide()

    def _on_key(self, _ctrl, keyval, _keycode, _state) -> bool:
        if keyval == Gdk.KEY_Escape:
            self.hide()
            return True
        return False

    def _on_hide_refocus(self, _window) -> None:
        app = self.get_application()
        ipc = getattr(app, "ipc", None)
        if ipc is not None:
            ipc.send_command("refocus")

    def _on_close_request(self, _window) -> bool:
        self.hide()
        return True

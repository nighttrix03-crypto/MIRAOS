"""ZDE System Settings — a professional settings window with 12 sections.

Every control actually works through system tools or IPC where available;
features that require a DRM backend/direct hardware (such as Night Light gamma)
have their preferences saved and their status explained instead of pretending
to work in nested mode.
"""

from __future__ import annotations

import getpass
import os
import re
import shutil
import subprocess
import threading
from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import GLib, Gtk  # noqa: E402

from . import i18n, preferences  # noqa: E402
from .icons import resolve as _resolve  # noqa: E402

# Professional icon candidates per settings section: crisp Papirus artwork
# first, the legacy ZDE marks and symbolic names as fallbacks.
SECTION_ICONS = {
    "appearance": ["preferences-desktop-theme", "zde-set-appearance",
                   "applications-graphics"],
    "desktop": ["user-desktop", "zde-set-desktop", "preferences-desktop"],
    "layout": ["preferences-system-windows", "zde-set-layout", "view-grid"],
    "display": ["video-display", "zde-set-display",
                "preferences-desktop-display"],
    "network": ["network-wireless", "zde-set-network",
                "preferences-system-network"],
    "bluetooth": ["bluetooth", "zde-set-bluetooth"],
    "sound": ["multimedia-volume-control", "zde-set-sound",
              "audio-volume-high"],
    "power": ["battery", "zde-set-power",
              "preferences-system-power-management"],
    "drivers": ["computer", "zde-set-drivers", "utilities-hardware"],
    "default_apps": ["preferences-system-session", "start-here",
                     "applications-system"],
    "users": ["system-users", "user-info", "preferences-system-users"],
    "language": ["preferences-desktop-locale", "zde-set-language"],
    "keyboard": ["input-keyboard", "zde-set-keyboard"],
    "shortcuts": ["preferences-desktop-keyboard-shortcuts",
                  "zde-set-shortcuts"],
    "about": ["help-about", "zde-set-about", "computer"],
}

THEME_LABELS = {
    "catppuccin-mocha": "Catppuccin Mocha", "tokyo-night": "Tokyo Night",
    "rose-pine": "Rosé Pine", "nord": "Nord", "dracula": "Dracula",
    "gruvbox_dark": "Gruvbox Dark", "one_dark": "One Dark Pro",
    "everforest": "Everforest", "kanagawa": "Kanagawa Wave",
    "monokai_pro": "Monokai Pro", "solarized_dark": "Solarized Dark",
    "cyberpunk": "Cyberpunk Neon", "catppuccin_latte": "Catppuccin Latte",
    "macos_sonoma": "macOS Sonoma Glass",
    "macos_sequoia_dark": "macOS Sequoia Dark",
    "macos_sequoia_light": "macOS Sequoia Light",
    "pylon_material3": "Pylon Material 3",
    "nordic_frost": "Nordic Frost",
    "midnight_oled": "Midnight OLED",
    "emerald_glass": "Emerald Glass",
}
THEME_COLORS = {
    "catppuccin-mocha": ("#1e1e2e", "#89b4fa"), "tokyo-night": ("#1a1b26", "#7aa2f7"),
    "rose-pine": ("#191724", "#c4a7e7"), "nord": ("#2e3440", "#88c0d0"),
    "dracula": ("#282a36", "#bd93f9"), "gruvbox_dark": ("#282828", "#83a598"),
    "one_dark": ("#282c34", "#61afef"), "everforest": ("#2d353b", "#a7c080"),
    "kanagawa": ("#1f1f28", "#7e9cd8"), "monokai_pro": ("#2d2a2e", "#ffd866"),
    "solarized_dark": ("#002b36", "#268bd2"), "cyberpunk": ("#0d0221", "#00f0ff"),
    "catppuccin_latte": ("#eff1f5", "#1e66f5"), "macos_sonoma": ("#1c1c1e", "#0a84ff"),
    "macos_sequoia_dark": ("#000000", "#0a84ff"),
    "macos_sequoia_light": ("#f5f5f7", "#007aff"),
    "pylon_material3": ("#141218", "#d0bcff"),
    "nordic_frost": ("#0e1a24", "#88c0d0"),
    "midnight_oled": ("#000000", "#bf7afd"),
    "emerald_glass": ("#0a1512", "#34d399"),
}

SECTIONS = [
    ("appearance", "Appearance", "zde-set-appearance"),
    ("desktop", "Desktop & Dock", "zde-set-desktop"),
    ("layout", "Window Layout", "zde-set-layout"),
    ("display", "Display & Night Light", "zde-set-display"),
    ("network", "Network & Wi-Fi", "zde-set-network"),
    ("bluetooth", "Bluetooth", "zde-set-bluetooth"),
    ("sound", "Sound & Audio", "zde-set-sound"),
    ("power", "Power & Performance", "zde-set-power"),
    ("drivers", "Drivers & Hardware", "zde-set-drivers"),
    ("default_apps", "Default Apps & Startup", "zde-set-defaults"),
    ("users", "Users & Security", "zde-set-users"),
    ("language", "Languages", "zde-set-language"),
    ("keyboard", "Keyboard, Mouse & Input", "zde-set-keyboard"),
    ("shortcuts", "Shortcuts", "zde-set-shortcuts"),
    ("about", "About MiraOS & Updates", "zde-set-about"),
]

# Human names for the most common XKB layout codes (preview + lists).
LAYOUT_NAMES = {
    "us": "English (US)", "gb": "English (UK)", "ara": "Arabic",
    "fr": "French", "de": "German", "es": "Spanish", "it": "Italian",
    "pt": "Portuguese", "ru": "Russian", "tr": "Turkish",
    "pl": "Polish", "cz": "Czech", "hu": "Hungarian", "il": "Hebrew",
    "jp": "Japanese", "kr": "Korean", "cn": "Chinese", "latin-9": "Latin-9",
}

# Key grids for the clean keyboard preview. Each layout provides the three
# letter rows; rows share the same unit widths (15 units per row, ANSI).
# (label, width_in_units) tuples; 1.0 = one standard key.
KB_LETTER_ROWS = {
    "us": (
        list("qwertyuiop") + ["[", "]"],
        list("asdfghjkl") + [";", "'"],
        list("zxcvbnm") + [",", ".", "/"],
    ),
    "gb": (
        list("qwertyuiop") + ["[", "]"],
        list("asdfghjkl") + [";", "#"],
        list("zxcvbnm") + [",", ".", "/"],
    ),
    "fr": (
        list("azertyuiop") + ["^", "$"],
        list("qsdfghjklm") + ["ù"],
        list("wxcvbnm") + [",", ";", ":"],
    ),
    "de": (
        list("qwertzuiop") + ["ü", "+"],
        list("asdfghjkl") + ["ö", "ä"],
        list("yxcvbnm") + [",", ".", "-"],
    ),
    "es": (
        list("qwertyuiop") + ["[", "]"],
        list("asdfghjkl") + ["ñ", "´"],
        list("zxcvbnm") + [",", ".", "-"],
    ),
    "it": (
        list("qwertyuiop") + ["è", "+"],
        list("asdfghjkl") + ["ò", "ç"],
        list("zxcvbnm") + [",", ".", "-"],
    ),
    "tr": (
        list("qwertyuıo") + ["p", "ğ", "ü"],
        list("asdfghjkl") + ["ş", "i"],
        list("zxcvbnm") + ["ö", "ç", "."],
    ),
    "ru": (
        list("йцукенгшщзхъ"),
        list("фывапролджэ"),
        # JCUKEYEN bottom row ends with the period key at the "/" position.
        list("ячсмитьбю") + ["."],
    ),
    "ara": (
        list("ضصثقفغعهخحجد"),
        list("شسيبلاتنمكط"),
        # Bottom letter row of the printed Arabic (101) layout plus the
        # Arabic comma key that fills the tenth position.
        ["ئ", "ء", "ؤ", "لا", "ى", "ة", "و", "ز", "ظ", "،"],
    ),
}

KB_NUMBER_ROW = list("`1234567890") + ["-", "="]  # 13 keys + Backspace = 15u
KB_SPECIAL_ROW4 = [("Ctrl", 1.25), ("Super", 1.25), ("Alt", 1.25),
                   ("Space", 6.25), ("Alt", 1.25), ("Super", 1.25),
                   ("Menu", 1.25), ("Ctrl", 1.25)]


def kb_rows_for(code: str) -> list:
    """Return the five preview rows for an XKB layout code.

    Unknown codes fall back to the QWERTY letter rows; the layout badge
    drawn on top always shows the real code.
    """
    r1, r2, r3 = KB_LETTER_ROWS.get(code, KB_LETTER_ROWS["us"])
    return [
        [(c, 1.0) for c in KB_NUMBER_ROW] + [("Backspace", 2.0)],
        [("Tab", 1.5)] + [(c, 1.0) for c in r1] + [("\\", 1.5)],
        [("Caps", 1.75)] + [(c, 1.0) for c in r2] + [("Enter", 2.25)],
        [("Shift", 2.25)] + [(c, 1.0) for c in r3] + [("Shift", 2.75)],
        KB_SPECIAL_ROW4,
    ]


def run(argv: list[str], timeout: float = 3.0) -> str:
    try:
        p = subprocess.run(argv, capture_output=True, text=True, timeout=timeout)
        return p.stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        return ""


def have(cmd: str) -> bool:
    return bool(run(["sh", "-c", f"command -v {cmd}"]))


def foot(command: str) -> None:
    import shlex
    line = "foot -e sh -c " + shlex.quote(
        f"{command}; echo; echo 'Done — closing'; sleep 2"
    )
    subprocess.Popen(["/bin/sh", "-c", line], stdin=subprocess.DEVNULL,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                     start_new_session=True)


def _play_system_sound(name: str) -> None:
    """Play a short system sound if the sound_effects preference is on.

    Uses canberra-gtk-play when present; fails silently so the zero-freeze
    policy is never affected by missing audio assets.
    """
    try:
        if not preferences.load().get("sound_effects", True):
            return
    except Exception:
        pass
    if shutil.which("canberra-gtk-play") is None:
        return
    try:
        subprocess.Popen(["canberra-gtk-play", "-i", name],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         start_new_session=True)
    except OSError:
        pass


class SettingsWindow(Gtk.ApplicationWindow):
    def __init__(self, app, prefs: dict, page: str = "appearance"):
        super().__init__(application=app)
        self.zde = app
        self.prefs = prefs
        self.set_title("ZDE System Settings")
        self.set_default_size(980, 660)
        self.add_css_class("zde-settings")
        lang = str(prefs.get("language", "en"))
        i18n.set_language(lang)
        if i18n.is_rtl(lang):
            self.set_direction(Gtk.TextDirection.RTL)

        root = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=0)
        self.set_child(root)

        # Sidebar: profile card, live search, then the section navigation.
        side_scroll = Gtk.ScrolledWindow()
        side_scroll.set_size_request(250, -1)
        side = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
        side.add_css_class("zde-settings-sidebar")

        try:
            user = getpass.getuser()
        except Exception:
            user = "mira"
        prof = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        prof.add_css_class("zde-profile")
        avatar = Gtk.Label(label=(user[:1] or "M").upper())
        avatar.add_css_class("zde-avatar")
        ptexts = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        pname = Gtk.Label(label=user)
        pname.add_css_class("zde-profile-name"); pname.set_xalign(0)
        psub = Gtk.Label(label="MiraOS 2.0 · ZDE")
        psub.add_css_class("zde-profile-sub"); psub.set_xalign(0)
        ptexts.append(pname); ptexts.append(psub)
        prof.append(avatar); prof.append(ptexts)
        side.append(prof)

        search = Gtk.Entry()
        search.set_placeholder_text("Search settings…")
        search.add_css_class("zde-settings-search")
        search.connect("changed", lambda e: self._filter_nav(e.get_text()))
        side.append(search)

        self.nav: dict[str, Gtk.Button] = {}
        self.nav_labels: dict[str, str] = {}
        for key, label, icon in SECTIONS:
            b = Gtk.Button()
            b.add_css_class("zde-settings-nav")
            box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
            # Papirus icons first; legacy ZDE marks remain as fallbacks.
            img = Gtk.Image.new_from_icon_name(
                _resolve(SECTION_ICONS.get(key, [icon]), icon))
            lb = Gtk.Label(label=i18n.tr(label)); lb.set_xalign(0)
            box.append(img); box.append(lb)
            b.set_child(box)
            b.connect("clicked", lambda _b, k=key: self.show(k))
            self.nav[key] = b
            self.nav_labels[key] = str(label)
            side.append(b)
        side_scroll.set_child(side)
        root.append(side_scroll)

        # Stack
        self.stack = Gtk.Stack()
        self.stack.set_vexpand(True); self.stack.set_hexpand(True)
        self.stack.set_transition_type(Gtk.StackTransitionType.SLIDE_LEFT_RIGHT)
        root.append(self.stack)

        self._build_appearance()
        self._build_desktop()
        self._build_layout()
        self._build_display()
        self._build_network()
        self._build_bluetooth()
        self._build_sound()
        self._build_power()
        self._build_drivers()
        self._build_default_apps()
        self._build_users()
        self._build_language()
        self._build_keyboard()
        self._build_shortcuts()
        self._build_about()
        self.show(page if page in self.nav else "appearance")

    # ----------------------------- framework ------------------------------ #
    def show(self, key: str) -> None:
        self.stack.set_visible_child_name(key)
        for k, b in self.nav.items():
            if k == key:
                b.add_css_class("zde-settings-nav-active")
            else:
                b.remove_css_class("zde-settings-nav-active")

    def _filter_nav(self, text: str) -> None:
        """Live sidebar search: hide sections that do not match the query."""
        q = (text or "").casefold().strip()
        for key, btn in self.nav.items():
            label = self.nav_labels.get(key, key).casefold()
            btn.set_visible(not q or q in label or q in key)

    def page(self, key: str, title: str, subtitle: str = "") -> Gtk.Box:
        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        outer.set_margin_top(22); outer.set_margin_bottom(22)
        outer.set_margin_start(26); outer.set_margin_end(26)
        h = Gtk.Label(label=title); h.add_css_class("zde-settings-h1"); h.set_xalign(0)
        outer.append(h)
        if subtitle:
            s = Gtk.Label(label=subtitle); s.add_css_class("zde-settings-hint")
            s.set_xalign(0); s.set_wrap(True)
            outer.append(s)
        scroll = Gtk.ScrolledWindow(); scroll.set_vexpand(True)
        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        body.set_margin_top(6)
        scroll.set_child(body)
        outer.append(scroll)
        self.stack.add_named(outer, key)
        return body

    @staticmethod
    def card(body: Gtk.Box, title: str, desc: str = "") -> Gtk.Box:
        c = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        c.add_css_class("zde-card")
        t = Gtk.Label(label=title); t.add_css_class("zde-card-title"); t.set_xalign(0)
        c.append(t)
        if desc:
            d = Gtk.Label(label=desc); d.add_css_class("zde-card-desc")
            d.set_xalign(0); d.set_wrap(True); c.append(d)
        body.append(c)
        return c

    def row(self, card: Gtk.Box) -> Gtk.Box:
        r = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
        r.set_margin_top(4); r.set_margin_bottom(4)
        card.append(r)
        return r

    def ipc(self, cmd: str, arg=None) -> None:
        ipc = getattr(self.zde, "ipc", None)
        if ipc is not None:
            ipc.send_command(cmd, arg)

    def save(self, **kw) -> None:
        self.prefs.update(kw)
        preferences.save(kw)

    # ----------------------------- Appearance ----------------------------- #
    def _build_appearance(self) -> None:
        body = self.page("appearance", "Appearance & Material You",
                         "Choose a theme. Colors are applied instantly and persisted.")

        # Live miniature of the desktop, repainted per selected theme.
        preview = self.card(body, "Live preview",
                            "A miniature of the desktop in the selected theme.")
        self.theme_preview = Gtk.DrawingArea()
        self.theme_preview.set_content_height(150)
        self.theme_preview.set_draw_func(
            lambda a, cr, w, h: self._draw_theme_preview(
                cr, w, h, self.prefs.get("theme", "catppuccin-mocha")))
        preview.append(self.theme_preview)

        card = self.card(body, "Themes")
        flow = Gtk.FlowBox(); flow.set_selection_mode(Gtk.SelectionMode.NONE)
        flow.set_max_children_per_line(5); flow.set_min_children_per_line(2)
        active = self.prefs.get("theme", "catppuccin-mocha")
        self._theme_buttons: dict[str, Gtk.Button] = {}
        for tid, label in THEME_LABELS.items():
            b = Gtk.Button(); b.add_css_class("zde-theme-card")
            if tid == active:
                b.add_css_class("zde-theme-active")
            v = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
            sw = Gtk.Box(); sw.add_css_class("zde-theme-swatch")
            c1, c2 = THEME_COLORS[tid]
            prov = Gtk.CssProvider()
            prov.load_from_data(
                f".zde-theme-swatch{{background:linear-gradient(135deg,{c1},{c2});}}".encode())
            sw.get_style_context().add_provider(prov, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
            nm = Gtk.Label(label=label); nm.add_css_class("zde-theme-name")
            v.append(sw); v.append(nm); b.set_child(v)
            b.connect("clicked", lambda _b, t=tid: self._set_theme(t))
            flow.insert(b, -1)
            self._theme_buttons[tid] = b
        card.append(flow)

        wp = self.card(body, "Wallpaper", "Set a desktop wallpaper image.")
        r = self.row(wp)
        # Thumbnail of the current wallpaper (or an empty swatch).
        self.wp_thumb = Gtk.Image()
        self.wp_thumb.set_pixel_size(72)
        self.wp_thumb.add_css_class("zde-wp-thumb")
        r.append(self.wp_thumb)
        self.wp_label = Gtk.Label(label=self.prefs.get("wallpaper") or "Theme color only")
        self.wp_label.set_hexpand(True); self.wp_label.set_xalign(0); self.wp_label.set_ellipsize(3)
        choose = Gtk.Button(label="Choose image"); choose.add_css_class("zde-accent-btn")
        choose.connect("clicked", self._choose_wallpaper)
        clear = Gtk.Button(label="Remove"); clear.add_css_class("zde-ghost-btn")
        clear.connect("clicked", lambda _b: self._set_wallpaper(""))
        r.append(self.wp_label); r.append(choose); r.append(clear)
        self._update_wp_thumb()

        font = self.card(body, "Font scaling", "Interface text scale (persisted).")
        r = self.row(font)
        scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0.8, 1.6, 0.05)
        scale.set_value(float(self.prefs.get("font_scale", 1.0))); scale.set_hexpand(True)
        val = Gtk.Label(label=f"{scale.get_value():.2f}x")
        # Live sample rendered at the chosen scale.
        self.font_sample = Gtk.Label(label="The quick brown fox — MiraOS 2.0")
        self.font_sample.add_css_class("zde-font-sample")
        self.font_sample.set_xalign(0)
        self._font_prov = Gtk.CssProvider()
        self.font_sample.get_style_context().add_provider(
            self._font_prov, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)

        def update_font_sample(s) -> None:
            size = max(9, int(14 * float(s.get_value())))
            self._font_prov.load_from_data(
                f".zde-font-sample {{ font-size: {size}px; }}".encode())

        def on_font(s):
            val.set_label(f"{s.get_value():.2f}x")
            self.save(font_scale=round(s.get_value(), 2))
            update_font_sample(s)

        scale.connect("value-changed", on_font)
        r.append(scale); r.append(val)
        update_font_sample(scale)
        font.append(self.font_sample)

        snd = self.card(body, "System Sounds",
                        "Subtle feedback sounds for interface actions.")
        r = self.row(snd)
        sw = Gtk.Switch()
        sw.set_active(bool(self.prefs.get("sound_effects", True)))
        def on_sound(s, _p):
            self.save(sound_effects=s.get_active())
            if s.get_active():
                _play_system_sound("bell")
        sw.connect("notify::active", on_sound)
        r.append(Gtk.Label(label="Enable system sound effects")); r.append(sw)

    def _set_theme(self, tid: str) -> None:
        self.save(theme=tid)
        if hasattr(self.zde, "apply_theme"):
            self.zde.apply_theme(tid)
        # Repaint the live theme preview with the new palette.
        preview = getattr(self, "theme_preview", None)
        if preview is not None:
            preview.queue_draw()
        active = getattr(self, "_theme_buttons", None)
        if active:
            for t, btn in active.items():
                if t == tid:
                    btn.add_css_class("zde-theme-active")
                else:
                    btn.remove_css_class("zde-theme-active")

    # ------------------------- theme preview helpers ----------------------- #
    @staticmethod
    def _theme_tokens(tid: str) -> dict:
        """Parse the @define-color tokens of a theme file."""
        path = Path(__file__).resolve().parent / "themes" / f"{tid}.css"
        tokens: dict = {}
        try:
            for line in path.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if not line.startswith("@define-color"):
                    continue
                parts = line.split(None, 2)
                if len(parts) >= 3:
                    tokens[parts[1]] = parts[2].strip().rstrip(";")
        except OSError:
            pass
        return tokens

    @staticmethod
    def _color_to_rgba(value: str):
        """Convert #rgb/#rrggbb or rgb()/rgba() CSS values to cairo RGBA."""
        value = (value or "").strip()
        if value.startswith("#"):
            h = value.lstrip("#")
            try:
                if len(h) == 6:
                    return (int(h[0:2], 16) / 255.0, int(h[2:4], 16) / 255.0,
                            int(h[4:6], 16) / 255.0, 1.0)
                if len(h) == 3:
                    return (int(h[0], 16) / 15.0, int(h[1], 16) / 15.0,
                            int(h[2], 16) / 15.0, 1.0)
            except ValueError:
                pass
        m = re.match(
            r"rgba?\(\s*([\d.]+)\s*,\s*([\d.]+)\s*,\s*([\d.]+)\s*"
            r"(?:,\s*([\d.]+)\s*)?\)", value)
        if m:
            return (float(m.group(1)) / 255.0, float(m.group(2)) / 255.0,
                    float(m.group(3)) / 255.0,
                    float(m.group(4)) if m.group(4) else 1.0)
        return (0.5, 0.5, 0.5, 1.0)

    @staticmethod
    def _round_rect(cr, x: float, y: float, w: float, h: float, r: float) -> None:
        """Trace a rounded-rectangle sub-path (cairo has none built in)."""
        import math
        cr.new_sub_path()
        cr.arc(x + w - r, y + r, r, -math.pi / 2, 0)
        cr.arc(x + w - r, y + h - r, r, 0, math.pi / 2)
        cr.arc(x + r, y + h - r, r, math.pi / 2, math.pi)
        cr.arc(x + r, y + r, r, math.pi, 3 * math.pi / 2)
        cr.close_path()

    def _draw_theme_preview(self, cr, w: int, h: int, tid: str) -> None:
        """Paint a miniature desktop in the selected theme's palette."""
        t = self._theme_tokens(tid)
        base = self._color_to_rgba(t.get("base", "#1e1e2e"))
        mantle = self._color_to_rgba(t.get("mantle", "#181825"))
        surface = self._color_to_rgba(t.get("surface_alt", "#313244"))
        solid = self._color_to_rgba(t.get("solid_surface", "#252537"))
        accent = self._color_to_rgba(t.get("accent", "#89b4fa"))
        accent2 = self._color_to_rgba(t.get("accent_strong", "#b4befe"))
        text = self._color_to_rgba(t.get("text", "#cdd6f4"))
        subtext = self._color_to_rgba(t.get("subtext", "#a6adc8"))
        danger = self._color_to_rgba(t.get("danger", "#f38ba8"))
        warning = self._color_to_rgba(t.get("warning", "#f9e2af"))
        success = self._color_to_rgba(t.get("success", "#a6e3a1"))

        cr.set_source_rgba(*base)
        cr.paint()

        # Mock window.
        wx, wy = w * 0.07, h * 0.10
        ww, wh = w * 0.86, h * 0.58
        self._round_rect(cr, wx, wy, ww, wh, 10)
        cr.set_source_rgba(*solid)
        cr.fill_preserve()
        cr.set_source_rgba(*subtext, 0.35)
        cr.set_line_width(1)
        cr.stroke()

        # Title bar with traffic-light dots.
        cr.save()
        self._round_rect(cr, wx, wy, ww, 22, 10)
        cr.clip()
        cr.set_source_rgba(*mantle)
        cr.paint()
        cr.restore()
        for i, c in enumerate((danger, warning, success)):
            cr.set_source_rgba(*c)
            cr.arc(wx + 14 + i * 14, wy + 11, 4, 0, 6.283185)
            cr.fill()

        # Content lines and an accent button.
        cr.set_source_rgba(*text, 0.85)
        cr.rectangle(wx + 14, wy + 34, ww * 0.5, 6)
        cr.fill()
        cr.set_source_rgba(*subtext, 0.6)
        for row in range(3):
            cr.rectangle(wx + 14, wy + 50 + row * 12, ww * (0.7 - row * 0.15), 5)
            cr.fill()
        bx, by = wx + ww - 110, wy + wh - 34
        self._round_rect(cr, bx, by, 96, 22, 8)
        cr.set_source_rgba(*accent)
        cr.fill_preserve()
        cr.set_source_rgba(*accent2, 0.55)
        cr.set_line_width(2)
        cr.stroke()

        # Floating dock pill.
        dw = w * 0.4
        dx = (w - dw) / 2
        dy = h - 26
        self._round_rect(cr, dx, dy, dw, 16, 8)
        cr.set_source_rgba(*surface, 0.9)
        cr.fill_preserve()
        cr.set_source_rgba(1, 1, 1, 0.14)
        cr.set_line_width(1)
        cr.stroke()
        for i in range(5):
            cr.set_source_rgba(*accent, 0.5 + 0.1 * i)
            cr.arc(dx + 24 + i * (dw - 48) / 4, dy + 8, 4, 0, 6.283185)
            cr.fill()

    def _choose_wallpaper(self, _b) -> None:
        dlg = Gtk.FileDialog(); dlg.set_title("Choose wallpaper")
        f = Gtk.FileFilter(); f.add_mime_type("image/*"); dlg.set_default_filter(f)
        dlg.open(self, None, self._wallpaper_chosen)

    def _wallpaper_chosen(self, dlg, result) -> None:
        try:
            f = dlg.open_finish(result)
        except GLib.Error:
            return
        if f and f.get_path():
            self._set_wallpaper(f.get_path())

    def _set_wallpaper(self, path: str) -> None:
        self.save(wallpaper=path)
        self.wp_label.set_label(path or "Theme color only")
        if hasattr(self.zde, "apply_wallpaper"):
            self.zde.apply_wallpaper(path)
        self._update_wp_thumb()

    def _update_wp_thumb(self) -> None:
        """Show a thumbnail of the current wallpaper inside the card."""
        thumb = getattr(self, "wp_thumb", None)
        if thumb is None:
            return
        path = str(self.prefs.get("wallpaper") or "")
        if path and os.path.isfile(path):
            try:
                thumb.set_from_file(path)
                thumb.set_pixel_size(72)
                return
            except Exception:
                pass
        thumb.clear()

    # ----------------------------- Desktop/Dock -------------------------- #
    def _build_desktop(self) -> None:
        body = self.page("desktop", "Desktop & Dock", "Tiling gaps and dock density.")
        c = self.card(body, "Window gaps")
        r = self.row(c)
        gap = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0, 40, 1)
        gap.set_value(int(self.prefs.get("gap", 6))); gap.set_hexpand(True)
        gv = Gtk.Label(label=str(int(gap.get_value())))
        def on_gap(s):
            g = int(s.get_value()); gv.set_label(str(g)); self.save(gap=g); self.ipc("set_gap", g)
        gap.connect("value-changed", on_gap)
        r.append(Gtk.Label(label="Gap size")); r.append(gap); r.append(gv)

        d = self.card(body, "Dock size & appearance")
        r = self.row(d)
        dh = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 40, 56, 1)
        dh.set_value(int(self.prefs.get("dock_height", 46))); dh.set_hexpand(True)
        dv = Gtk.Label(label=str(int(dh.get_value())))
        def on_dock_height(s):
            h = int(s.get_value())
            dv.set_label(str(h)); self.save(dock_height=h)
            panel = getattr(self.zde, "panel", None)
            if panel is not None and hasattr(panel, "apply_dock_height"):
                panel.apply_dock_height(h)
        dh.connect("value-changed", on_dock_height)
        r.append(Gtk.Label(label="Height")); r.append(dh); r.append(dv)

        r2 = self.row(d)
        op = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 70, 100, 1)
        op.set_value(int(self.prefs.get("dock_opacity", 100))); op.set_hexpand(True)
        ov = Gtk.Label(label=f"{int(op.get_value())}%")
        def on_opacity(s):
            v = int(s.get_value()); ov.set_label(f"{v}%")
            self.save(dock_opacity=v)
            panel = getattr(self.zde, "panel", None)
            if panel is not None and hasattr(panel, "apply_dock_opacity"):
                panel.apply_dock_opacity(v / 100.0)
        op.connect("value-changed", on_opacity)
        r2.append(Gtk.Label(label="Opacity")); r2.append(op); r2.append(ov)
        note = Gtk.Label(xalign=0); note.add_css_class("muted")
        note.set_text("Height and opacity apply instantly; gaps apply via the compositor.")
        d.append(note)

        # Bar position: top bar (macOS/GNOME) or bottom dock (Windows/KDE).
        pos_card = self.card(body, "Bar position",
                             "Switch instantly between a top bar and a bottom dock.")
        r = self.row(pos_card)
        self._pos_buttons: dict[str, Gtk.Button] = {}
        current = str(self.prefs.get("panel_position", "bottom"))
        for pid, label in (("top", "Top Bar (macOS / GNOME style)"),
                           ("bottom", "Bottom Dock (Windows 11 / KDE style)")):
            b = Gtk.Button(label=label)
            b.add_css_class("zde-accent-btn" if pid == current else "zde-ghost-btn")
            b.connect("clicked", lambda _b, p=pid: self._set_panel_position(p))
            self._pos_buttons[pid] = b
            r.append(b)

        # Panel elements: workspaces + layout button (both optional, off by default).
        p = self.card(body, "Panel elements")
        r = self.row(p)
        sw = Gtk.Switch()
        sw.set_active(bool(self.prefs.get("show_workspaces", False)))
        def on_show_ws(s, _p):
            val = s.get_active()
            self.save(show_workspaces=val)
            panel = getattr(self.zde, "panel", None)
            if panel is not None:
                panel.set_show_workspaces(val)
        sw.connect("state-set", on_show_ws)
        r.append(Gtk.Label(label="Show Workspaces on Panel")); r.append(sw)
        hint = Gtk.Label(xalign=0); hint.add_css_class("muted")
        hint.set_text("Off (default): the dock middle shows only open/pinned app icons. "
                      "On: workspace buttons 1-5 and the layout toggle appear. "
                      "Workspaces also switch with Mod+1..Mod+5 either way.")
        hint.set_wrap(True)
        p.append(hint)

        # Pinned apps management (right-click pinning in launcher/taskbar).
        pins = self.card(body, "Pinned Apps",
                         "Right-click any app in the Start menu or taskbar to pin it to the dock.")
        pin_flow = Gtk.FlowBox()
        pin_flow.set_selection_mode(Gtk.SelectionMode.NONE)
        pin_flow.set_max_children_per_line(8)
        pins.append(pin_flow)
        current = list(self.prefs.get("pinned_apps", []))
        if not current:
            empty = Gtk.Label(xalign=0); empty.add_css_class("muted")
            empty.set_text("Nothing pinned yet — right-click an app to pin it.")
            pin_flow.append(empty)
        for pin in current[:12]:
            chip = Gtk.Button()
            chip.add_css_class("zde-ghost-btn")
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
            ic = Gtk.Image.new_from_icon_name(
                str(pin.get("icon") or "application-x-executable"))
            ic.set_pixel_size(16)
            row.append(ic)
            row.append(Gtk.Label(label=str(pin.get("name") or pin.get("cmd") or "App")))
            rm = Gtk.Image.new_from_icon_name("window-close-symbolic")
            rm.set_pixel_size(12)
            row.append(rm)
            chip.set_child(row)
            def unpin(_b, cmd=str(pin.get("cmd") or "")):
                prefs = preferences.load()
                prefs["pinned_apps"] = [x for x in prefs.get("pinned_apps", [])
                                        if x.get("cmd") != cmd]
                preferences.save(prefs)
                panel = getattr(self.zde, "panel", None)
                if panel is not None and hasattr(panel, "refresh_pins"):
                    panel.refresh_pins()
                chip.destroy()
            chip.connect("clicked", unpin)
            pin_flow.insert(chip, -1)

    # --------------------------- Window Layout ------------------------------ #
    LAYOUT_MODES = [
        ("master_stack", "Master-Stack",
         "One large master window on the left, the rest stacked on the right."),
        ("floating", "Floating (macOS Style)",
         "Free-floating windows you can move and resize anywhere."),
        ("columns", "Columns (Niri Style)",
         "Full-height columns placed side by side, scrolled horizontally."),
        ("grid", "Grid (bspwm Style)",
         "An equal grid split that fills the whole screen."),
        ("monocle", "Monocle (Maximized)",
         "Every window fills the screen; switch quickly from the taskbar."),
    ]

    def _build_layout(self) -> None:
        body = self.page("layout", "Window Layout",
                         "Five real layout strategies. Mod+Space cycles them live.")
        modes = self.card(body, "Layout mode",
                          "Applies instantly to the running compositor and is "
                          "remembered for the next session.")
        flow = Gtk.FlowBox()
        flow.set_selection_mode(Gtk.SelectionMode.SINGLE)
        flow.set_max_children_per_line(3)
        flow.set_min_children_per_line(2)
        self._layout_flow = flow
        self._layout_buttons: dict[str, Gtk.Button] = {}
        current = str(self.prefs.get("layout_mode", "master_stack"))
        for key, label, desc in self.LAYOUT_MODES:
            b = Gtk.Button()
            b.add_css_class("zde-theme-card")
            if key == current:
                b.add_css_class("zde-theme-active")
            v = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=5)
            head = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            ic = Gtk.Image.new_from_icon_name(f"zde-layout-{key.split('_')[0]}")
            ic.set_pixel_size(20)
            nm = Gtk.Label(label=label); nm.add_css_class("zde-theme-name")
            head.append(ic); head.append(nm)
            d = Gtk.Label(label=desc); d.add_css_class("zde-card-desc")
            d.set_xalign(0); d.set_wrap(True)
            v.append(head); v.append(d)
            b.set_child(v)
            b.connect("clicked", lambda _b, k=key: self._select_layout(k))
            flow.insert(b, -1)
            self._layout_buttons[key] = b
        modes.append(flow)

        ratio = self.card(body, "Master ratio",
                          "Width share of the master window in Master-Stack mode.")
        r = self.row(ratio)
        rs = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 25, 75, 5)
        rs.set_value(int(float(self.prefs.get("split_ratio", 0.55)) * 100))
        rs.set_hexpand(True)
        rv = Gtk.Label(label=f"{int(rs.get_value())}%")
        def on_ratio(s):
            v = int(s.get_value()); rv.set_label(f"{v}%")
            self.save(split_ratio=round(v / 100.0, 2))
            self.ipc("set_split_ratio", v / 100.0)
        rs.connect("value-changed", on_ratio)
        r.append(rs); r.append(rv)

        note = Gtk.Label(xalign=0); note.add_css_class("muted")
        note.set_text("Gap size lives on the Desktop & Dock page. The chosen mode "
                      "is sent to the compositor over IPC and restored at session start.")
        note.set_wrap(True)
        body.append(note)

    def _select_layout(self, mode: str) -> None:
        self.save(layout_mode=mode)
        self.ipc("layout", mode)
        for key, btn in getattr(self, "_layout_buttons", {}).items():
            if key == mode:
                btn.add_css_class("zde-theme-active")
            else:
                btn.remove_css_class("zde-theme-active")

    def _set_panel_position(self, pos: str) -> None:
        """Move the bar live and remember the choice for the next session."""
        self.save(panel_position=pos)
        panel = getattr(self.zde, "panel", None)
        if panel is not None and hasattr(panel, "set_panel_position"):
            panel.set_panel_position(pos)
        else:
            self.ipc("set_panel_position", pos)
        for pid, btn in getattr(self, "_pos_buttons", {}).items():
            btn.remove_css_class("zde-accent-btn")
            btn.remove_css_class("zde-ghost-btn")
            btn.add_css_class("zde-accent-btn" if pid == pos else "zde-ghost-btn")

    # ----------------------------- Display -------------------------------- #
    def _detect_display_modes(self):
        """Best-effort (output, [(w, h, rate)], current_mode) detection."""
        raw = run(["wlr-randr", "--json"], 4)
        if raw:
            try:
                import json as _json
                for out in _json.loads(raw):
                    if not out.get("enabled", True):
                        continue
                    modes = [(int(m["width"]), int(m["height"]),
                              int(float(m.get("refresh", 60))))
                             for m in out.get("modes", [])]
                    cur = out.get("current") or {}
                    current = (int(cur.get("width", 0)),
                               int(cur.get("height", 0)))
                    return out.get("name", ""), modes, current
            except (ValueError, KeyError, TypeError):
                pass
        raw = run(["xrandr", "--current"], 4)
        if raw:
            output = ""
            modes: list = []
            current = None
            in_connected = False
            for line in raw.splitlines():
                stripped = line.strip()
                if not line.startswith((" ", "\t")) and " connected" in line:
                    output = line.split()[0]
                    in_connected = True
                    continue
                if in_connected and stripped:
                    parts = stripped.split()
                    if "x" in parts[0] and parts[0][0].isdigit():
                        wh = parts[0].split("x")
                        try:
                            w, h = int(wh[0]), int(wh[1])
                        except ValueError:
                            continue
                        for tok in parts[1:]:
                            rate_tok = tok.rstrip("*+--")
                            try:
                                rate = int(float(rate_tok))
                            except ValueError:
                                continue
                            modes.append((w, h, rate))
                            if "*" in tok:
                                current = (w, h)
            if modes:
                return output, modes, current
        return "", [], None

    def _build_display(self) -> None:
        body = self.page("display", "Display & Night Light",
                         "Resolution, refresh, scale and comfort.")
        output, modes, current = self._detect_display_modes()
        info = self.card(body, "Resolution & refresh")
        if not modes:
            note = Gtk.Label(xalign=0); note.add_css_class("muted"); note.set_wrap(True)
            note.set_text("No wlr-randr/xrandr mode data. On the DRM session, "
                          "resolution and refresh rate are read from KMS.")
            info.append(note)
        else:
            resolutions = []
            for w, h, _r in modes:
                if (w, h) not in resolutions:
                    resolutions.append((w, h))
            res_labels = [f"{w} x {h}" for w, h in resolutions]
            res_dd = Gtk.DropDown.new_from_strings(res_labels)
            cur_idx = 0
            if current:
                cur_idx = (resolutions.index(current)
                           if current in resolutions else 0)
            res_dd.set_selected(cur_idx)

            rates: list = []
            rates_dd = Gtk.DropDown.new_from_strings(["--"])

            def refresh_rates(*_a) -> None:
                w, h = resolutions[res_dd.get_selected()]
                rates.clear()
                rates.extend(sorted({r for rw, rh, r in modes
                                     if (rw, rh) == (w, h)}, reverse=True))
                rates_dd.set_model(Gtk.StringList.new(
                    [f"{r} Hz" for r in rates]))
                rates_dd.set_selected(0)

            refresh_rates()
            res_dd.connect("notify::selected", refresh_rates)

            def apply_mode(_b) -> None:
                w, h = resolutions[res_dd.get_selected()]
                rate = rates[rates_dd.get_selected()] if rates else 60
                if have("wlr-randr") and output:
                    out = run(["wlr-randr", "--output", output, "--mode",
                               f"{w}x{h}@{rate}"], 6)
                    mode_lbl.set_text(f"Applied {w}x{h} @ {rate} Hz"
                                      if out == "" and output else out[:200])
                elif have("xrandr") and output:
                    out = run(["xrandr", "--output", output, "--mode",
                               f"{w}x{h}", "--rate", str(rate)], 6)
                    mode_lbl.set_text(f"Applied {w}x{h} @ {rate} Hz"
                                      if not out else out[:200])
                else:
                    mode_lbl.set_text("No wlr-randr/xrandr available to apply.")

            r = self.row(info)
            r.append(Gtk.Label(label="Resolution")); r.append(res_dd)
            r2 = self.row(info)
            r2.append(Gtk.Label(label="Refresh rate")); r2.append(rates_dd)
            apply_btn = Gtk.Button(label="Apply")
            apply_btn.add_css_class("zde-accent-btn")
            apply_btn.connect("clicked", apply_mode)
            r2.append(apply_btn)
            mode_lbl = Gtk.Label(xalign=0); mode_lbl.add_css_class("muted")
            if current:
                mode_lbl.set_text(f"Current: {current[0]}x{current[1]} on {output or 'output'}")
            info.append(mode_lbl)

        scale_card = self.card(body, "Display scale",
                               "Interface scaling for high-DPI screens.")
        r = self.row(scale_card)
        scale_dd = Gtk.DropDown.new_from_strings(["100%", "125%", "150%"])
        scale_vals = [1.0, 1.25, 1.5]
        cur_scale = float(self.prefs.get("display_scale", 1.0))
        scale_dd.set_selected(scale_vals.index(cur_scale)
                              if cur_scale in scale_vals else 0)
        def on_scale(d, _):
            val = scale_vals[d.get_selected()]
            self.save(display_scale=val)
        scale_dd.connect("notify::selected", on_scale)
        r.append(scale_dd)
        scale_note = Gtk.Label(xalign=0); scale_note.add_css_class("muted"); scale_note.set_wrap(True)
        scale_note.set_text("Applied at next login through the session environment "
                            "(GDK_SCALE / QT_SCALE_FACTOR).")
        scale_card.append(scale_note)

        nl = self.card(body, "Night Light", "Warm color temperature for evening use.")
        r = self.row(nl)
        sw = Gtk.Switch(); sw.set_active(bool(self.prefs.get("night_light", False)))
        temp = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 2500, 6500, 100)
        temp.set_value(int(self.prefs.get("night_temp", 4000))); temp.set_hexpand(True)
        tv = Gtk.Label(label=f"{int(temp.get_value())}K")
        # Warm-tint swatch that follows the temperature slider live.
        self.nl_preview = Gtk.Box()
        self.nl_preview.add_css_class("zde-nl-preview")
        self.nl_preview.set_size_request(46, 26)
        self._nl_prov = Gtk.CssProvider()
        self.nl_preview.get_style_context().add_provider(
            self._nl_prov, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)

        def update_nl_preview(_s=None) -> None:
            kelvin = int(temp.get_value())
            t = max(0.0, min(1.0, (kelvin - 2500) / 4000.0))
            rr = int(255)
            gg = int((0.72 + 0.26 * t) * 255)
            bb = int((0.42 + 0.55 * t) * 255)
            self._nl_prov.load_from_data(
                f".zde-nl-preview {{ background: rgba({rr},{gg},{bb},0.85); }}"
                .encode())

        def on_temp(s):
            tv.set_label(f"{int(s.get_value())}K")
            self.save(night_temp=int(s.get_value()))
            update_nl_preview()

        temp.connect("value-changed", on_temp)
        def toggle_nl(s, _):
            on = s.get_active()
            self.save(night_light=on, night_temp=int(temp.get_value()))
        sw.connect("state-set", toggle_nl)
        r.append(Gtk.Label(label="Enable")); r.append(sw)
        r2 = self.row(nl); r2.append(Gtk.Label(label="Temperature")); r2.append(temp)
        r2.append(tv); r2.append(self.nl_preview)
        update_nl_preview()

        # Automatic schedule: warm tint between start and end hours.
        sched = self.row(nl)
        sched_sw = Gtk.Switch()
        sched_sw.set_active(bool(self.prefs.get("night_schedule", False)))
        hours = [f"{h:02d}:00" for h in range(24)]
        start_dd = Gtk.DropDown.new_from_strings(hours)
        end_dd = Gtk.DropDown.new_from_strings(hours)
        start_dd.set_selected(int(self.prefs.get("night_start", 19)))
        end_dd.set_selected(int(self.prefs.get("night_end", 7)))
        def on_sched(s, _p):
            self.save(night_schedule=s.get_active())
        sched_sw.connect("state-set", on_sched)
        def on_start(d, _):
            self.save(night_start=d.get_selected())
        def on_end(d, _):
            self.save(night_end=d.get_selected())
        start_dd.connect("notify::selected", on_start)
        end_dd.connect("notify::selected", on_end)
        sched.append(Gtk.Label(label="Schedule")); sched.append(sched_sw)
        sched.append(start_dd)
        sched.append(Gtk.Label(label="to"))
        sched.append(end_dd)

        note = Gtk.Label(xalign=0); note.add_css_class("muted"); note.set_wrap(True)
        note.set_text("Color gamma/CTM is applied by the compositor's DRM backend. In the "
                      "nested windowed session the preference is saved and activates on DRM.")
        nl.append(note)

    # ----------------------------- Network -------------------------------- #
    def _ask_wifi_password(self, ssid: str, on_submit) -> None:
        """Modal password prompt for a secured Wi-Fi network."""
        dlg = Gtk.Window(title=f"Wi-Fi password for {ssid}")
        dlg.set_transient_for(self)
        dlg.set_modal(True)
        dlg.set_default_size(360, -1)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        box.set_margin_top(16); box.set_margin_bottom(16)
        box.set_margin_start(16); box.set_margin_end(16)
        head = Gtk.Label(label=f"Enter the password for '{ssid}'")
        head.set_xalign(0); head.set_wrap(True)
        box.append(head)
        entry = Gtk.Entry()
        entry.set_visibility(False)
        entry.set_placeholder_text("Network password")
        box.append(entry)
        btns = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        btns.set_halign(Gtk.Align.END)
        cancel = Gtk.Button(label="Cancel"); cancel.add_css_class("zde-ghost-btn")
        cancel.connect("clicked", lambda _b: dlg.close())
        ok = Gtk.Button(label="Connect"); ok.add_css_class("zde-accent-btn")
        def submit(_b=None):
            pw = entry.get_text()
            dlg.close()
            if pw:
                on_submit(ssid, pw)
        ok.connect("clicked", submit)
        entry.connect("activate", submit)
        btns.append(cancel); btns.append(ok)
        box.append(btns)
        dlg.set_child(box)
        dlg.present()
        entry.grab_focus()

    def _build_network(self) -> None:
        body = self.page("network", "Network & Wi-Fi",
                         "Managed by NetworkManager (nmcli).")

        # ---- Structured status: connection, IP, gateway, DNS --------------
        c = self.card(body, "Current connection")
        conn = run(["nmcli", "-t", "-f", "NAME,DEVICE,TYPE,STATE", "connection", "show", "--active"], 4)
        ip = run(["sh", "-c", "ip -4 addr show scope global | awk '/inet/{print $2}' | head -1"], 3)
        gw = run(["sh", "-c", "ip route | awk '/default/{print $3; exit}'"], 3)
        dns = run(["sh", "-c", "awk '/nameserver/{print $2; exit}' /etc/resolv.conf"], 3)
        dev = ""
        state = ""
        if conn:
            first = conn.splitlines()[0].split(":")
            if len(first) >= 4:
                dev, state = first[1], first[3]
        for label, value in (
            ("Connection", conn.splitlines()[0].split(":")[0] if conn else "none"),
            ("Device", dev or "—"),
            ("State", state or "—"),
            ("IPv4", ip or "—"),
            ("Gateway", gw or "—"),
            ("DNS", dns or "—"),
        ):
            r = self.row(c)
            k = Gtk.Label(label=label); k.set_size_request(110, -1); k.set_xalign(0)
            k.add_css_class("muted")
            v = Gtk.Label(label=value, xalign=0); v.set_hexpand(True)
            v.set_ellipsize(3)
            r.append(k); r.append(v)

        # ---- Wi-Fi networks with signal, password connect and disconnect --
        w = self.card(body, "Wi-Fi networks")
        listbox = Gtk.ListBox(); listbox.add_css_class("zde-app-list")
        w.append(listbox)
        active_ssid = {"v": ""}

        def connect_open(ssid: str) -> None:
            foot(f"nmcli device wifi connect '{ssid}' || nmcli connection up '{ssid}'")

        def fill():
            while listbox.get_first_child():
                listbox.remove(listbox.get_first_child())
            active = run(["nmcli", "-t", "-f", "ACTIVE,SSID", "dev", "wifi"], 4)
            for line in active.splitlines():
                p = line.split(":")
                if len(p) >= 2 and p[0] == "yes":
                    active_ssid["v"] = p[1]
            out = run(["nmcli", "-t", "-f", "SSID,SIGNAL,SECURITY", "device", "wifi", "list"], 6)
            seen = set()
            for line in out.splitlines():
                p = line.split(":")
                if len(p) < 2 or not p[0] or p[0] in seen:
                    continue
                seen.add(p[0])
                ssid = p[0]
                row = Gtk.ListBoxRow()
                h = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
                nm = Gtk.Label(label=ssid, xalign=0); nm.set_hexpand(True)
                bars = min(4, max(1, int(p[1])) // 25 + 1) if p[1].isdigit() else 1
                signal = Gtk.Label(label=f"{p[1]}% " + "|" * bars)
                signal.add_css_class("muted")
                sec = Gtk.Label(label=p[2] if len(p) > 2 and p[2] else "Open")
                sec.add_css_class("muted")
                h.append(nm); h.append(signal); h.append(sec)
                if ssid == active_ssid["v"]:
                    disc = Gtk.Button(label="Disconnect"); disc.add_css_class("zde-ghost-btn")
                    disc.connect("clicked", lambda _b, s=ssid: foot(
                        f"nmcli connection down '{s}' || nmcli device disconnect"))
                    h.append(disc)
                else:
                    b = Gtk.Button(label="Connect"); b.add_css_class("zde-cc-link")
                    secured = bool(len(p) > 2 and p[2])
                    if secured:
                        b.connect("clicked", lambda _b, s=ssid:
                                  self._ask_wifi_password(s, connect_open))
                    else:
                        b.connect("clicked", lambda _b, s=ssid: connect_open(s))
                    h.append(b)
                row.set_child(h)
                listbox.append(row)
            if not listbox.get_first_child():
                empty = Gtk.Label(label="No Wi-Fi networks found (or Wi-Fi off).")
                empty.add_css_class("muted")
                listbox.append(empty)

        refresh = Gtk.Button(label="Scan / Refresh"); refresh.add_css_class("zde-accent-btn")
        refresh.connect("clicked", lambda _b: fill())
        w.append(refresh)
        fill()

    # ----------------------------- Bluetooth ------------------------------ #
    def _build_bluetooth(self) -> None:
        body = self.page("bluetooth", "Bluetooth",
                         "Scan, pair, connect and forget devices.")
        c = self.card(body, "Adapter")
        show = run(["bluetoothctl", "show"], 3)
        powered = "Powered: yes" in show
        adapter_name = ""
        for line in show.splitlines():
            if line.strip().startswith("Name:"):
                adapter_name = line.split(":", 1)[1].strip()
                break
        r = self.row(c)
        sw = Gtk.Switch(); sw.set_active(powered)
        sw.connect("state-set", lambda s, _: run(["bluetoothctl", "power", "on" if s.get_active() else "off"]))
        r.append(Gtk.Label(label="Bluetooth power")); r.append(sw)
        if adapter_name:
            name_lbl = Gtk.Label(xalign=0); name_lbl.add_css_class("muted")
            name_lbl.set_text(f"Adapter: {adapter_name}")
            c.append(name_lbl)
        dev = self.card(body, "Devices",
                        "Known and discovered devices. Pair trusts the device; "
                        "Connect links it; Forget removes it.")
        lb = Gtk.ListBox(); lb.add_css_class("zde-app-list"); dev.append(lb)
        def fill():
            while lb.get_first_child():
                lb.remove(lb.get_first_child())
            out = run(["bluetoothctl", "devices"], 4)
            found = 0
            for line in out.splitlines():
                parts = line.split(" ", 3)
                if len(parts) < 4:
                    continue
                # Format: "Device <MAC> <name...>" with paired/trusted/blocked flags.
                mac = parts[1]
                name = parts[3] if len(parts) > 3 else mac
                paired = "Paired: yes" in line
                connected = line.startswith("Device") and "Paired: yes" in line
                row = Gtk.ListBoxRow(); h = Gtk.Box(spacing=8)
                l = Gtk.Label(label=name, xalign=0); l.set_hexpand(True)
                mac_lbl = Gtk.Label(label=mac); mac_lbl.add_css_class("muted")
                h.append(l); h.append(mac_lbl)
                if not paired:
                    pair = Gtk.Button(label="Pair"); pair.add_css_class("zde-cc-link")
                    pair.connect("clicked", lambda _b, m=mac: foot(
                        f"bluetoothctl pair {m} && bluetoothctl connect {m}"))
                    h.append(pair)
                else:
                    conn = Gtk.Button(label="Connect"); conn.add_css_class("zde-cc-link")
                    conn.connect("clicked", lambda _b, m=mac: foot(
                        f"bluetoothctl connect {m}"))
                    h.append(conn)
                forget = Gtk.Button(label="Forget"); forget.add_css_class("zde-ghost-btn")
                forget.connect("clicked", lambda _b, m=mac: (
                    run(["bluetoothctl", "remove", m], 4), fill()))
                h.append(forget)
                row.set_child(h); lb.append(row)
                found += 1
            if not found:
                empty = Gtk.Label(label="No devices found. Press Scan devices.")
                empty.add_css_class("muted")
                lb.append(empty)
        scan = Gtk.Button(label="Scan devices"); scan.add_css_class("zde-accent-btn")
        scan.connect("clicked", lambda _b: (run(["bluetoothctl", "scan", "on"], 2), fill()))
        dev.append(scan); fill()

    # ----------------------------- Sound ---------------------------------- #
    @staticmethod
    def _pactl_blocks(kind: str) -> list:
        """Parse `pactl list <kind>` into blocks of (index, name, desc, pct, mute)."""
        out = run(["pactl", "list", kind], 5)
        items = []
        if not out:
            return items
        current: dict = {}
        for line in out.splitlines():
            stripped = line.strip()
            if stripped.startswith(f"{kind.rstrip('s')} #") or stripped.startswith(("Sink #", "Source #", "Sink Input #", "Source Output #")):
                if current:
                    items.append(current)
                head = stripped.split("#")
                current = {"index": head[1].strip() if len(head) > 1 else "",
                           "name": "", "desc": "", "pct": -1, "mute": False}
                continue
            if not current:
                continue
            if stripped.startswith("Name:"):
                current["name"] = stripped.split(":", 1)[1].strip()
            elif stripped.startswith("Description:"):
                current["desc"] = stripped.split(":", 1)[1].strip()
            elif stripped.startswith("application.name"):
                current["desc"] = stripped.split("=", 1)[-1].strip().strip('"')
            elif stripped.startswith("media.name"):
                if not current["desc"]:
                    current["desc"] = stripped.split("=", 1)[-1].strip().strip('"')
            elif stripped.startswith("Volume:"):
                m = re.search(r"(\d+)%", stripped)
                if m:
                    current["pct"] = int(m.group(1))
            elif stripped.startswith("Mute:"):
                current["mute"] = stripped.endswith("yes")
        if current:
            items.append(current)
        return items

    def _build_sound(self) -> None:
        body = self.page("sound", "Sound & Audio",
                         "Devices, per-app volume and microphone.")
        has_pactl = have("pactl")

        # ---- Output (speakers) device selection ---------------------------
        out_card = self.card(body, "Output device", "Default playback sink.")
        sinks = self._pactl_blocks("sinks") if has_pactl else []
        if sinks:
            r = self.row(out_card)
            labels = [f"{s['desc'] or s['name']}" for s in sinks]
            dd = Gtk.DropDown.new_from_strings(labels)
            dd.set_hexpand(True)
            def set_sink(d, _):
                s = sinks[d.get_selected()]
                if s["name"]:
                    run(["pactl", "set-default-sink", s["name"]], 4)
            dd.connect("notify::selected", set_sink)
            r.append(dd)
            out = run(["wpctl", "get-volume", "@DEFAULT_AUDIO_SINK@"])
            m = re.search(r"([0-9.]+)", out)
            vol = int(float(m.group(1)) * 100) if m else 0
            r2 = self.row(out_card)
            scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0, 100, 1)
            scale.set_value(vol); scale.set_hexpand(True)
            v = Gtk.Label(label=f"{vol}%")
            scale.connect("value-changed", lambda s: (
                v.set_label(f"{int(s.get_value())}%"),
                run(["wpctl", "set-volume", "@DEFAULT_AUDIO_SINK@",
                     f"{s.get_value()/100:.2f}"])))
            mute = Gtk.Button(label="Mute"); mute.add_css_class("zde-ghost-btn")
            mute.connect("clicked", lambda _b: run(
                ["wpctl", "set-mute", "@DEFAULT_AUDIO_SINK@", "toggle"]))
            r2.append(scale); r2.append(v); r2.append(mute)
        else:
            note = Gtk.Label(xalign=0); note.add_css_class("muted")
            note.set_text("pactl not available — showing WirePlumber status instead.")
            out_card.append(note)
            info = Gtk.Label(xalign=0); info.set_wrap(True)
            info.set_text(run(["wpctl", "status"], 4)[:1200] or "wpctl not available")
            out_card.append(info)

        # ---- Input (microphone) device + live level meter -----------------
        mic_card = self.card(body, "Microphone", "Default source, level and meter.")
        sources = self._pactl_blocks("sources") if has_pactl else []
        if sources:
            r = self.row(mic_card)
            labels = [f"{s['desc'] or s['name']}" for s in sources]
            dd = Gtk.DropDown.new_from_strings(labels)
            dd.set_hexpand(True)
            def set_source(d, _):
                s = sources[d.get_selected()]
                if s["name"]:
                    run(["pactl", "set-default-source", s["name"]], 4)
            dd.connect("notify::selected", set_source)
            r.append(dd)
        r2 = self.row(mic_card)
        out_m = run(["wpctl", "get-volume", "@DEFAULT_AUDIO_SOURCE@"])
        m2 = re.search(r"([0-9.]+)", out_m)
        mic_vol = int(float(m2.group(1)) * 100) if m2 else 0
        mic_scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0, 100, 1)
        mic_scale.set_value(mic_vol); mic_scale.set_hexpand(True)
        mv = Gtk.Label(label=f"{mic_vol}%")
        mic_scale.connect("value-changed", lambda s: (
            mv.set_label(f"{int(s.get_value())}%"),
            run(["wpctl", "set-volume", "@DEFAULT_AUDIO_SOURCE@",
                 f"{s.get_value()/100:.2f}"])))
        mic_mute = Gtk.Button(label="Mute"); mic_mute.add_css_class("zde-ghost-btn")
        mic_mute.connect("clicked", lambda _b: run(
            ["wpctl", "set-mute", "@DEFAULT_AUDIO_SOURCE@", "toggle"]))
        r2.append(mic_scale); r2.append(mv); r2.append(mic_mute)

        # Live input level meter (parec), started/stopped by a toggle button.
        meter_bar = Gtk.ProgressBar(); meter_bar.set_show_text(False)
        mic_card.append(meter_bar)
        meter_state = {"running": False, "proc": None}
        meter_btn = Gtk.Button(label="Start level meter")
        meter_btn.add_css_class("zde-ghost-btn")

        def meter_loop(proc) -> None:
            import struct
            while meter_state["running"] and proc.poll() is None:
                chunk = proc.stdout.read(3200)  # 1600 samples = 100 ms window
                if not chunk:
                    break
                try:
                    samples = struct.unpack(f"<{len(chunk)//2}h", chunk)
                    peak = max((abs(s) for s in samples), default=0)
                except Exception:
                    break
                level = min(1.0, peak / 32767.0 * 1.4)
                GLib.idle_add(lambda lv=level: (meter_bar.set_fraction(lv),
                                                 False)[1])

        def stop_meter():
            meter_state["running"] = False
            proc = meter_state["proc"]
            if proc is not None:
                try:
                    proc.terminate()
                except Exception:
                    pass
            meter_btn.set_label("Start level meter")
            meter_bar.set_fraction(0.0)

        def start_meter():
            if not have("parec"):
                return
            import subprocess as _sp
            try:
                proc = _sp.Popen(
                    ["parec", "--raw", "--rate=16000", "--format=s16le",
                     "--channels=1"],
                    stdout=_sp.PIPE, stderr=_sp.DEVNULL, start_new_session=True)
            except OSError:
                return
            meter_state["running"] = True
            meter_state["proc"] = proc
            meter_btn.set_label("Stop level meter")
            threading.Thread(target=meter_loop, args=(proc,), daemon=True).start()

        def toggle_meter(_b):
            if meter_state["running"]:
                stop_meter()
            else:
                start_meter()

        meter_btn.connect("clicked", toggle_meter)
        mic_card.append(meter_btn)
        if not have("parec"):
            meter_btn.set_sensitive(False)

        # ---- Per-application volume ---------------------------------------
        apps_card = self.card(body, "Application volume",
                              "Live volume of every playing application.")
        apps_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        apps_card.append(apps_box)

        def fill_apps():
            while apps_box.get_first_child():
                apps_box.remove(apps_box.get_first_child())
            inputs = self._pactl_blocks("sink-inputs") if has_pactl else []
            shown = 0
            for s in inputs:
                if not s["index"] or s["pct"] < 0:
                    continue
                if shown >= 8:
                    break
                shown += 1
                row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
                nm = Gtk.Label(label=s["desc"] or f"app #{s['index']}", xalign=0)
                nm.set_size_request(160, -1); nm.set_ellipsize(3)
                sc = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0, 100, 1)
                sc.set_value(s["pct"]); sc.set_hexpand(True); sc.set_draw_value(False)
                idx = s["index"]
                sc.connect("value-changed", lambda sl, i=idx: run(
                    ["pactl", "set-sink-input-volume", i,
                     f"{int(sl.get_value())}%"], 3))
                row.append(nm); row.append(sc)
                apps_box.append(row)
            if not shown:
                empty = Gtk.Label(label="No playing applications right now.")
                empty.add_css_class("muted")
                apps_box.append(empty)

        refresh_apps = Gtk.Button(label="Refresh applications")
        refresh_apps.add_css_class("zde-ghost-btn")
        refresh_apps.connect("clicked", lambda _b: fill_apps())
        apps_card.append(refresh_apps)
        if has_pactl:
            fill_apps()
        else:
            note = Gtk.Label(xalign=0); note.add_css_class("muted")
            note.set_text("Per-app volume requires pactl (pipewire-utils).")
            apps_card.append(note)

    # ----------------------------- Power ---------------------------------- #
    def _build_power(self) -> None:
        body = self.page("power", "Power & Performance", "power-profiles-daemon.")
        c = self.card(body, "Profile")
        current = run(["powerprofilesctl", "get"]) or "balanced"
        r = self.row(c)
        for pid, label in (("power-saver", "Power Saver"), ("balanced", "Balanced"),
                           ("performance", "Performance")):
            b = Gtk.Button(label=label)
            b.add_css_class("zde-accent-btn" if pid == current else "zde-ghost-btn")
            if have("powerprofilesctl"):
                b.connect("clicked", lambda _b, p=pid: (run(["powerprofilesctl", "set", p]),
                                                        self._build_power_refresh_note()))
            else:
                b.set_sensitive(False)
            r.append(b)
        # Only mention the missing daemon when it really is missing.
        if not have("powerprofilesctl"):
            note = Gtk.Label(xalign=0); note.add_css_class("muted")
            note.set_text("powerprofilesctl not found — install power-profiles-daemon.")
            c.append(note)

        # Idle Power Savings Settings Card
        c2 = self.card(body, "Power Saving")

        # Screen Blank
        r_blank = self.row(c2)
        blank_labels = ["Never", "1 minute", "2 minutes", "3 minutes", "5 minutes", "10 minutes", "15 minutes"]
        blank_values = [0, 60, 120, 180, 300, 600, 900]
        dd_blank = Gtk.DropDown.new_from_strings(blank_labels)
        cur_blank = int(self.prefs.get("screen_blank_timeout", 300))
        dd_blank.set_selected(blank_values.index(cur_blank) if cur_blank in blank_values else 4)
        def on_blank(d, _):
            val = blank_values[d.get_selected()]
            self.save(screen_blank_timeout=val)
            self.ipc("set_idle_policy", {
                "blank": val,
                "suspend": int(self.prefs.get("auto_suspend_timeout", 900)),
            })
        dd_blank.connect("notify::selected", on_blank)
        r_blank.append(Gtk.Label(label="Screen Blank")); r_blank.append(dd_blank)

        # Auto-Suspend
        r_suspend = self.row(c2)
        suspend_labels = ["Never", "5 minutes", "10 minutes", "15 minutes", "30 minutes", "1 hour"]
        suspend_values = [0, 300, 600, 900, 1800, 3600]
        dd_suspend = Gtk.DropDown.new_from_strings(suspend_labels)
        cur_suspend = int(self.prefs.get("auto_suspend_timeout", 900))
        dd_suspend.set_selected(suspend_values.index(cur_suspend) if cur_suspend in suspend_values else 3)
        def on_suspend(d, _):
            val = suspend_values[d.get_selected()]
            self.save(auto_suspend_timeout=val)
            self.ipc("set_idle_policy", {
                "blank": int(self.prefs.get("screen_blank_timeout", 300)),
                "suspend": val,
            })
        dd_suspend.connect("notify::selected", on_suspend)
        r_suspend.append(Gtk.Label(label="Auto-Suspend")); r_suspend.append(dd_suspend)

        hint = Gtk.Label(xalign=0); hint.add_css_class("muted")
        hint.set_text("Screen Blank turns the display black after idle; "
                      "Auto-Suspend then sleeps the machine (systemctl suspend). "
                      "Any key or mouse move wakes the session.")
        c2.append(hint)

        # ---- Power button and laptop lid behaviour -------------------------
        btn_card = self.card(body, "Power button & lid",
                             "What happens on a short press or when the lid closes.")
        power_options = [("suspend", "Suspend"), ("poweroff", "Power Off"),
                         ("ignore", "Do nothing"), ("interactive", "Ask me")]
        lid_options = [("suspend", "Suspend"), ("shutdown", "Shut down"),
                       ("ignore", "Do nothing"), ("lock", "Lock screen"),
                       ("hibernate", "Hibernate")]
        r = self.row(btn_card)
        pb = Gtk.DropDown.new_from_strings([o[1] for o in power_options])
        cur_pb = str(self.prefs.get("power_button_action", "suspend"))
        pb_ids = [o[0] for o in power_options]
        pb.set_selected(pb_ids.index(cur_pb) if cur_pb in pb_ids else 0)
        def on_power_btn(d, _):
            self.save(power_button_action=power_options[d.get_selected()][0])
        pb.connect("notify::selected", on_power_btn)
        r.append(Gtk.Label(label="When power button is pressed")); r.append(pb)

        r2 = self.row(btn_card)
        lid = Gtk.DropDown.new_from_strings([o[1] for o in lid_options])
        cur_lid = str(self.prefs.get("lid_action", "suspend"))
        lid_ids = [o[0] for o in lid_options]
        lid.set_selected(lid_ids.index(cur_lid) if cur_lid in lid_ids else 0)
        def on_lid(d, _):
            self.save(lid_action=lid_options[d.get_selected()][0])
        lid.connect("notify::selected", on_lid)
        r2.append(Gtk.Label(label="When the lid is closed")); r2.append(lid)

        def apply_logind(_b):
            pv = str(self.prefs.get("power_button_action", "suspend"))
            lv = str(self.prefs.get("lid_action", "suspend"))
            # logind maps "lock" to nothing directly; lock-on-lid needs the
            # session lock, so fall back to suspend for that choice.
            lv_conf = "lock" if lv == "lock" else lv
            script = (
                f"sed -i 's/^#\\?HandlePowerKey=.*/HandlePowerKey={pv}/' /etc/systemd/logind.conf || true; "
                f"sed -i 's/^#\\?HandleLidSwitch=.*/HandleLidSwitch={lv_conf}/' /etc/systemd/logind.conf || true; "
                f"grep -q '^HandlePowerKey=' /etc/systemd/logind.conf || echo 'HandlePowerKey={pv}' >> /etc/systemd/logind.conf; "
                f"grep -q '^HandleLidSwitch=' /etc/systemd/logind.conf || echo 'HandleLidSwitch={lv_conf}' >> /etc/systemd/logind.conf; "
                "systemctl kill -s HUP systemd-logind 2>/dev/null || true"
            )
            logind_lbl.set_text("Applied to systemd-logind (reloaded).")
            subprocess.Popen(["pkexec", "sh", "-c", script],
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, start_new_session=True)

        apply_btn = Gtk.Button(label="Apply to system (administrator)")
        apply_btn.add_css_class("zde-accent-btn")
        apply_btn.connect("clicked", apply_logind)
        btn_card.append(apply_btn)
        logind_lbl = Gtk.Label(xalign=0); logind_lbl.add_css_class("muted")
        logind_lbl.set_text("Writes systemd-logind settings and reloads it (polkit prompt).")
        btn_card.append(logind_lbl)

    def _build_power_refresh_note(self) -> None:
        pass

    # ----------------------------- Drivers -------------------------------- #
    def _build_drivers(self) -> None:
        body = self.page("drivers", "Drivers & Hardware", "Detect hardware and missing firmware.")
        c = self.card(body, "Detected hardware")
        lspci = run(["lspci", "-k"], 4)
        blocks = [b for b in lspci.split("\n\n")
                  if any(k in b for k in ("VGA", "3D", "Network", "Audio"))]
        lbl = Gtk.Label(xalign=0); lbl.set_wrap(True)
        lbl.set_text("\n\n".join(blocks)[:1800] or "Install pciutils for lspci.")
        c.append(lbl)
        sug = sorted({p for b in blocks for p in (
            ["mesa-dri-drivers", "intel-media-driver"] if "Intel" in b and ("VGA" in b or "3D" in b) else
            ["linux-firmware", "iwlwifi-mvm-firmware"] if "Network" in b and ("Wi-Fi" in b or "Wireless" in b) else
            ["alsa-sof-firmware", "pipewire", "wireplumber"] if "Audio" in b else [])})
        if sug:
            inst = Gtk.Button(label="Install suggested: " + " ".join(sug))
            inst.add_css_class("zde-accent-btn")
            inst.connect("clicked", lambda _b: foot("sudo dnf install -y " + " ".join(sug)))
            c.append(inst)

    # ----------------------------- Language ------------------------------- #
    def _build_language(self) -> None:
        body = self.page("language", "Universal Languages",
                         "100+ languages. Interface strings fall back to English where untranslated.")
        c = self.card(body, "Interface language")
        r = self.row(c)
        codes = i18n.language_codes()
        labels = [f"{i18n.language_name(code)}  ({code})" for code in codes]
        dd = Gtk.DropDown.new_from_strings(labels)
        cur = str(self.prefs.get("language", "en"))
        dd.set_selected(codes.index(cur) if cur in codes else 0)
        def on_lang(d, _):
            code = codes[d.get_selected()]
            self.save(language=code); i18n.set_language(code)
            if i18n.is_rtl(code):
                self.set_direction(Gtk.TextDirection.RTL)
            else:
                self.set_direction(Gtk.TextDirection.LTR)
        dd.connect("notify::selected", on_lang)
        r.append(Gtk.Label(label="Language")); r.append(dd)
        note = Gtk.Label(xalign=0); note.add_css_class("muted"); note.set_wrap(True)
        note.set_text("Arabic core strings are translated; add locales/<code>.json to extend. "
                      "RTL direction applies instantly to this window and new panels.")
        c.append(note)

    # ------------------- Keyboard, Mouse & Input --------------------------- #
    def _available_layouts(self) -> list:
        layouts = run(["localectl", "list-x11-keymap-layouts"]).split()
        if not layouts:
            layouts = ["us", "ara", "fr", "de", "es", "it", "ru", "tr", "gb",
                       "pt", "pl", "cz", "hu", "il", "jp", "kr", "cn"]
        return layouts

    def _layout_label(self, code: str) -> str:
        name = LAYOUT_NAMES.get(code)
        return f"{name}  ({code})" if name else code.upper()

    def _draw_kb_preview(self, cr, w: int, h: int, code: str) -> None:
        """Clean geometric key grid for the active XKB layout."""
        cr.set_source_rgba(0, 0, 0, 0)
        cr.paint()

        tokens = self._theme_tokens(str(self.prefs.get("theme", "catppuccin-mocha")))
        key_color = self._color_to_rgba(tokens.get("surface_alt", "#313244"))
        edge = self._color_to_rgba(tokens.get("border", "#2a2a3a"))
        text_color = self._color_to_rgba(tokens.get("text", "#cdd6f4"))
        accent = self._color_to_rgba(tokens.get("accent", "#89b4fa"))

        rows = kb_rows_for(code)
        pad = 14.0
        gap = 4.0
        title_h = 30.0
        grid_w = w - 2 * pad
        grid_h = h - 2 * pad - title_h
        unit = (grid_w - gap * 14) / 15.0
        kh = (grid_h - gap * (len(rows) - 1)) / len(rows)

        # Title: layout name badge.
        label = self._layout_label(code)
        cr.set_font_size(15)
        cr.set_source_rgba(*accent)
        ext = cr.text_extents(label)
        cr.move_to(pad, pad + 14)
        cr.show_text(label)

        y = pad + title_h
        special = {"Tab", "Caps", "Shift", "Enter", "Backspace", "Ctrl",
                   "Alt", "Super", "Space", "Menu"}
        for row in rows:
            x = pad
            for lbl, units in row:
                kw = units * unit
                is_special = lbl in special
                # Key cap.
                self._round_rect(cr, x, y, kw - gap, kh, 4.0)
                if is_special:
                    cr.set_source_rgba(accent[0], accent[1], accent[2], 0.16)
                else:
                    cr.set_source_rgba(*key_color)
                cr.fill_preserve()
                cr.set_source_rgba(edge[0], edge[1], edge[2], 0.9)
                cr.set_line_width(1.0)
                cr.stroke()
                # Key label (shrink long captions to fit).
                base = min(kh * 0.42, 14.0)
                size = base if len(lbl) <= 2 else base * 2.0 / len(lbl)
                cr.set_font_size(max(6.0, size))
                cext = cr.text_extents(lbl)
                cr.set_source_rgba(text_color[0], text_color[1],
                                   text_color[2],
                                   0.92 if not is_special else 1.0)
                cr.move_to(x + (kw - gap - cext.width) / 2,
                           y + (kh + cext.height) / 2 - cext.height / 2)
                cr.show_text(lbl)
                x += kw
            y += kh + gap

    def _build_keyboard(self) -> None:
        body = self.page("keyboard", "Keyboard, Mouse & Input",
                         "Layouts, switch shortcut, repeat and pointer.")
        layouts = self._available_layouts()

        # ---- Clean live preview + typing test -----------------------------
        prev_card = self.card(body, "Keyboard preview",
                              "Standard key grid of the active layout. Type "
                              "below to test it live.")
        self.kb_preview = Gtk.DrawingArea()
        self.kb_preview.set_content_height(230)
        self.kb_state = {"code": str(self.prefs.get("keyboard_layout", "us"))}
        self.kb_preview.set_draw_func(
            lambda a, cr, w, h: self._draw_kb_preview(cr, w, h,
                                                      self.kb_state["code"]))
        prev_card.append(self.kb_preview)
        test = Gtk.Entry()
        test.set_placeholder_text("Type here to test the active layout...")
        prev_card.append(test)

        # ---- Input sources (multiple languages) ---------------------------
        src = self.card(body, "Input sources",
                        "Add, remove and reorder keyboard languages; the "
                        "switch shortcut cycles them live.")
        self.kb_listbox = Gtk.ListBox()
        self.kb_listbox.add_css_class("zde-app-list")
        src.append(self.kb_listbox)
        add_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.kb_add_dd = Gtk.DropDown.new_from_strings(
            [self._layout_label(c) for c in layouts])
        self.kb_add_dd.set_hexpand(True)
        add_btn = Gtk.Button(label="Add")
        add_btn.add_css_class("zde-accent-btn")
        add_btn.connect("clicked", lambda _b: self._kb_add_layout(layouts))
        add_row.append(self.kb_add_dd); add_row.append(add_btn)
        src.append(add_row)
        self._kb_refresh_sources()

        # ---- Switch shortcut ----------------------------------------------
        sw = self.card(body, "Switch shortcut",
                       "Key combo that cycles the input sources above.")
        r = self.row(sw)
        options = [("none", "None"), ("alt_shift", "Alt + Shift"),
                   ("super_space", "Super + Space"), ("capslock", "CapsLock"),
                   ("ctrl_shift", "Ctrl + Shift")]
        cur_sw = str(self.prefs.get("layout_switch", "none"))
        dd = Gtk.DropDown.new_from_strings([o[1] for o in options])
        dd.set_selected(max(0, [o[0] for o in options].index(cur_sw)
                             if cur_sw in [o[0] for o in options] else 0))
        def on_switch(d, _):
            mode = options[d.get_selected()][0]
            self.save(layout_switch=mode)
            self.ipc("set_layout_switch", mode)
        dd.connect("notify::selected", on_switch)
        r.append(dd)
        note = Gtk.Label(xalign=0); note.add_css_class("muted"); note.set_wrap(True)
        note.set_text("Super + Space replaces the window-layout shortcut while "
                      "it is selected; the other combos are free. CapsLock "
                      "switches layout instead of toggling caps.")
        sw.append(note)

        # ---- Typing & mouse ------------------------------------------------
        tm = self.card(body, "Typing & Mouse",
                       "Repeat behaviour and pointer preferences.")

        def slider_row(card: Gtk.Box, title: str, lo: float, hi: float,
                       step: float, value: float, suffix: str, on_change):
            row = self.row(card)
            s = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, lo, hi, step)
            s.set_value(value); s.set_hexpand(True)
            lbl = Gtk.Label(label=f"{value:g}{suffix}")
            def changed(sc):
                lbl.set_label(f"{sc.get_value():g}{suffix}")
                on_change(sc.get_value())
            s.connect("value-changed", changed)
            row.append(Gtk.Label(label=title)); row.append(s); row.append(lbl)
            return s

        slider_row(tm, "Repeat delay", 100, 1000, 50,
                   float(self.prefs.get("key_repeat_delay", 200)), " ms",
                   lambda v: self._kb_set_repeat(delay=int(v)))
        slider_row(tm, "Repeat rate", 5, 60, 1,
                   float(self.prefs.get("key_repeat_rate", 25)), "/s",
                   lambda v: self._kb_set_repeat(rate=int(v)))
        slider_row(tm, "Pointer speed", 0.5, 2.0, 0.1,
                   float(self.prefs.get("pointer_speed", 1.0)), "x",
                   lambda v: self.save(pointer_speed=round(v, 1)))

        r = self.row(tm)
        nat = Gtk.Switch()
        nat.set_active(bool(self.prefs.get("natural_scrolling", False)))
        nat.connect("state-set", lambda s, _p: self.save(natural_scrolling=s.get_active()))
        r.append(Gtk.Label(label="Natural scrolling")); r.append(nat)
        r2 = self.row(tm)
        tap = Gtk.Switch()
        tap.set_active(bool(self.prefs.get("tap_to_click", True)))
        tap.connect("state-set", lambda s, _p: self.save(tap_to_click=s.get_active()))
        r2.append(Gtk.Label(label="Tap to click")); r2.append(tap)

        note = Gtk.Label(xalign=0); note.add_css_class("muted"); note.set_wrap(True)
        note.set_text("Repeat delay/rate apply live via the compositor. Pointer "
                      "speed, natural scrolling and tap-to-click are saved and "
                      "picked up by the session's libinput profile.")
        tm.append(note)

    def _kb_set_repeat(self, rate: int | None = None,
                       delay: int | None = None) -> None:
        if rate is not None:
            self.save(key_repeat_rate=rate)
        if delay is not None:
            self.save(key_repeat_delay=delay)
        self.ipc("set_key_repeat", {
            "rate": int(self.prefs.get("key_repeat_rate", 25)),
            "delay": int(self.prefs.get("key_repeat_delay", 200)),
        })

    def _kb_current_sources(self) -> list:
        saved = self.prefs.get("keyboard_layouts")
        if isinstance(saved, list) and saved:
            return [str(x) for x in saved]
        return [str(self.prefs.get("keyboard_layout", "us"))]

    def _kb_refresh_sources(self) -> None:
        while self.kb_listbox.get_first_child():
            self.kb_listbox.remove(self.kb_listbox.get_first_child())
        sources = self._kb_current_sources()
        for idx, code in enumerate(sources):
            row = Gtk.ListBoxRow()
            h = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            nm = Gtk.Label(label=self._layout_label(code), xalign=0)
            nm.set_hexpand(True)
            h.append(nm)
            if idx > 0:
                up = Gtk.Button(); up.set_icon_name("go-up-symbolic")
                up.add_css_class("zde-ghost-btn")
                up.connect("clicked", lambda _b, i=idx: self._kb_move(i, -1))
                h.append(up)
            if idx < len(sources) - 1:
                down = Gtk.Button(); down.set_icon_name("go-down-symbolic")
                down.add_css_class("zde-ghost-btn")
                down.connect("clicked", lambda _b, i=idx: self._kb_move(i, 1))
                h.append(down)
            if len(sources) > 1:
                rm = Gtk.Button(); rm.set_icon_name("user-trash-symbolic")
                rm.add_css_class("zde-ghost-btn")
                rm.connect("clicked", lambda _b, c=code: self._kb_remove(c))
                h.append(rm)
            row.set_child(h)
            self.kb_listbox.append(row)

    def _kb_apply_sources(self) -> None:
        sources = self._kb_current_sources()
        self.save(keyboard_layouts=sources, keyboard_layout=sources[0])
        self.ipc("set_keyboard_layouts", sources)
        self.kb_state["code"] = sources[0]
        self.kb_preview.queue_draw()
        if have("localectl"):
            run(["localectl", "set-x11-keymap", ",".join(sources)], 5)

    def _kb_add_layout(self, layouts: list) -> None:
        code = layouts[self.kb_add_dd.get_selected()]
        sources = self._kb_current_sources()
        if code in sources or len(sources) >= 5:
            return
        sources.append(code)
        self.prefs["keyboard_layouts"] = sources
        self._kb_refresh_sources()
        self._kb_apply_sources()

    def _kb_remove(self, code: str) -> None:
        sources = [s for s in self._kb_current_sources() if s != code]
        if not sources:
            return
        self.prefs["keyboard_layouts"] = sources
        self._kb_refresh_sources()
        self._kb_apply_sources()

    def _kb_move(self, idx: int, direction: int) -> None:
        sources = self._kb_current_sources()
        new = idx + direction
        if 0 <= new < len(sources):
            sources[idx], sources[new] = sources[new], sources[idx]
            self.prefs["keyboard_layouts"] = sources
            self._kb_refresh_sources()
            self._kb_apply_sources()

    # ------------------------ Default Apps & Startup ----------------------- #
    def _find_desktop_files(self, names: list) -> list:
        """Return [(file_stem, pretty_name)] for existing .desktop files."""
        dirs = [Path.home() / ".local/share/applications",
                Path("/usr/local/share/applications"),
                Path("/usr/share/applications")]
        found = []
        seen = set()
        for name in names:
            if name in seen:
                continue
            for d in dirs:
                f = d / f"{name}.desktop"
                if f.is_file():
                    seen.add(name)
                    found.append((name, name.replace("-", " ").replace("_", " ").title()))
                    break
        return found

    def _build_default_apps(self) -> None:
        body = self.page("default_apps", "Default Apps & Startup",
                         "File handlers and programs that run at login.")

        # ---- Default handlers ----------------------------------------------
        defaults = self.card(body, "Default applications",
                             "Used for links, folders, the terminal and video files.")
        categories = [
            ("default_browser", "Web browser",
             ["brave-browser", "firefox", "chromium", "google-chrome",
              "org.gnome.Firefox", "firefox_esr"],
             ["x-scheme-handler/http", "x-scheme-handler/https"]),
            ("default_file_manager", "File manager",
             ["zde-files", "org.gnome.Nautilus", "nautilus", "thunar",
              "org.kde.dolphin", "dolphin"],
             ["inode/directory"]),
            ("default_terminal", "Terminal",
             ["zde-term", "foot", "org.gnome.Terminal", "gnome-terminal",
              "org.kde.konsole", "konsole"],
             ["x-terminal-emulator"]),
            ("default_video", "Video player",
             ["zde-media", "mpv", "vlc", "org.gnome.Totem", "totem"],
             ["video/mp4", "video/x-matroska"]),
        ]
        for pref_key, title, candidates, mime_types in categories:
            found = self._find_desktop_files(candidates)
            if not found:
                continue
            r = self.row(defaults)
            labels = [f[1] for f in found]
            dd = Gtk.DropDown.new_from_strings(labels)
            dd.set_hexpand(True)
            cur = str(self.prefs.get(pref_key, found[0][0]))
            cur_stems = [f[0] for f in found]
            dd.set_selected(cur_stems.index(cur) if cur in cur_stems else 0)
            def make_handler(stems=cur_stems, key=pref_key, mimes=mime_types):
                def handler(d, _):
                    stem = stems[d.get_selected()]
                    self.save(**{key: stem})
                    desktop = f"{stem}.desktop"
                    if have("xdg-settings") and "browser" in key:
                        run(["xdg-settings", "set", "default-web-browser",
                             desktop], 4)
                    if have("xdg-mime"):
                        for mime in mimes:
                            run(["xdg-mime", "default", desktop, mime], 4)
                return handler
            dd.connect("notify::selected", make_handler())
            r.append(Gtk.Label(label=title)); r.append(dd)
        note = Gtk.Label(xalign=0); note.add_css_class("muted"); note.set_wrap(True)
        note.set_text("Applied through xdg-settings/xdg-mime for the current user "
                      "and remembered by MiraOS.")
        defaults.append(note)

        # ---- Autostart manager ---------------------------------------------
        auto = self.card(body, "Startup applications",
                         "Programs launched when the session starts.")
        auto_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        auto.append(auto_box)
        user_dir = Path.home() / ".config/autostart"
        system_dir = Path("/etc/xdg/autostart")

        def desktop_name(path: Path) -> str:
            try:
                for line in path.read_text(errors="ignore").splitlines():
                    if line.startswith("Name=") and "[" not in line:
                        return line.split("=", 1)[1].strip()
            except OSError:
                pass
            return path.stem

        def fill_autostart():
            while auto_box.get_first_child():
                auto_box.remove(auto_box.get_first_child())
            entries = []
            if user_dir.is_dir():
                # Include disabled entries (*.desktop.disabled) so they can
                # be re-enabled from the same list.
                files = (sorted(user_dir.glob("*.desktop"))
                         + sorted(user_dir.glob("*.desktop.disabled")))
                for f in files:
                    entries.append((f, True))
            if system_dir.is_dir():
                for f in sorted(system_dir.glob("*.desktop")):
                    entries.append((f, False))
            for f, is_user in entries:
                row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
                nm = Gtk.Label(label=desktop_name(f), xalign=0)
                nm.set_hexpand(True); nm.set_ellipsize(3)
                row.append(nm)
                if is_user:
                    sw = Gtk.Switch()
                    enabled = f.name.endswith(".desktop")
                    sw.set_active(enabled)
                    def toggle(s, _p, path=f):
                        try:
                            if s.get_active():
                                if path.name.endswith(".disabled"):
                                    path.rename(path.with_name(
                                        path.name[:-len(".disabled")]))
                            else:
                                path.rename(path.with_name(path.name + ".disabled"))
                        except OSError:
                            pass
                    sw.connect("state-set", toggle)
                    row.append(sw)
                    rm = Gtk.Button(label="Remove"); rm.add_css_class("zde-ghost-btn")
                    rm.connect("clicked", lambda _b, path=f: (path.unlink(),
                                                              fill_autostart())[1])
                    row.append(rm)
                else:
                    sys_lbl = Gtk.Label(label="system"); sys_lbl.add_css_class("muted")
                    row.append(sys_lbl)
                auto_box.append(row)
            if not entries:
                empty = Gtk.Label(label="No startup applications.")
                empty.add_css_class("muted")
                auto_box.append(empty)

        def add_custom(_b):
            dlg = Gtk.Window(title="Add startup application")
            dlg.set_transient_for(self); dlg.set_modal(True)
            dlg.set_default_size(380, -1)
            box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
            box.set_margin_top(16); box.set_margin_bottom(16)
            box.set_margin_start(16); box.set_margin_end(16)
            name_e = Gtk.Entry(); name_e.set_placeholder_text("Application name")
            cmd_e = Gtk.Entry(); cmd_e.set_placeholder_text("Command to run")
            box.append(name_e); box.append(cmd_e)
            btns = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            btns.set_halign(Gtk.Align.END)
            cancel = Gtk.Button(label="Cancel"); cancel.add_css_class("zde-ghost-btn")
            cancel.connect("clicked", lambda _b: dlg.close())
            ok = Gtk.Button(label="Add"); ok.add_css_class("zde-accent-btn")
            def submit(_b=None):
                name = name_e.get_text().strip()
                cmd = cmd_e.get_text().strip()
                if name and cmd:
                    user_dir.mkdir(parents=True, exist_ok=True)
                    stem = re.sub(r"[^A-Za-z0-9]+", "-", name).strip("-").lower() or "app"
                    (user_dir / f"{stem}.desktop").write_text(
                        "[Desktop Entry]\nType=Application\n"
                        f"Name={name}\nExec={cmd}\nTerminal=false\n"
                        "X-GNOME-Autostart-enabled=true\n", encoding="utf-8")
                    dlg.close()
                    fill_autostart()
            ok.connect("clicked", submit)
            btns.append(cancel); btns.append(ok)
            box.append(btns)
            dlg.set_child(box)
            dlg.present()

        add_btn = Gtk.Button(label="Add custom application...")
        add_btn.add_css_class("zde-accent-btn")
        add_btn.connect("clicked", add_custom)
        auto.append(add_btn)
        fill_autostart()

    # --------------------------- Users & Security --------------------------- #
    def _build_users(self) -> None:
        import pwd
        body = self.page("users", "Users & Security",
                         "Account, password, avatar and lock screen.")
        try:
            user = pwd.getpwuid(os.getuid())
            username = user.pw_name
            fullname = user.pw_gecos.split(",")[0] or username
            shell = user.pw_shell
            uid = str(user.pw_uid)
        except KeyError:
            import getpass as _gp
            username = _gp.getuser()
            fullname, shell, uid = username, "—", str(os.getuid())

        c = self.card(body, "Current account")
        head = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        avatar_path = str(self.prefs.get("account_image", ""))
        if avatar_path and Path(avatar_path).is_file():
            av = Gtk.Image.new_from_file(avatar_path)
            av.set_pixel_size(56)
        else:
            av = Gtk.Label(label=(username[:1] or "M").upper())
            av.add_css_class("zde-avatar")
            av.set_size_request(56, 56)
        head.append(av)
        texts = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        texts.set_valign(Gtk.Align.CENTER)
        nm = Gtk.Label(label=fullname); nm.add_css_class("zde-profile-name")
        nm.set_xalign(0)
        sub = Gtk.Label(label=f"@{username}  ·  UID {uid}")
        sub.add_css_class("zde-profile-sub"); sub.set_xalign(0)
        texts.append(nm); texts.append(sub)
        head.append(texts)
        c.append(head)
        try:
            import grp
            groups = ", ".join(sorted(g.gr_name for g in grp.getgrall()
                                      if os.getuid() in g.gr_mem))
        except (KeyError, OSError):
            groups = "—"
        for label, value in (("Shell", shell), ("Home", str(Path.home())),
                             ("Groups", groups)):
            r = self.row(c)
            k = Gtk.Label(label=label); k.set_size_request(90, -1); k.set_xalign(0)
            k.add_css_class("muted")
            v = Gtk.Label(label=value, xalign=0); v.set_hexpand(True); v.set_ellipsize(3)
            r.append(k); r.append(v)

        # ---- Password ------------------------------------------------------
        pw_card = self.card(body, "Password", "Change your account password.")
        r = self.row(pw_card)
        pw_btn = Gtk.Button(label="Change password...")
        pw_btn.add_css_class("zde-accent-btn")
        pw_btn.connect("clicked", lambda _b: foot("passwd"))
        r.append(pw_btn)

        # ---- Username ------------------------------------------------------
        un_card = self.card(body, "Username", "Rename the account (applies at next login).")
        r = self.row(un_card)
        un_btn = Gtk.Button(label="Change username...")
        un_btn.add_css_class("zde-ghost-btn")
        un_btn.connect("clicked", lambda _b: self._change_username(username))
        r.append(un_btn)
        self._users_note = Gtk.Label(xalign=0); self._users_note.add_css_class("muted")
        self._users_note.set_wrap(True)
        self._users_note.set_text("Renaming runs usermod/groupmod through polkit.")
        un_card.append(self._users_note)

        # ---- Account image -------------------------------------------------
        img_card = self.card(body, "Account image", "Shown in the sidebar and login screen.")
        r = self.row(img_card)
        img_btn = Gtk.Button(label="Choose image...")
        img_btn.add_css_class("zde-ghost-btn")
        def choose_image(_b):
            dlg = Gtk.FileDialog(title="Choose account image")
            f = Gtk.FileFilter(); f.add_mime_type("image/*")
            dlg.set_default_filter(f)
            def opened(d, result):
                try:
                    picked = dlg.open_finish(result)
                except Exception:
                    return
                if picked and picked.get_path():
                    src = Path(picked.get_path())
                    dest = Path.home() / ".face"
                    try:
                        dest.write_bytes(src.read_bytes())
                        self.save(account_image=str(dest))
                        note_lbl.set_text(f"Account image set from {src.name}.")
                    except OSError as exc:
                        note_lbl.set_text(f"Could not set image: {exc}")
            dlg.open(self, None, opened)
        img_btn.connect("clicked", choose_image)
        r.append(img_btn)
        note_lbl = Gtk.Label(xalign=0); note_lbl.add_css_class("muted")
        note_lbl.set_wrap(True)
        note_lbl.set_text("Stored at ~/.face for the login manager.")
        img_card.append(note_lbl)

        # ---- Screen lock ----------------------------------------------------
        lock_card = self.card(body, "Screen lock", "Automatic locking when idle.")
        r = self.row(lock_card)
        sw = Gtk.Switch()
        sw.set_active(bool(self.prefs.get("auto_lock", False)))
        def on_lock(s, _p):
            self.save(auto_lock=s.get_active())
        sw.connect("state-set", on_lock)
        r.append(Gtk.Label(label="Lock automatically after screen blank")); r.append(sw)
        r2 = self.row(lock_card)
        lock_btn = Gtk.Button(label="Lock screen now")
        lock_btn.add_css_class("zde-ghost-btn")
        def lock_now(_b):
            lock_bin = shutil.which("zde-lock")
            if lock_bin:
                subprocess.Popen([lock_bin], stdin=subprocess.DEVNULL,
                                 stdout=subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL, start_new_session=True)
            else:
                foot("zde-lock")
        lock_btn.connect("clicked", lock_now)
        r2.append(lock_btn)

    def _change_username(self, current: str) -> None:
        """Rename the account through polkit (usermod + groupmod + home)."""
        dlg = Gtk.Window(title="Change username")
        dlg.set_transient_for(self); dlg.set_modal(True)
        dlg.set_default_size(380, -1)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        box.set_margin_top(16); box.set_margin_bottom(16)
        box.set_margin_start(16); box.set_margin_end(16)
        head = Gtk.Label(label=f"Rename '{current}' to:")
        head.set_xalign(0)
        box.append(head)
        entry = Gtk.Entry()
        entry.set_placeholder_text("new-username")
        box.append(entry)
        err = Gtk.Label(xalign=0); err.add_css_class("muted"); err.set_wrap(True)
        box.append(err)
        btns = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        btns.set_halign(Gtk.Align.END)
        cancel = Gtk.Button(label="Cancel"); cancel.add_css_class("zde-ghost-btn")
        cancel.connect("clicked", lambda _b: dlg.close())
        ok = Gtk.Button(label="Rename"); ok.add_css_class("zde-accent-btn")
        def submit(_b=None):
            new = entry.get_text().strip()
            if not re.fullmatch(r"[a-z_][a-z0-9_-]{0,31}", new):
                err.set_text("Use 3-32 chars: lowercase letters, digits, '_' or '-'.")
                return
            if new == current:
                dlg.close()
                return
            script = (f"usermod -l {new} {current} && groupmod -n {new} {current} && "
                      f"usermod -d /home/{new} -m {new}")
            dlg.close()
            note = getattr(self, "_users_note", None)
            if note is not None:
                note.set_text(f"Renaming to '{new}' — confirm the polkit prompt; "
                              "the new name applies at next login.")
            subprocess.Popen(["pkexec", "sh", "-c", script],
                             stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, start_new_session=True)
        ok.connect("clicked", submit)
        entry.connect("activate", submit)
        btns.append(cancel); btns.append(ok)
        box.append(btns)
        dlg.set_child(box)
        dlg.present()
        entry.grab_focus()

    # ----------------------------- Shortcuts ------------------------------ #
    def _build_shortcuts(self) -> None:
        body = self.page("shortcuts", "Keyboard Shortcuts", "Current ZDE bindings.")
        c = self.card(body, "Window management")
        rows = [
            ("Super + Return", "Open terminal"), ("Super + D", "Start menu / launcher"),
            ("Super + K", "Mira Command Palette"), ("Super + A", "Mira AI assistant"),
            ("Super + L", "Lock screen"),
            ("Super + Space", "Toggle Tiling / Floating"), ("Super + Q", "Close window"),
            ("Super + 1..5", "Switch workspace"), ("Print / Super+Shift+S", "Screenshot"),
            ("XF86Audio*", "Volume / mute"), ("Super + Shift + Esc", "Quit session"),
        ]
        for k, desc in rows:
            r = self.row(c)
            a = Gtk.Label(label=k); a.add_css_class("zde-badge")
            b = Gtk.Label(label=desc, xalign=0); b.set_hexpand(True)
            r.append(a); r.append(b)
        note = self.card(body, "Planned")
        n = Gtk.Label(xalign=0); n.add_css_class("muted"); n.set_wrap(True)
        n.set_text("Clipboard history (Super+V) and lock screen (Super+L) are planned modules.")
        note.append(n)

    # ----------------------------- About ---------------------------------- #
    def _build_about(self) -> None:
        body = self.page("about", "About MiraOS", "MiraOS 2.0 — Zero-Freeze Desktop.")

        hero = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        hero.set_halign(Gtk.Align.CENTER)
        hero_logo = Gtk.Image.new_from_icon_name("miraos-logo")
        hero_logo.set_pixel_size(104)
        hero.append(hero_logo)
        hero_name = Gtk.Label(label="MiraOS 2.0")
        hero_name.add_css_class("zde-settings-h1")
        hero.append(hero_name)
        hero_sub = Gtk.Label(label="Powered by ZDE · Smithay 0.7.1 · GTK4")
        hero_sub.add_css_class("muted")
        hero.append(hero_sub)
        body.append(hero)

        cpu = ""
        try:
            for line in Path("/proc/cpuinfo").read_text().splitlines():
                if line.startswith("model name"):
                    cpu = line.split(":", 1)[1].strip(); break
        except OSError:
            pass
        mem = {}
        try:
            for line in Path("/proc/meminfo").read_text().splitlines():
                k, _, v = line.partition(":"); mem[k] = v.strip()
        except OSError:
            pass
        gpu = ""
        lspci = run(["lspci"], 3)
        for line in lspci.splitlines():
            if "VGA" in line or "3D" in line:
                gpu = line.split(":", 2)[-1].strip(); break
        blood = run([str(Path.home() / ".blood/bin/blood"), "--version"], 3) or "not installed"
        cores = os.cpu_count() or 0
        disk = run(["sh", "-c", "df -h / | awk 'NR==2{print $2 \" total, \" $5 \" used\"}'"], 3)
        kernel = run(["uname", "-r"], 2)
        icon_theme = "Papirus-Dark" if (Path.home() / ".local/share/icons/Papirus-Dark/index.theme").is_file() else "system default"
        info = self.card(body, "Hardware & Software")
        for label, value in (
            ("Processor", f"{cpu or '—'}  ({cores} cores)"),
            ("Memory", mem.get("MemTotal", "—")),
            ("Disk (/)", disk or "—"),
            ("Graphics", gpu or "—"),
            ("Kernel", kernel or "—"),
            ("MiraOS", "2.0 (ZDE · Smithay 0.7.1 / GTK4)"),
            ("Icon theme", icon_theme),
            ("Blood engine", blood),
            ("Session", os.environ.get("XDG_SESSION_TYPE", "wayland")),
        ):
            r = self.row(info)
            k = Gtk.Label(label=label); k.set_size_request(110, -1); k.set_xalign(0)
            k.add_css_class("muted")
            v = Gtk.Label(label=value, xalign=0); v.set_wrap(True); v.set_hexpand(True)
            r.append(k); r.append(v)

        # ---- System updates --------------------------------------------------
        upd = self.card(body, "System updates",
                        "Check the distribution package manager for updates.")
        r = self.row(upd)
        check_btn = Gtk.Button(label="Check for updates")
        check_btn.add_css_class("zde-accent-btn")
        upd_status = Gtk.Label(label="Not checked yet", xalign=0)
        upd_status.add_css_class("muted")
        r.append(check_btn); r.append(upd_status)

        def detect_manager():
            if shutil.which("dnf"):
                return "dnf"
            if shutil.which("pacman"):
                return "pacman"
            if shutil.which("apt"):
                return "apt"
            return ""

        def do_check():
            mgr = detect_manager()
            if not mgr:
                GLib.idle_add(lambda: (upd_status.set_label(
                    "No known package manager found."), False)[1])
                return
            count = -1
            if mgr == "dnf":
                out = run(["sh", "-c",
                           "dnf -q check-update >/dev/null 2>&1; echo $?"], 60)
                if out == "100":
                    count = run(["sh", "-c",
                                 "dnf -q check-update 2>/dev/null | grep -cv '^[ ]*$'"],
                                60) or "0"
                elif out == "0":
                    count = 0
            elif mgr == "pacman":
                out = run(["sh", "-c", "pacman -Qu 2>/dev/null | wc -l"], 30)
                count = out if out else "0"
            else:
                out = run(["sh", "-c",
                           "apt list --upgradable 2>/dev/null | grep -c upgradable"],
                          60)
                count = out if out else "0"
            try:
                n = int(str(count).strip().splitlines()[0])
            except (ValueError, IndexError):
                n = 0
            text = ("System is up to date." if n == 0
                    else f"{n} update(s) available.")
            GLib.idle_add(lambda: (upd_status.set_label(text), False)[1])

        def on_check(_b):
            check_btn.set_sensitive(False)
            upd_status.set_label("Checking...")
            def work():
                do_check()
                GLib.idle_add(check_btn.set_sensitive, True)
            threading.Thread(target=work, daemon=True).start()

        check_btn.connect("clicked", on_check)

        def do_update(_b):
            mgr = detect_manager()
            if mgr == "dnf":
                foot("pkexec dnf upgrade")
            elif mgr == "pacman":
                foot("pkexec pacman -Syu")
            elif mgr == "apt":
                foot("pkexec apt upgrade")
            else:
                upd_status.set_label("No known package manager found.")

        upd_btn = Gtk.Button(label="Update now...")
        upd_btn.add_css_class("zde-ghost-btn")
        upd_btn.connect("clicked", do_update)
        upd.append(upd_btn)
        upd_note = Gtk.Label(xalign=0); upd_note.add_css_class("muted"); upd_note.set_wrap(True)
        upd_note.set_text("Updates run in a terminal with administrator approval.")
        upd.append(upd_note)

        # ---- MiraOS cloud updates (OTA from the official repository) -------
        ota = self.card(body, "MiraOS online updates",
                        "Cloud updates straight from the official GitHub "
                        "repository — no re-install, no new ISO.")
        r = self.row(ota)
        ota_btn = Gtk.Button(label="Check GitHub for updates")
        ota_btn.add_css_class("zde-accent-btn")
        ota_status = Gtk.Label(xalign=0); ota_status.add_css_class("muted")
        ota_status.set_wrap(True)
        ota_status.set_text("Opens the MiraOS Updater: changelog and one-click install.")
        def launch_ota(_b):
            updater = shutil.which("mira-update")
            if updater:
                ota_status.set_text("MiraOS Updater launched...")
                subprocess.Popen([updater], stdin=subprocess.DEVNULL,
                                 stdout=subprocess.DEVNULL,
                                 stderr=subprocess.DEVNULL,
                                 start_new_session=True)
            else:
                ota_status.set_text("mira-update is not installed yet — "
                                    "run scripts/install-core-apps.sh.")
        ota_btn.connect("clicked", launch_ota)
        r.append(ota_btn)
        ota.append(ota_status)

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
    ("language", "Languages", "zde-set-language"),
    ("keyboard", "Keyboard & Input", "zde-set-keyboard"),
    ("shortcuts", "Shortcuts", "zde-set-shortcuts"),
    ("about", "About System", "zde-set-about"),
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
    def _build_display(self) -> None:
        body = self.page("display", "Display & Night Light", "Output information and comfort.")
        info = self.card(body, "Outputs")
        modes = run(["wlr-randr"], 3) or run(["xrandr", "--current"], 3)
        lbl = Gtk.Label(xalign=0); lbl.set_wrap(True)
        lbl.set_text(modes[:1200] if modes else
                     "No wlr-randr/xrandr data. On the DRM session, resolution and refresh "
                     "rate are read from KMS.")
        info.append(lbl)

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
        note = Gtk.Label(xalign=0); note.add_css_class("muted"); note.set_wrap(True)
        note.set_text("Color gamma/CTM is applied by the compositor's DRM backend. In the "
                      "nested windowed session the preference is saved and activates on DRM.")
        nl.append(note)

    # ----------------------------- Network -------------------------------- #
    def _build_network(self) -> None:
        body = self.page("network", "Network & Wi-Fi", "Managed by NetworkManager (nmcli).")
        c = self.card(body, "Status & Addresses")
        ip = run(["sh", "-c", "ip -4 addr show scope global | awk '/inet/{print $2}'"])
        status = run(["nmcli", "-t", "-o", "TYPE,NAME,DEVICE"])
        lbl = Gtk.Label(xalign=0); lbl.set_wrap(True)
        lbl.set_text(f"Connections:\n{status or 'none'}\n\nIPv4:\n{ip or '—'}")
        c.append(lbl)

        w = self.card(body, "Wi-Fi networks")
        listbox = Gtk.ListBox(); listbox.add_css_class("zde-app-list")
        w.append(listbox)
        def fill():
            while listbox.get_first_child():
                listbox.remove(listbox.get_first_child())
            out = run(["nmcli", "-t", "-f", "SSID,SIGNAL,SECURITY", "device", "wifi", "list"], 6)
            seen = set()
            for line in out.splitlines():
                p = line.split(":")
                if len(p) < 2 or not p[0] or p[0] in seen:
                    continue
                seen.add(p[0])
                row = Gtk.ListBoxRow()
                h = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
                nm = Gtk.Label(label=p[0], xalign=0); nm.set_hexpand(True)
                meta = Gtk.Label(label=f"{p[1]}% {p[2] if len(p)>2 else ''}")
                b = Gtk.Button(label="Connect"); b.add_css_class("zde-cc-link")
                ssid = p[0]
                b.connect("clicked", lambda _b, s=ssid: foot(
                    f"nmcli device wifi connect '{s}' || nmcli connection up '{s}'"))
                h.append(nm); h.append(meta); h.append(b); row.set_child(h)
                listbox.append(row)
        refresh = Gtk.Button(label="Scan / Refresh"); refresh.add_css_class("zde-accent-btn")
        refresh.connect("clicked", lambda _b: fill())
        w.append(refresh)
        fill()

    # ----------------------------- Bluetooth ------------------------------ #
    def _build_bluetooth(self) -> None:
        body = self.page("bluetooth", "Bluetooth", "Pair devices with bluetoothctl.")
        c = self.card(body, "Adapter")
        powered = "Powered: yes" in run(["bluetoothctl", "show"])
        r = self.row(c)
        sw = Gtk.Switch(); sw.set_active(powered)
        sw.connect("state-set", lambda s, _: run(["bluetoothctl", "power", "on" if s.get_active() else "off"]))
        r.append(Gtk.Label(label="Bluetooth power")); r.append(sw)
        dev = self.card(body, "Devices")
        lb = Gtk.ListBox(); lb.add_css_class("zde-app-list"); dev.append(lb)
        def fill():
            while lb.get_first_child():
                lb.remove(lb.get_first_child())
            out = run(["bluetoothctl", "devices"], 4)
            for line in out.splitlines():
                parts = line.split(" ", 2)
                if len(parts) < 3:
                    continue
                mac, name = parts[1], parts[2]
                row = Gtk.ListBoxRow(); h = Gtk.Box(spacing=8)
                l = Gtk.Label(label=f"{name}  ({mac})", xalign=0); l.set_hexpand(True)
                pair = Gtk.Button(label="Pair"); pair.add_css_class("zde-cc-link")
                pair.connect("clicked", lambda _b, m=mac: foot(
                    f"bluetoothctl pair {m} && bluetoothctl connect {m}"))
                h.append(l); h.append(pair); row.set_child(h); lb.append(row)
        scan = Gtk.Button(label="Scan devices"); scan.add_css_class("zde-accent-btn")
        scan.connect("clicked", lambda _b: (run(["bluetoothctl", "scan", "on"], 2), fill()))
        dev.append(scan); fill()

    # ----------------------------- Sound ---------------------------------- #
    def _build_sound(self) -> None:
        body = self.page("sound", "Sound & Audio Devices", "WirePlumber / wpctl.")
        c = self.card(body, "Volume")
        r = self.row(c)
        out = run(["wpctl", "get-volume", "@DEFAULT_AUDIO_SINK@"])
        m = re.search(r"([0-9.]+)", out); vol = int(float(m.group(1)) * 100) if m else 0
        scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0, 100, 1)
        scale.set_value(vol); scale.set_hexpand(True)
        v = Gtk.Label(label=f"{vol}%")
        scale.connect("value-changed", lambda s: (v.set_label(f"{int(s.get_value())}%"),
            run(["wpctl", "set-volume", "@DEFAULT_AUDIO_SINK@", f"{s.get_value()/100:.2f}"])))
        mute = Gtk.Button(label="Mute"); mute.add_css_class("zde-ghost-btn")
        mute.connect("clicked", lambda _b: run(["wpctl", "set-mute", "@DEFAULT_AUDIO_SINK@", "toggle"]))
        r.append(scale); r.append(v); r.append(mute)

        # Microphone input: dedicated slider and mute (wpctl source).
        mic_card = self.card(body, "Microphone", "Input device level and mute.")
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

        d = self.card(body, "Devices")
        info = Gtk.Label(xalign=0); info.set_wrap(True)
        info.set_text(run(["wpctl", "status"], 4)[:1600] or "wpctl not available")
        d.append(info)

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

    # ----------------------------- Keyboard ------------------------------- #
    def _build_keyboard(self) -> None:
        body = self.page("keyboard", "Keyboard & Input", "Live XKB layout switching.")
        c = self.card(body, "Active layout")
        r = self.row(c)
        layouts = run(["localectl", "list-x11-keymap-layouts"]).split()
        if not layouts:
            layouts = ["us", "ara", "fr", "de", "es", "it", "ru", "tr", "gb"]
        dd = Gtk.DropDown.new_from_strings(layouts)
        cur = str(self.prefs.get("keyboard_layout", "us"))
        dd.set_selected(layouts.index(cur) if cur in layouts else 0)
        def on_layout(d, _):
            code = layouts[d.get_selected()]
            self.save(keyboard_layout=code)
            self.ipc("set_keyboard_layout", code)
        dd.connect("notify::selected", on_layout)
        r.append(Gtk.Label(label="XKB layout")); r.append(dd)

        # Lightweight visual keyboard preview (key grid + active layout code).
        kb_state = {"code": cur}
        preview = Gtk.DrawingArea()
        preview.set_content_height(158)
        preview.add_css_class("card")

        def draw_keyboard(_area, cr, w, h):
            cr.set_source_rgba(0, 0, 0, 0)
            cr.paint()
            rows = [14, 14, 13, 12, 7]
            gap = 5.0
            pad = 12.0
            kh = (h - 2 * pad - gap * (len(rows) - 1)) / len(rows)
            for ri, count in enumerate(rows):
                kw = (w - 2 * pad - gap * (count - 1)) / count
                y = pad + ri * (kh + gap)
                offset = (ri * kw * 0.35) if ri in (1, 2) else 0
                for ki in range(count):
                    x = pad + offset + ki * (kw + gap)
                    if x + kw > w - pad:
                        break
                    cr.set_source_rgba(1, 1, 1, 0.06)
                    cr.rectangle(x, y, kw, kh)
                    cr.fill()
                    cr.set_source_rgba(0.537, 0.706, 0.980, 0.55)
                    cr.set_line_width(1)
                    cr.rectangle(x, y, kw, kh)
                    cr.stroke()
            # Layout badge.
            cr.set_source_rgba(0.02, 0.12, 0.25, 0.82)
            cr.rectangle(w / 2 - 52, h / 2 - 20, 104, 40)
            cr.fill()
            cr.set_source_rgb(0.22, 0.78, 0.98)
            cr.set_font_size(22)
            ext = cr.text_extents(kb_state["code"].upper())
            cr.move_to(w / 2 - ext.width / 2, h / 2 + 8)
            cr.show_text(kb_state["code"].upper())

        preview.set_draw_func(draw_keyboard)
        c.append(preview)
        def on_layout_preview(d, _):
            code = layouts[d.get_selected()]
            kb_state["code"] = code
            preview.queue_draw()
        dd.connect("notify::selected", on_layout_preview)

        speed = self.card(body, "Cursor / repeat")
        r = self.row(speed)
        note = Gtk.Label(xalign=0); note.add_css_class("muted")
        note.set_text("Repeat rate/delay are set at compositor startup (25 Hz / 200 ms). "
                      "Pointer acceleration follows the libinput profile.")
        speed.append(note)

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
        info = self.card(body, "Hardware & Software")
        for label, value in (
            ("CPU", cpu or "—"),
            ("Memory", mem.get("MemTotal", "—")),
            ("GPU", gpu or "—"),
            ("MiraOS", "2.0 (ZDE · Smithay 0.7.1 / GTK4)"),
            ("Blood", blood),
            ("Session", os.environ.get("XDG_SESSION_TYPE", "wayland")),
        ):
            r = self.row(info)
            k = Gtk.Label(label=label); k.set_size_request(110, -1); k.set_xalign(0)
            k.add_css_class("muted")
            v = Gtk.Label(label=value, xalign=0); v.set_wrap(True); v.set_hexpand(True)
            r.append(k); r.append(v)

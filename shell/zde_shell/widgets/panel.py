"""الشريط العلوي — layer-shell أصلي، أو تراجع Standalone عبر عنوان zde-panel.

كل عمليات النظام (wpctl/nmcli) إما سريعة ومحددة المهلة، أو تُنفَّذ في خيط
عامل قصير مع تحديث الواجهة عبر GLib.idle_add، حتى لا تتجمد واجهة GTK.
"""

from __future__ import annotations

import os
import re
import subprocess
import threading
import time

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("GLib", "2.0")
gi.require_version("Pango", "1.0")
from gi.repository import Gdk, GLib, Gtk, Pango  # noqa: E402

from ..control_center import build_control_center  # noqa: E402

PANEL_HEIGHT = 46
MAX_WORKSPACES = 5

HAS_LAYER_SHELL = False
# يُضبط هذا المتغير من نقطة الدخول عند تعذّر LD_PRELOAD الخاص بـ gtk4-layer-shell.
if os.environ.get("ZDE_NO_LAYER_SHELL") != "1":
    try:
        gi.require_version("Gtk4LayerShell", "1.0")
        from gi.repository import Gtk4LayerShell  # noqa: E402

        HAS_LAYER_SHELL = True
    except (ValueError, ImportError):
        HAS_LAYER_SHELL = False


# --------------------------------------------------------------------------- #
# استعلامات النظام (نقية قدر الإمكان)
# --------------------------------------------------------------------------- #
def _run(argv: list[str], timeout: float = 2.0) -> tuple[int, str, str]:
    try:
        p = subprocess.run(argv, capture_output=True, text=True, timeout=timeout)
        return p.returncode, p.stdout.strip(), p.stderr.strip()
    except (OSError, subprocess.TimeoutExpired) as exc:
        return 127, "", str(exc)


def query_audio() -> tuple[bool, int, str]:
    """يعيد (muted, volume_percent, detail). أمر خفيف مناسب للاستقصاء الدوري."""
    rc, out, err = _run(["wpctl", "get-volume", "@DEFAULT_AUDIO_SINK@"], timeout=1.0)
    if rc != 0:
        # تراجع إلى amixer إن غاب wpctl.
        rc2, out2, _ = _run(["amixer", "sget", "Master"], timeout=1.0)
        if rc2 == 0:
            m = re.search(r"\[(\d+)%\]", out2)
            vol = int(m.group(1)) if m else 0
            muted = "[off]" in out2
            return muted, vol, out2.splitlines()[0] if out2 else ""
        return False, 0, err or "audio unavailable"
    m = re.search(r"Volume:\s*([0-9.]+)", out)
    vol = int(round(float(m.group(1)) * 100)) if m else 0
    muted = "MUTED" in out.upper()
    return muted, max(0, min(100, vol)), out


def set_audio_volume(fraction: float) -> None:
    fraction = max(0.0, min(1.0, fraction))
    _run(["wpctl", "set-volume", "@DEFAULT_AUDIO_SINK@", f"{fraction:.2f}"], timeout=1.0)


def change_audio_volume(delta: float) -> None:
    sign = "+" if delta >= 0 else "-"
    _run(
        ["wpctl", "set-volume", "@DEFAULT_AUDIO_SINK@", f"{abs(delta):.2f}{sign}"],
        timeout=1.0,
    )


def toggle_audio_mute() -> None:
    _run(["wpctl", "set-mute", "@DEFAULT_AUDIO_SINK@", "toggle"], timeout=1.0)


def query_network() -> tuple[str, str]:
    """يعيد (kind, label) حيث kind ∈ wifi/ethernet/none/unknown."""
    rc, out, _ = _run(["nmcli", "-t", "-o", "TYPE,NAME"], timeout=1.2)
    if rc == 0 and out:
        for line in out.splitlines():
            low = line.lower()
            if "wifi" in low or "wireless" in low:
                return "wifi", "Wi-Fi"
            if "ethernet" in low or "ether" in low:
                return "ethernet", "Ethernet"
    # حالة الراديو/الاتصال المختصرة
    rc2, out2, _ = _run(["nmcli", "-t", "-f", "DEVICE,TYPE,STATE", "device"], timeout=1.2)
    if rc2 == 0:
        for line in out2.splitlines():
            parts = line.split(":")
            if len(parts) >= 3 and parts[2] == "connected":
                kind = "wifi" if parts[1] == "wifi" else "ethernet"
                return kind, ("Wi-Fi" if kind == "wifi" else "Ethernet")
    return "none", "—"


def query_wifi_networks() -> list[tuple[str, int, bool]]:
    """قائمة (SSID, signal, secured). تُستدعى في خيط عامل فقط."""
    rc, out, _ = _run(
        ["nmcli", "-t", "-f", "SSID,SIGNAL,SECURITY", "device", "wifi", "list"],
        timeout=4.0,
    )
    nets: list[tuple[str, int, bool]] = []
    if rc != 0:
        return nets
    for line in out.splitlines():
        # nmcli -t يهرب النقطتين العريضتين بـ '\'
        parts = line.split(":")
        if len(parts) < 3:
            continue
        ssid = parts[0].replace("\\:", ":").strip()
        if not ssid:
            continue
        try:
            signal = int(parts[1])
        except ValueError:
            signal = 0
        secured = bool(parts[2].strip())
        if not any(n[0] == ssid for n in nets):
            nets.append((ssid, signal, secured))
    nets.sort(key=lambda n: n[1], reverse=True)
    return nets


def wifi_radio(enable: bool) -> None:
    _run(["nmcli", "radio", "wifi", "on" if enable else "off"], timeout=2.0)


def connect_wifi(ssid: str, password: str | None) -> tuple[bool, str]:
    argv = ["nmcli", "device", "wifi", "connect", ssid]
    if password:
        argv += ["password", password]
    rc, out, err = _run(argv, timeout=12.0)
    return rc == 0, (out or err)


# --------------------------------------------------------------------------- #
# اللوحة
# --------------------------------------------------------------------------- #
class Panel(Gtk.ApplicationWindow):
    def __init__(
        self,
        app: Gtk.Application,
        on_open_launcher,
        on_close_window,
        on_workspace,
        on_toggle_layout=None,
        on_screenshot=None,
        on_open_ai=None,
        max_workspaces: int = MAX_WORKSPACES,
    ):
        super().__init__(application=app)
        self.on_open_launcher = on_open_launcher
        self.on_close_window = on_close_window
        self.on_workspace = on_workspace
        self.on_toggle_layout = on_toggle_layout
        self.on_screenshot = on_screenshot
        self.on_open_ai = on_open_ai
        self.max_workspaces = max_workspaces

        self._muted = False
        self._volume = 0
        self._layout_mode = "tiling"
        self._syncing_scale = False
        self._volume_source = 0
        self._pending_volume = 0.0
        self._selected_ssid: str | None = None

        self.set_decorated(False)
        self.set_resizable(False)
        # النافذة شفافة؛ الكبسولة الداخلية تحمل الخلفية الزجاجية.
        self.add_css_class("zde-panel-window")
        self.add_css_class("zde-panel")

        root = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        root.add_css_class("zde-pill")
        self.set_child(root)

        # زر قائمة ابدأ (بعلامة Z)
        menu_btn = Gtk.Button(label="Z")
        menu_btn.add_css_class("zde-start")
        menu_btn.set_tooltip_text("قائمة ابدأ / مشغّل التطبيقات (Mod+D)")
        menu_btn.connect("clicked", lambda _b: self.on_open_launcher())
        root.append(menu_btn)

        # حبّة مساحات العمل
        self.ws_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=2)
        self.ws_box.add_css_class("zde-ws-pill")
        root.append(self.ws_box)
        self.ws_buttons: list[Gtk.Button] = []
        for i in range(max_workspaces):
            btn = Gtk.Button(label=str(i + 1))
            btn.add_css_class("zde-ws")
            btn.set_tooltip_text(f"مساحة العمل {i + 1} (Mod+{i + 1})")
            btn.connect("clicked", lambda _b, idx=i: self.on_workspace(idx))
            self.ws_buttons.append(btn)
            self.ws_box.append(btn)
        self._set_active_ws(0)

        # زر تبديل التخطيط
        self.layout_btn = Gtk.Button(label="▦")
        self.layout_btn.add_css_class("zde-icon-btn")
        self.layout_btn.set_tooltip_text("تبديل التخطيط (Mod+Space)")
        if self.on_toggle_layout is not None:
            self.layout_btn.connect("clicked", lambda _b: self.on_toggle_layout())
        root.append(self.layout_btn)

        # عنوان توافقي (تُحدّثه الأحداث) لكنه غير معروض؛ شريط المهام يحل محله.
        self.title_label = Gtk.Label(label="zde")
        self.title_label.add_css_class("zde-title")

        # شريط المهام التفاعلي: أزرار النوافذ المفتوحة (M3 active-pill).
        task_scroll = Gtk.ScrolledWindow()
        task_scroll.set_policy(Gtk.PolicyType.AUTOMATIC, Gtk.PolicyType.NEVER)
        task_scroll.set_hexpand(True)
        task_scroll.set_min_content_height(34)
        self.taskbar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        self.taskbar.add_css_class("zde-taskbar")
        self.taskbar.set_halign(Gtk.Align.CENTER)
        task_scroll.set_child(self.taskbar)
        root.append(task_scroll)

        # ساعة توافقية يحدّثها المؤقت (غير معروضة؛ مركز التحكم يعرض الساعة).
        self.clock_label = Gtk.Label(label="")
        self.clock_label.add_css_class("zde-clock")

        # تُنشأ عناصر الصوت/الشبكة القديمة للحفاظ على عمل المؤقتات فقط،
        # دون إظهار أزرارها؛ مركز التحكم الموحد يحل محلها.
        self.audio_btn = Gtk.MenuButton()
        self.audio_btn.add_css_class("zde-icon-btn")
        self.audio_popover = self._build_audio_popover()
        self.audio_btn.set_popover(self.audio_popover)

        self.net_btn = Gtk.MenuButton()
        self.net_btn.add_css_class("zde-icon-btn")
        self.net_btn.set_icon_name("network-offline-symbolic")
        self.net_popover = self._build_network_popover()
        self.net_btn.set_popover(self.net_popover)

        # كبسولة مركز التحكم الموحد (شبكة/صوت/طاقة/لغة/إشعارات/ساعة).
        self.control_center = build_control_center(self)
        root.append(self.control_center)

        # زر إعدادات سريع
        settings_btn = Gtk.Button()
        settings_btn.set_icon_name("preferences-system-symbolic")
        settings_btn.add_css_class("zde-icon-btn")
        settings_btn.set_tooltip_text("Settings")
        settings_btn.connect("clicked", self._open_settings)
        root.append(settings_btn)

        # إغلاق النافذة النشطة
        close_btn = Gtk.Button()
        close_btn.set_icon_name("window-close-symbolic")
        close_btn.add_css_class("zde-icon-btn")
        close_btn.set_tooltip_text("إغلاق النافذة النشطة (Mod+Q)")
        close_btn.connect("clicked", lambda _b: self.on_close_window())
        root.append(close_btn)

        # ---- زر Mira AI (يفتح مساعد الذكاء الاصطناعي؛ Mod+A) ----
        ai_btn = Gtk.Button()
        ai_btn.set_icon_name("mira-ai")
        ai_btn.add_css_class("zde-icon-btn")
        ai_btn.set_tooltip_text("Mira AI — مساعد ذكي (Mod+A)")
        ai_btn.connect("clicked", lambda _b: (
            self.on_open_ai() if self.on_open_ai else None
        ))

        # ---- إعادة تنظيم الشريط: يسار (Start) | وسط (مساحات+تخطيط+مهام) | يمين (حالة) ----
        left_cluster = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        center_cluster = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        right_cluster = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        for w in (menu_btn, ai_btn):
            root.remove(w); left_cluster.append(w)
        for w in (self.ws_box, self.layout_btn, task_scroll):
            root.remove(w); center_cluster.append(w)
        for w in (self.control_center, settings_btn, close_btn):
            root.remove(w); right_cluster.append(w)

        # مساحات العمل وزر التخطيط اختياريان (مفتاح "Show Workspaces on Panel")؛
        # الافتراضي: مخفيان ليبقى منتصف الشريط للأيقونات فقط.
        try:
            from .. import preferences
            _show_ws = bool(preferences.load().get("show_workspaces", False))
        except Exception:
            _show_ws = False
        self.set_show_workspaces(_show_ws)

        # حدّ عرض منطقة المهام حتى لا تزاحم مجموعتي الطرفين؛ تمرير أفقي عند الحاجة.
        task_scroll.set_hexpand(True)
        task_scroll.set_size_request(380, 34)
        center_cluster.set_hexpand(True)

        dock = Gtk.CenterBox()
        dock.add_css_class("zde-pill")
        dock.set_hexpand(True)
        dock.set_start_widget(left_cluster)
        dock.set_center_widget(center_cluster)
        dock.set_end_widget(right_cluster)
        self.set_child(dock)
        self._dock = dock

        # إجبار عرض سطح الشريط على عرض الشاشة الكامل (الهوامش الداخلية 12px).
        mon_w = 1280
        try:
            display = Gdk.Display.get_default()
            if display is not None:
                monitors = display.get_monitors()
                mon = monitors.get_item(0)
                if mon is not None:
                    mon_w = max(mon_w, int(mon.get_geometry().width))
        except Exception:
            pass
        self.set_default_size(mon_w, PANEL_HEIGHT)
        self.set_size_request(mon_w, -1)

        if HAS_LAYER_SHELL:
            Gtk4LayerShell.init_for_window(self)
            Gtk4LayerShell.set_layer(self, Gtk4LayerShell.Layer.TOP)
            # شريط سفلي عائم (Material 3 Floating Dock): تثبيت أسفل/يمين/يسار.
            for edge in (
                Gtk4LayerShell.Edge.BOTTOM,
                Gtk4LayerShell.Edge.LEFT,
                Gtk4LayerShell.Edge.RIGHT,
            ):
                Gtk4LayerShell.set_anchor(self, edge, True)
            Gtk4LayerShell.set_exclusive_zone(self, PANEL_HEIGHT)
            Gtk4LayerShell.set_namespace(self, "zde-panel")
            # لا تأخذ التركيز من النوافذ العادية.
            try:
                Gtk4LayerShell.set_keyboard_mode(
                    self, Gtk4LayerShell.KeyboardMode.NONE
                )
            except (AttributeError, TypeError):
                pass
        else:
            self.set_title("zde-panel")
            self.set_default_size(-1, PANEL_HEIGHT)

        # مؤقتات خفيفة: ساعة كل ثانية، صوت كل ثانيتين، شبكة كل 5 ثوانٍ.
        self._tick_clock()
        GLib.timeout_add_seconds(1, self._tick_clock)
        self._refresh_audio()
        GLib.timeout_add_seconds(2, self._refresh_audio)
        self._refresh_network()
        GLib.timeout_add_seconds(5, self._refresh_network)

    # ------------------------- مساحات العمل ------------------------------ #
    def _set_active_ws(self, active: int) -> None:
        for i, btn in enumerate(self.ws_buttons):
            if i == active:
                btn.add_css_class("zde-ws-active")
            else:
                btn.remove_css_class("zde-ws-active")

    def _open_settings(self, _btn=None) -> None:
        self._open_settings_page("appearance")

    def _open_settings_page(self, page: str = "appearance") -> None:
        app = self.get_application()
        opener = getattr(app, "open_settings", None)
        if callable(opener):
            opener(page)

    def set_workspaces(self, n: int) -> None:
        """إعادة بناء أزرار المساحات إذا تغيّر العدد (نادراً)."""
        n = max(1, min(n, MAX_WORKSPACES))
        while len(self.ws_buttons) < n:
            i = len(self.ws_buttons)
            btn = Gtk.Button(label=str(i + 1))
            btn.add_css_class("zde-ws")
            btn.connect("clicked", lambda _b, idx=i: self.on_workspace(idx))
            self.ws_buttons.append(btn)
            self.ws_box.append(btn)
        while len(self.ws_buttons) > n:
            btn = self.ws_buttons.pop()
            self.ws_box.remove(btn)

    def set_show_workspaces(self, visible: bool) -> None:
        """إظهار/إخفاء أزرار مساحات العمل وزر التخطيط في منتصف الشريط.

        مرتبط بمفتاح "Show Workspaces on Panel" في إعدادات Desktop & Dock؛
        عند الإطفاء (الافتراضي) يبقى المنتصف لأيقونات النوافذ فقط.
        """
        visible = bool(visible)
        self.ws_box.set_visible(visible)
        self.layout_btn.set_visible(visible)

    # ------------------------- التخطيط ------------------------------------ #
    def set_layout_mode(self, mode: str) -> None:
        self._layout_mode = mode if mode in ("tiling", "floating") else "tiling"
        if self._layout_mode == "tiling":
            self.layout_btn.set_label("▦")
            self.layout_btn.set_tooltip_text("تخطيط شبكي (tiling) — اضغط للتبديل (Mod+Space)")
        else:
            self.layout_btn.set_label("▭")
            self.layout_btn.set_tooltip_text("تخطيط حر (floating) — اضغط للتبديل (Mod+Space)")

    # ------------------------- الساعة -------------------------------------- #
    def _tick_clock(self) -> bool:
        self.clock_label.set_label(time.strftime("%H:%M"))
        return GLib.SOURCE_CONTINUE

    # ------------------------- الصوت -------------------------------------- #
    def _build_audio_popover(self) -> Gtk.Popover:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        box.set_margin_top(8)
        box.set_margin_bottom(8)
        box.set_margin_start(10)
        box.set_margin_end(10)

        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        self.mute_btn = Gtk.Button(label="كتم")
        self.mute_btn.connect("clicked", lambda _b: self._on_mute_clicked())
        row.append(self.mute_btn)
        self.vol_value = Gtk.Label(label="")
        self.vol_value.set_xalign(1.0)
        self.vol_value.set_hexpand(True)
        row.append(self.vol_value)
        box.append(row)

        self.vol_scale = Gtk.Scale.new_with_range(
            Gtk.Orientation.HORIZONTAL, 0.0, 100.0, 1.0
        )
        self.vol_scale.set_size_request(180, -1)
        self.vol_scale.set_draw_value(False)
        self.vol_scale.connect("value-changed", self._on_scale_changed)
        box.append(self.vol_scale)

        pop = Gtk.Popover()
        pop.set_child(box)
        return pop

    def _on_mute_clicked(self) -> None:
        toggle_audio_mute()
        # تحديث متفائل ثم استقصاء الحقيقة بعد لحظة.
        GLib.timeout_add(120, self._refresh_audio)

    def _on_scale_changed(self, scale: Gtk.Scale) -> None:
        if self._syncing_scale:
            return
        value = scale.get_value()
        self.vol_value.set_label(f"{int(value)}%")
        self._pending_volume = value / 100.0
        if self._volume_source:
            GLib.source_remove(self._volume_source)
        self._volume_source = GLib.timeout_add(120, self._flush_volume)

    def _flush_volume(self) -> bool:
        self._volume_source = 0
        set_audio_volume(self._pending_volume)
        GLib.timeout_add(120, self._refresh_audio)
        return GLib.SOURCE_REMOVE

    def _refresh_audio(self) -> bool:
        muted, vol, detail = query_audio()
        self._muted, self._volume = muted, vol
        icon = (
            "audio-volume-muted-symbolic"
            if muted or vol == 0
            else "audio-volume-low-symbolic"
            if vol < 35
            else "audio-volume-medium-symbolic"
            if vol < 70
            else "audio-volume-high-symbolic"
        )
        self.audio_btn.set_icon_name(icon)
        self.audio_btn.set_tooltip_text(detail or f"الصوت {vol}%")
        if hasattr(self, "mute_btn"):
            self.mute_btn.set_label("إلغاء الكتم" if muted else "كتم")
            self.vol_value.set_label(f"{vol}%")
            self._syncing_scale = True
            self.vol_scale.set_value(float(vol))
            self._syncing_scale = False
        return GLib.SOURCE_CONTINUE

    def handle_media(self, action: str) -> None:
        """استدعاء فوري عند وصول مفتاح XF86 من المركّب."""
        if action == "mute":
            toggle_audio_mute()
        elif action == "volume_up":
            change_audio_volume(0.05)
        elif action == "volume_down":
            change_audio_volume(-0.05)
        GLib.timeout_add(80, self._refresh_audio)

    # ------------------------- الشبكة ------------------------------------- #
    def _build_network_popover(self) -> Gtk.Popover:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        box.set_margin_top(8)
        box.set_margin_bottom(8)
        box.set_margin_start(10)
        box.set_margin_end(10)
        box.set_size_request(260, -1)

        self.net_status = Gtk.Label(label="…")
        self.net_status.set_xalign(0.0)
        box.append(self.net_status)

        actions = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.wifi_toggle_btn = Gtk.Button(label="إيقاف Wi-Fi")
        self.wifi_toggle_btn.connect("clicked", self._on_toggle_wifi)
        actions.append(self.wifi_toggle_btn)
        refresh_btn = Gtk.Button(label="تحديث")
        refresh_btn.connect("clicked", lambda _b: self._scan_wifi())
        actions.append(refresh_btn)
        box.append(actions)

        self.net_list = Gtk.ListBox()
        self.net_list.set_selection_mode(Gtk.SelectionMode.SINGLE)
        self.net_list.connect("row-activated", self._on_network_row)
        scroll = Gtk.ScrolledWindow()
        scroll.set_min_content_height(150)
        scroll.set_child(self.net_list)
        box.append(scroll)

        pwd_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        # Gtk.Entry مع إخفاء النص أكثر توافقاً من Gtk.PasswordEntry عبر إصدارات GTK4.
        self.pwd_entry = Gtk.Entry()
        self.pwd_entry.set_visibility(False)
        self.pwd_entry.set_input_purpose(Gtk.InputPurpose.PASSWORD)
        self.pwd_entry.set_placeholder_text("كلمة مرور الشبكة المحددة")
        self.pwd_entry.set_hexpand(True)
        pwd_row.append(self.pwd_entry)
        connect_btn = Gtk.Button(label="اتصال")
        connect_btn.connect("clicked", self._on_connect_clicked)
        pwd_row.append(connect_btn)
        box.append(pwd_row)

        pop = Gtk.Popover()
        pop.set_child(box)
        pop.connect("show", lambda _p: self._scan_wifi())
        return pop

    def _refresh_network(self) -> bool:
        kind, label = query_network()
        icon = {
            "wifi": "network-wireless-symbolic",
            "ethernet": "network-wired-symbolic",
        }.get(kind, "network-offline-symbolic")
        self.net_btn.set_icon_name(icon)
        self.net_btn.set_tooltip_text(f"الشبكة: {label}")
        if hasattr(self, "net_status"):
            self.net_status.set_label(f"الحالة: {label}")
        return GLib.SOURCE_CONTINUE

    def _on_toggle_wifi(self, _btn: Gtk.Button) -> None:
        # تبديل متفائل؛ القراءة اللاحقة تصحح الحالة.
        label = self.wifi_toggle_btn.get_label()
        enable = label.startswith("تشغيل")
        self.wifi_toggle_btn.set_label("جارٍ…")

        def work() -> None:
            wifi_radio(enable)
            GLib.idle_add(self._after_wifi_action)

        threading.Thread(target=work, daemon=True).start()

    def _after_wifi_action(self) -> bool:
        self.wifi_toggle_btn.set_label("إيقاف Wi-Fi")
        self._refresh_network()
        self._scan_wifi()
        return GLib.SOURCE_REMOVE

    def _scan_wifi(self) -> None:
        # عرض حالة تحميل فورية.
        while True:
            row = self.net_list.get_first_child()
            if row is None:
                break
            self.net_list.remove(row)
        loading = Gtk.Label(label="جارٍ البحث عن الشبكات…")
        loading.set_xalign(0.0)
        self.net_list.append(loading)

        def work() -> None:
            nets = query_wifi_networks()
            GLib.idle_add(self._populate_wifi, nets)

        threading.Thread(target=work, daemon=True).start()

    def _populate_wifi(self, nets: list[tuple[str, int, bool]]) -> bool:
        while True:
            row = self.net_list.get_first_child()
            if row is None:
                break
            self.net_list.remove(row)
        if not nets:
            empty = Gtk.Label(label="لا توجد شبكات Wi-Fi (أو Wi-Fi متوقف)")
            empty.set_xalign(0.0)
            self.net_list.append(empty)
            self.wifi_toggle_btn.set_label("تشغيل Wi-Fi")
            return GLib.SOURCE_REMOVE
        self.wifi_toggle_btn.set_label("إيقاف Wi-Fi")
        for ssid, signal, secured in nets:
            lock = "" if secured else ""
            row = Gtk.ListBoxRow()
            row._zde_ssid = ssid  # type: ignore[attr-defined]
            box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            name = Gtk.Label(label=ssid)
            name.set_xalign(0.0)
            name.set_hexpand(True)
            sig = Gtk.Label(label=f"{signal}% {lock}")
            box.append(name)
            box.append(sig)
            row.set_child(box)
            self.net_list.append(row)
        return GLib.SOURCE_REMOVE

    def _on_network_row(self, _listbox, row) -> None:
        ssid = getattr(row, "_zde_ssid", None)
        if ssid:
            self._selected_ssid = ssid
            self.net_status.set_label(f"الشبكة المحددة: {ssid}")

    def _on_connect_clicked(self, _btn: Gtk.Button) -> None:
        ssid = self._selected_ssid
        if not ssid:
            self.net_status.set_label("اختر شبكة من القائمة أولاً.")
            return
        password = self.pwd_entry.get_text() or None
        self.net_status.set_label(f"جارٍ الاتصال بـ {ssid}…")

        def work() -> None:
            ok, msg = connect_wifi(ssid, password)
            GLib.idle_add(self._after_connect, ok, msg)

        threading.Thread(target=work, daemon=True).start()

    def _after_connect(self, ok: bool, msg: str) -> bool:
        if ok:
            self.net_status.set_label("تم الاتصال.")
            self.pwd_entry.set_text("")
        else:
            short = (msg or "فشل الاتصال").splitlines()[-1][:120]
            self.net_status.set_label(f"تعذّر الاتصال: {short}")
        self._refresh_network()
        return GLib.SOURCE_REMOVE

    # ------------------------- شريط المهام -------------------------------- #
    @staticmethod
    def _icon_for(app_id: str | None) -> str:
        aid = (app_id or "").lower()
        if aid.startswith("zde-"):
            return aid  # أيقونات ZDE المخصصة متعددة الطبقات
        table = {
            "foot": "utilities-terminal-symbolic",
            "footclient": "utilities-terminal-symbolic",
            "org.gnome.nautilus": "system-file-manager-symbolic",
            "nautilus": "system-file-manager-symbolic",
            "thunar": "system-file-manager-symbolic",
            "dolphin": "system-file-manager-symbolic",
            "firefox": "web-browser-symbolic",
            "org.mozilla.firefox": "web-browser-symbolic",
            "chromium": "web-browser-symbolic",
            "google-chrome": "web-browser-symbolic",
            "org.gnome.texteditor": "text-editor-symbolic",
            "code": "text-editor-symbolic",
            "codium": "text-editor-symbolic",
            "org.gnome.settings": "preferences-system-symbolic",
            "pavucontrol": "audio-volume-high-symbolic",
            "org.gnome.eog": "image-viewer-symbolic",
            "eog": "image-viewer-symbolic",
            "vlc": "video-player-symbolic",
            "mpv": "video-player-symbolic",
        }
        return table.get(aid, "application-x-executable-symbolic")

    def update_windows(self, items: list[dict]) -> None:
        # تفريغ آمن لحاوية شريط المهام.
        while True:
            child = self.taskbar.get_first_child()
            if child is None:
                break
            self.taskbar.remove(child)

        current_ws = getattr(self, "_active_ws", 0)
        for item in items:
            wid = item.get("id")
            title = item.get("title") or item.get("app_id") or "نافذة"
            app_id = item.get("app_id")
            ws = int(item.get("workspace", 0))
            active = bool(item.get("active"))

            btn = Gtk.Button()
            btn.add_css_class("zde-task")
            if active:
                btn.add_css_class("zde-task-active")
            if ws != current_ws:
                btn.add_css_class("zde-task-other")
            btn.set_tooltip_text(f"{title}  ·  مساحة {ws + 1}")

            box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
            img = Gtk.Image.new_from_icon_name(self._icon_for(app_id))
            img.set_pixel_size(16)
            label = Gtk.Label(label=title)
            label.set_max_width_chars(18)
            label.set_ellipsize(Pango.EllipsizeMode.END)
            box.append(img)
            box.append(label)
            btn.set_child(box)

            def focus(_b, window_id=wid):
                app = self.get_application()
                ipc = getattr(app, "ipc", None)
                if ipc is not None and window_id:
                    ipc.send_command("focus_window", int(window_id))

            def close_middle(_gesture, _n, _x, _y, window_id=wid):
                app = self.get_application()
                ipc = getattr(app, "ipc", None)
                if ipc is not None and window_id:
                    ipc.send_command("close_window", int(window_id))

            btn.connect("clicked", focus)
            middle = Gtk.GestureClick.new()
            middle.set_button(2)  # زر الفأرة الأوسط
            middle.connect("pressed", close_middle)
            btn.add_controller(middle)
            self.taskbar.append(btn)

    # ------------------------- تحديث عام ---------------------------------- #
    def update(
        self,
        active_ws: int | None = None,
        title: str | None = None,
        app_id: str | None = None,
    ) -> None:
        if active_ws is not None:
            self._active_ws = active_ws
            self._set_active_ws(active_ws)
        if title:
            self.title_label.set_label(title)
        elif app_id:
            self.title_label.set_label(app_id)
        else:
            self.title_label.set_label("zde")

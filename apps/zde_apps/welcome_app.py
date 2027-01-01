"""MiraOS Welcome — first-boot onboarding wizard.

Steps: language, theme, Mira AI key and a few dock/power preferences.
All choices are merged into the same settings files the shell and Mira AI
already read (~/.config/zde/settings.json and ~/.config/miraos/ai.json),
so no extra service or daemon is introduced.
"""

from __future__ import annotations

import json
from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gtk  # noqa: E402

from .common import get_i18n  # noqa: E402

ZDE_SETTINGS = Path.home() / ".config" / "zde" / "settings.json"
MIRA_DIR = Path.home() / ".config" / "miraos"
AI_CONFIG = MIRA_DIR / "ai.json"
DONE_MARKER = MIRA_DIR / "welcome-done"

LANGUAGES = [
    ("en", "English"), ("ar", "العربية"), ("fr", "Français"),
    ("es", "Español"), ("de", "Deutsch"), ("tr", "Türkçe"),
    ("ru", "Русский"), ("zh", "中文"), ("pt", "Português"),
    ("ur", "اردو"), ("hi", "हिन्दी"), ("id", "Bahasa Indonesia"),
]

THEMES = [
    ("catppuccin-mocha", "Catppuccin Mocha"),
    ("catppuccin-latte", "Catppuccin Latte"),
    ("dracula", "Dracula"),
    ("gruvbox_dark", "Gruvbox Dark"),
    ("one_dark", "One Dark"),
    ("everforest", "Everforest"),
    ("kanagawa", "Kanagawa"),
    ("monokai_pro", "Monokai Pro"),
    ("solarized_dark", "Solarized Dark"),
    ("cyberpunk", "Cyberpunk"),
    ("macos_sonoma", "macOS Sonoma"),
]


def _load_json(path: Path) -> dict:
    try:
        data = json.loads(path.read_text("utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False), "utf-8")


def build_welcome(win: Gtk.ApplicationWindow, _app) -> None:
    win.set_default_size(680, 580)
    prefs = _load_json(ZDE_SETTINGS)
    ai = _load_json(AI_CONFIG)

    root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
    root.set_margin_top(26); root.set_margin_bottom(22)
    root.set_margin_start(30); root.set_margin_end(30)
    win.set_child(root)

    stack = Gtk.Stack()
    stack.set_vexpand(True)
    stack.set_transition_type(Gtk.StackTransitionType.SLIDE_LEFT_RIGHT)
    root.append(stack)

    footer = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
    footer.set_halign(Gtk.Align.END)
    back_btn = Gtk.Button(label="Back")
    back_btn.add_css_class("ghost")
    next_btn = Gtk.Button(label="Next")
    next_btn.add_css_class("primary")
    footer.append(back_btn); footer.append(next_btn)
    root.append(footer)

    state = {
        "language": str(prefs.get("language", "en")),
        "theme": str(prefs.get("theme", "catppuccin-mocha")),
        "ai_key": str(ai.get("api_key", "")),
        "show_workspaces": bool(prefs.get("show_workspaces", False)),
        "power_saving": bool(prefs.get("screen_blank_timeout", 300) != 0),
    }

    # ---- Step 0: welcome ------------------------------------------------- #
    page0 = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
    page0.set_valign(Gtk.Align.CENTER)
    logo = Gtk.Image.new_from_icon_name("miraos-logo")
    logo.set_pixel_size(128)
    logo.set_halign(Gtk.Align.CENTER)
    page0.append(logo)
    h = Gtk.Label(label=get_i18n().tr("Welcome to MiraOS 2.0"))
    h.add_css_class("h1"); h.set_halign(Gtk.Align.CENTER)
    page0.append(h)
    sub = Gtk.Label(label=get_i18n().tr(
        "A fast, zero-freeze desktop built on ZDE and Wayland."))
    sub.add_css_class("muted"); sub.set_halign(Gtk.Align.CENTER)
    page0.append(sub)
    feats = Gtk.Label(
        label="• Full-width floating dock with live tasks\n"
              "• Mira AI assistant (Mod+A) and lock screen (Mod+L)\n"
              "• Unified Mira Store with Wine, Android and VM support\n"
              "• Light on RAM and HDD — no background daemons"
    )
    feats.set_halign(Gtk.Align.CENTER)
    feats.set_xalign(0)
    page0.append(feats)
    stack.add_named(page0, "welcome")

    # ---- Step 1: language ------------------------------------------------ #
    page1 = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
    t1 = Gtk.Label(label=get_i18n().tr("Choose your language")); t1.add_css_class("h1"); t1.set_xalign(0)
    page1.append(t1)
    lang_store = Gtk.StringList.new([name for _code, name in LANGUAGES])
    lang_dd = Gtk.DropDown(model=lang_store)
    codes = [c for c, _n in LANGUAGES]
    if state["language"] in codes:
        lang_dd.set_selected(codes.index(state["language"]))
    page1.append(lang_dd)
    note = Gtk.Label(label="The interface language and right-to-left layout follow this choice.")
    note.add_css_class("muted"); note.set_xalign(0); note.set_wrap(True)
    page1.append(note)
    stack.add_named(page1, "language")

    # ---- Step 2: theme --------------------------------------------------- #
    page2 = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
    t2 = Gtk.Label(label=get_i18n().tr("Pick a theme")); t2.add_css_class("h1"); t2.set_xalign(0)
    page2.append(t2)
    theme_store = Gtk.StringList.new([name for _id, name in THEMES])
    theme_dd = Gtk.DropDown(model=theme_store)
    theme_ids = [i for i, _n in THEMES]
    if state["theme"] in theme_ids:
        theme_dd.set_selected(theme_ids.index(state["theme"]))
    page2.append(theme_dd)
    theme_note = Gtk.Label(label="Fourteen Material-style themes are installed; you can change this later in Settings.")
    theme_note.add_css_class("muted"); theme_note.set_xalign(0); theme_note.set_wrap(True)
    page2.append(theme_note)
    stack.add_named(page2, "theme")

    # ---- Step 3: Mira AI key --------------------------------------------- #
    page3 = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
    t3 = Gtk.Label(label=get_i18n().tr("Set up Mira AI")); t3.add_css_class("h1"); t3.set_xalign(0)
    page3.append(t3)
    ai_entry = Gtk.PasswordEntry()
    ai_entry.set_property("show-peek-icon", True)
    ai_entry.set_property("placeholder-text", "Google Gemini API key (AIza…)")
    ai_entry.set_text(state["ai_key"])
    page3.append(ai_entry)
    ai_note = Gtk.Label(
        label="Get a free key at aistudio.google.com/apikey. "
              "It is stored locally in ~/.config/miraos/ai.json and never leaves your machine except for Google API calls. "
              "You can skip this and add it later from Mira AI."
    )
    ai_note.add_css_class("muted"); ai_note.set_xalign(0); ai_note.set_wrap(True)
    page3.append(ai_note)
    stack.add_named(page3, "ai")

    # ---- Step 4: preferences + finish ------------------------------------ #
    page4 = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
    t4 = Gtk.Label(label=get_i18n().tr("Final touches")); t4.add_css_class("h1"); t4.set_xalign(0)
    page4.append(t4)

    ws_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
    ws_lbl = Gtk.Label(label="Show workspace numbers on the dock")
    ws_lbl.set_hexpand(True); ws_lbl.set_xalign(0)
    ws_sw = Gtk.Switch(); ws_sw.set_active(state["show_workspaces"])
    ws_row.append(ws_lbl); ws_row.append(ws_sw)
    page4.append(ws_row)

    ps_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
    ps_lbl = Gtk.Label(label="Enable screen blank and auto-suspend on idle")
    ps_lbl.set_hexpand(True); ps_lbl.set_xalign(0)
    ps_sw = Gtk.Switch(); ps_sw.set_active(state["power_saving"])
    ps_row.append(ps_lbl); ps_row.append(ps_sw)
    page4.append(ps_row)

    finish_note = Gtk.Label(
        label="You can change everything later in Settings. "
              "Press Finish to enter MiraOS."
    )
    finish_note.add_css_class("muted"); finish_note.set_xalign(0); finish_note.set_wrap(True)
    page4.append(finish_note)
    stack.add_named(page4, "finish")

    steps = ["welcome", "language", "theme", "ai", "finish"]
    index = {"i": 0}

    def render_step() -> None:
        name = steps[index["i"]]
        stack.set_visible_child_name(name)
        back_btn.set_visible(index["i"] > 0)
        next_btn.set_label("Finish" if index["i"] == len(steps) - 1 else "Next")

    def persist() -> None:
        state["language"] = codes[lang_dd.get_selected()]
        state["theme"] = theme_ids[theme_dd.get_selected()]
        state["ai_key"] = ai_entry.get_text().strip()
        state["show_workspaces"] = ws_sw.get_active()
        state["power_saving"] = ps_sw.get_active()

        prefs.update({
            "language": state["language"],
            "theme": state["theme"],
            "show_workspaces": state["show_workspaces"],
            "screen_blank_timeout": 300 if state["power_saving"] else 0,
            "auto_suspend_timeout": 900 if state["power_saving"] else 0,
        })
        _save_json(ZDE_SETTINGS, prefs)
        if state["ai_key"]:
            _save_json(AI_CONFIG, {"api_key": state["ai_key"], "model": "gemini-2.5-flash"})
        MIRA_DIR.mkdir(parents=True, exist_ok=True)
        DONE_MARKER.write_text("2.0\n", "utf-8")

    def on_next(_b) -> None:
        if index["i"] == len(steps) - 1:
            persist()
            win.get_application().quit()
            return
        index["i"] += 1
        render_step()

    def on_back(_b) -> None:
        if index["i"] > 0:
            index["i"] -= 1
            render_step()

    next_btn.connect("clicked", on_next)
    back_btn.connect("clicked", on_back)
    render_step()

"""Mira AI — a lightweight smart assistant for the MiraOS/ZDE interface (Google Gemini 2.5 Flash).

Material 3 design without emojis; every network call runs in a separate thread
(urllib.request) so it never blocks the GTK interface. The key is stored in
~/.config/miraos/ai.json with file permissions 600. When terminal commands are
suggested, a "Run in Terminal" button appears beneath the message.
"""

from __future__ import annotations

import json
import re
import threading
import urllib.error
import urllib.parse
import urllib.request

from gi.repository import GLib, Gtk

from .common import config_dir, run_foot

MODEL = "gemini-2.5-flash"
API_URL = (
    "https://generativelanguage.googleapis.com/v1beta/models/"
    f"{MODEL}:generateContent"
)
CONFIG_PATH = config_dir() / "miraos" / "ai.json"

SYSTEM_PROMPT = (
    "You are Mira AI, the built-in assistant of MiraOS/ZDE, a lightweight "
    "Wayland desktop. Answer concisely and practically. When suggesting a "
    "fix or an install, give concrete Linux terminal commands (dnf, pacman, "
    "systemctl, etc.) inside a fenced code block."
)

_CSS = b"""
.zde-app .mira-head { font-size: 21px; font-weight: 900; color: @text; }
.zde-app .mira-sub { color: @subtext; font-size: 11.5px; }
.zde-app .mira-user {
  background: alpha(@accent, .18); border: 1px solid alpha(@accent, .35);
  border-radius: 18px 18px 4px 18px; padding: 10px 14px; color: @text;
}
.zde-app .mira-ai {
  background: @surface; border: 1px solid @border;
  border-radius: 18px 18px 18px 4px; padding: 10px 14px; color: @text;
}
.zde-app .mira-think { color: @subtext; font-style: italic; }
.zde-app .mira-run {
  background: alpha(@success, .16); color: @success; font-weight: 800;
  border-radius: 999px; padding: 4px 14px; font-size: 11.5px;
}
.zde-app .mira-chip {
  background: alpha(@accent, .14); color: @accent; border-radius: 999px;
  padding: 2px 10px; font-weight: 800; font-size: 10.5px;
}
"""


# --------------------------------------------------------------------------- #
# API key storage
# --------------------------------------------------------------------------- #
def load_api_key() -> str | None:
    try:
        data = json.loads(CONFIG_PATH.read_text("utf-8"))
        key = data.get("api_key")
        return str(key) if key else None
    except (OSError, ValueError):
        return None


def save_api_key(key: str) -> None:
    CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    CONFIG_PATH.write_text(
        json.dumps({"api_key": key, "model": MODEL}, indent=2), "utf-8"
    )
    try:
        CONFIG_PATH.chmod(0o600)
    except OSError:
        pass


def _open_key_dialog(win: Gtk.ApplicationWindow, on_saved) -> None:
    """Modal dialog for entering/updating the Google API key."""
    dlg = Gtk.Window(transient_for=win, modal=True, decorated=False)
    dlg.add_css_class("zde-app")
    dlg.set_default_size(380, -1)
    dlg.set_title("Mira AI — API Key")

    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
    box.set_margin_top(20); box.set_margin_bottom(20)
    box.set_margin_start(20); box.set_margin_end(20)
    dlg.set_child(box)

    t = Gtk.Label(label="Google API Key"); t.add_css_class("h1")
    t.set_xalign(0)
    box.append(t)
    sub = Gtk.Label(label=f"Model: {MODEL} — stored in ~/.config/miraos/ai.json")
    sub.add_css_class("muted"); sub.set_xalign(0); sub.set_wrap(True)
    box.append(sub)

    entry = Gtk.PasswordEntry()
    entry.set_property("show-peek-icon", True)
    entry.set_property("placeholder-text", "AIza…")
    cur = load_api_key()
    if cur:
        entry.set_text(cur)
    box.append(entry)

    btns = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
    btns.set_halign(Gtk.Align.END)
    cancel = Gtk.Button(label="Cancel"); cancel.add_css_class("ghost")
    cancel.connect("clicked", lambda _b: dlg.destroy())
    save = Gtk.Button(label="Save"); save.add_css_class("primary")

    def do_save(_b):
        key = entry.get_text().strip()
        if key:
            save_api_key(key)
            if on_saved is not None:
                on_saved(key)
        dlg.destroy()

    save.connect("clicked", do_save)
    entry.connect("activate", do_save)
    btns.append(cancel); btns.append(save)
    box.append(btns)
    dlg.present()


# --------------------------------------------------------------------------- #
# Extracting commands from the assistant reply
# --------------------------------------------------------------------------- #
_FENCE_RE = re.compile(r"```[a-zA-Z]*\n(.+?)```", re.S)
_CMD_HINT_RE = re.compile(
    r"^(sudo\s+)?(dnf|apt|apt-get|pacman|pamac|yay|zypper|flatpak|snap|"
    r"systemctl|journalctl|mkdir|cp|mv|rm|chmod|chown|chattr|grep|sed|awk|"
    r"tar|zip|unzip|git|pip3?|cargo|make|cmake|nano|vim|less|cat|ls|echo|"
    r"usermod|groupadd|setsebool|firewall-cmd|hostnamectl|timedatectl)\b"
)


def extract_command(text: str) -> str | None:
    """Extract a single terminal command from the assistant reply (fenced block or command line)."""
    m = _FENCE_RE.search(text)
    if m:
        return m.group(1).strip()
    for line in text.splitlines():
        s = line.strip().lstrip("$# ").strip()
        if s and _CMD_HINT_RE.match(s):
            return s
    return None


# --------------------------------------------------------------------------- #
# Chat interface
# --------------------------------------------------------------------------- #
def build_mira_ai(win: Gtk.ApplicationWindow, _app) -> None:
    win.set_default_size(480, 640)

    provider = Gtk.CssProvider()
    provider.load_from_data(_CSS)
    display = win.get_display()
    if display is not None:
        Gtk.StyleContext.add_provider_for_display(
            display, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
        )

    root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
    root.set_margin_top(14); root.set_margin_bottom(14)
    root.set_margin_start(14); root.set_margin_end(14)
    win.set_child(root)

    # ---- Header: title + key status + key button ----
    header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
    titles = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
    titles.set_hexpand(True)
    title = Gtk.Label(label="Mira AI"); title.add_css_class("mira-head")
    title.set_xalign(0)
    sub = Gtk.Label(label="Google Gemini 2.5 Flash"); sub.add_css_class("mira-sub")
    sub.set_xalign(0)
    titles.append(title); titles.append(sub)
    header.append(titles)

    key_chip = Gtk.Label(label="no key"); key_chip.add_css_class("mira-chip")

    key_btn = Gtk.Button(label="API Key"); key_btn.add_css_class("ghost")
    key_btn.connect("clicked", lambda _b: _open_key_dialog(win, _on_key_set))
    header.append(key_chip); header.append(key_btn)
    root.append(header)

    def _on_key_set(_key: str) -> None:
        key_chip.set_label("key set")

    if load_api_key():
        key_chip.set_label("key set")

    # ---- Chat area ----
    scroll = Gtk.ScrolledWindow()
    scroll.set_vexpand(True)
    scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
    chat = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
    chat.set_margin_top(4); chat.set_margin_bottom(4)
    scroll.set_child(chat)
    root.append(scroll)

    def _scroll_end() -> bool:
        adj = scroll.get_vadjustment()
        if adj is not None:
            adj.set_value(adj.get_upper())
        return False  # Run once

    def add_bubble(text: str, who: str) -> Gtk.Frame:
        frame = Gtk.Frame()
        frame.add_css_class("mira-" + who)
        lbl = Gtk.Label(label=text)
        lbl.set_wrap(True); lbl.set_xalign(0); lbl.set_selectable(True)
        lbl.set_margin_top(2); lbl.set_margin_bottom(2)
        frame.set_child(lbl)
        frame.set_halign(Gtk.Align.END if who == "user" else Gtk.Align.START)
        frame.set_size_request(120, -1)
        chat.append(frame)
        GLib.idle_add(_scroll_end)
        return frame

    # ---- Input row ----
    input_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
    entry = Gtk.Entry()
    entry.set_placeholder_text("Ask Mira AI…")
    entry.set_hexpand(True)
    input_row.append(entry)
    send_btn = Gtk.Button(label="Send"); send_btn.add_css_class("primary")
    input_row.append(send_btn)
    root.append(input_row)

    # ---- Conversation with the model ----
    history: list[dict] = []
    state = {"busy": False, "think": None}

    add_bubble(
        "Hello — I am Mira AI, your MiraOS assistant. Ask me about settings, "
        "packages, or fixing problems; I suggest ready-to-run terminal commands.",
        "ai",
    )

    def send(_widget=None) -> None:
        text = entry.get_text().strip()
        if not text or state["busy"]:
            return
        entry.set_text("")
        add_bubble(text, "user")
        history.append({"role": "user", "parts": [{"text": text}]})
        if len(history) > 10:
            del history[:-10]

        key = load_api_key()
        if not key:
            add_bubble(
                "No Google API key yet. Tap 'API Key' — you can get one free "
                "at aistudio.google.com/apikey.",
                "ai",
            )
            return

        state["busy"] = True
        send_btn.set_sensitive(False)
        think = add_bubble("Thinking…", "ai")
        think.get_child().add_css_class("mira-think")  # type: ignore[union-attr]
        state["think"] = think
        payload = {
            "systemInstruction": {"parts": [{"text": SYSTEM_PROMPT}]},
            "contents": history,
            "generationConfig": {"temperature": 0.7},
        }
        threading.Thread(target=_worker, args=(key, payload), daemon=True).start()

    def _worker(key: str, payload: dict) -> None:
        url = API_URL + "?key=" + urllib.parse.quote(key, safe="")
        req = urllib.request.Request(
            url,
            data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=45) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            parts = data["candidates"][0]["content"]["parts"]
            text = "".join(p.get("text", "") for p in parts).strip()
            if not text:
                text = "(empty response)"
        except urllib.error.HTTPError as e:
            try:
                detail = json.loads(e.read().decode("utf-8"))
                msg = detail["error"]["message"]
            except Exception:
                msg = f"HTTP {e.code}"
            text = f"Mira AI error: {msg}"
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            text = f"Mira AI network error: {e}"
        except (KeyError, IndexError, ValueError) as e:
            text = f"Mira AI parse error: {e}"
        GLib.idle_add(_finish, text)

    def _finish(text: str) -> bool:
        think = state.get("think")
        if think is not None:
            try:
                chat.remove(think)
            except Exception:
                pass
        state["think"] = None
        history.append({"role": "model", "parts": [{"text": text}]})
        if len(history) > 20:
            del history[:-20]

        frame = add_bubble(text, "ai")
        cmd = extract_command(text)
        if cmd:
            run_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
            run_row.set_halign(Gtk.Align.START)
            run_btn = Gtk.Button(label="Run in Terminal")
            run_btn.add_css_class("mira-run")
            run_btn.connect("clicked", lambda _b, c=cmd: run_foot(c))
            run_row.append(run_btn)
            chat.append(run_row)
            GLib.idle_add(_scroll_end)

        state["busy"] = False
        send_btn.set_sensitive(True)
        return False

    entry.connect("activate", send)
    send_btn.connect("clicked", send)
    if load_api_key():
        GLib.idle_add(entry.grab_focus)
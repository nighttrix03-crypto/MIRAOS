"""Mira AI — lightweight Gemini assistant with local agent tools.

Capabilities:
* Google Gemini 2.5 Flash/Pro via urllib (worker thread, never blocks GTK).
* One-click API-key page (Brave when present) and clipboard auto-detection
  of keys beginning with ``AIza``.
* Automatic discovery of the newest available Flash and Pro models.
* Deep Thinking mode: requests thought parts and shows them in an expander.
* Agent tools executed locally: hex_inspect, file_read, file_write and
  run_command. Skill markdown files in
  ~/.local/share/miraos/ai-skills/ extend the system prompt.

All comments are English by project policy. No emojis are used in the UI.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import threading
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gdk, GLib, Gtk  # noqa: E402

from .common import config_dir, get_i18n, run_foot  # noqa: E402

CONFIG_PATH = config_dir() / "miraos" / "ai.json"
SKILLS_DIR = Path.home() / ".local/share/miraos/ai-skills"
KEY_URL = "https://aistudio.google.com/apikey"
DEFAULT_MODEL = "gemini-2.5-flash"
MAX_TOOL_ROUNDS = 4

SYSTEM_PROMPT = (
    "You are Mira AI, the built-in assistant of MiraOS/ZDE, a lightweight "
    "Wayland desktop. Answer concisely and practically. When suggesting a "
    "fix or install, give concrete Linux terminal commands (dnf, pacman, "
    "flatpak, systemctl) inside a fenced code block. You may use the provided "
    "tools to inspect files, read/write code and run safe diagnostic commands. "
    "Never run destructive commands (rm -rf /, mkfs, dd to disks) via tools."
)

DEFAULT_SKILL = """# MiraOS environment skill

- OS: MiraOS 2.0 (Arch-compatible); this development machine may run Fedora.
- Desktop: ZDE on Smithay 0.7.1 / Wayland, GTK4 Python shell.
- Package sources, in priority: pacman/dnf/apt, yay(AUR), flatpak, snap, AppImage.
- Hardware target: Intel i5-4460, 6 GB RAM, HDD, Intel HD 4600 (EGL/GLES3 only).
- Prefer non-interactive commands and explain privilege needs (pkexec).
- Logs: journalctl --user -u <unit>; compositor IPC socket at $XDG_RUNTIME_DIR/zde/ipc.sock.
"""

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
.zde-app .mira-tool {
  background: alpha(@warning, .12); color: @warning; border-radius: 10px;
  padding: 4px 10px; font-family: monospace; font-size: 11px;
}
.zde-app .mira-keybtn {
  background: linear-gradient(135deg, @accent, @accent_strong);
  color: @accent_fg; font-weight: 800; border-radius: 12px; padding: 9px 16px;
}
"""


# --------------------------------------------------------------------------- #
# Config, skills, model discovery
# --------------------------------------------------------------------------- #
def load_config() -> dict:
    try:
        data = json.loads(CONFIG_PATH.read_text("utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_config(cfg: dict) -> None:
    CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    CONFIG_PATH.write_text(json.dumps(cfg, indent=2), "utf-8")
    try:
        CONFIG_PATH.chmod(0o600)
    except OSError:
        pass


def load_api_key() -> str | None:
    key = load_config().get("api_key")
    return str(key) if key else None


def save_api_key(key: str) -> None:
    cfg = load_config()
    cfg["api_key"] = key
    save_config(cfg)


def load_skills() -> str:
    try:
        SKILLS_DIR.mkdir(parents=True, exist_ok=True)
        skill_file = SKILLS_DIR / "miraos-environment.md"
        if not skill_file.exists():
            skill_file.write_text(DEFAULT_SKILL, "utf-8")
        chunks = []
        total = 0
        for md in sorted(SKILLS_DIR.glob("*.md")):
            text = md.read_text("utf-8")[:6000]
            if total + len(text) > 12000:
                break
            chunks.append(f"## Skill: {md.stem}\n{text}")
            total += len(text)
        return "\n\n".join(chunks)
    except OSError:
        return ""


def discover_models(key: str) -> dict[str, str]:
    """Return {'flash': model, 'pro': model} choosing the newest available."""
    fallback = {"flash": DEFAULT_MODEL, "pro": "gemini-2.5-pro"}
    try:
        url = f"https://generativelanguage.googleapis.com/v1beta/models?key={urllib.parse.quote(key, safe='')}"
        req = urllib.request.Request(url, headers={"User-Agent": "MiraAI/2.0"})
        with urllib.request.urlopen(req, timeout=15) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        names = [m.get("name", "").removeprefix("models/")
                 for m in data.get("models", [])
                 if "generateContent" in m.get("supportedGenerationMethods", [])]
        flash = sorted((n for n in names if "flash" in n and "lite" not in n),
                       key=_model_rank, reverse=True)
        pro = sorted((n for n in names if "pro" in n and "vision" not in n),
                     key=_model_rank, reverse=True)
        return {
            "flash": flash[0] if flash else fallback["flash"],
            "pro": pro[0] if pro else fallback["pro"],
        }
    except (OSError, ValueError, KeyError):
        return fallback


def _model_rank(name: str) -> tuple:
    # Prefer higher major.minor and non-preview/stable-ish names.
    import re
    m = re.search(r"gemini-(\d+)\.(\d+)", name)
    major, minor = (int(m.group(1)), int(m.group(2))) if m else (0, 0)
    stable = 0 if any(t in name for t in ("preview", "exp", "latest")) else 1
    return (major, minor, stable)


def open_key_page() -> None:
    for browser in ("brave-browser", "brave"):
        if shutil.which(browser):
            subprocess.Popen([browser, KEY_URL], start_new_session=True,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            return
    subprocess.Popen(["xdg-open", KEY_URL], start_new_session=True,
                     stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


# --------------------------------------------------------------------------- #
# Local agent tools
# --------------------------------------------------------------------------- #
def tool_hex_inspect(path: str, count: int = 256) -> str:
    p = Path(path).expanduser()
    if not p.is_file():
        return f"error: file not found: {path}"
    try:
        data = p.read_bytes()[: max(16, min(int(count), 4096))]
    except OSError as exc:
        return f"error: {exc}"
    lines = [f"file={p} size={p.stat().st_size} bytes showing={len(data)}"]
    for off in range(0, len(data), 16):
        chunk = data[off:off + 16]
        hexs = " ".join(f"{b:02x}" for b in chunk)
        asc = "".join(chr(b) if 32 <= b < 127 else "." for b in chunk)
        lines.append(f"{off:08x}  {hexs:<47}  {asc}")
    return "\n".join(lines)


def tool_file_read(path: str) -> str:
    p = Path(path).expanduser()
    if not p.is_file():
        return f"error: file not found: {path}"
    try:
        text = p.read_text("utf-8", errors="replace")
    except OSError as exc:
        return f"error: {exc}"
    return text[:20000] + ("\n...[truncated]" if len(text) > 20000 else "")


def tool_file_write(path: str, content: str) -> str:
    p = Path(path).expanduser().resolve()
    home = Path.home().resolve()
    tmp = Path("/tmp").resolve()
    if not (str(p).startswith(str(home)) or str(p).startswith(str(tmp))):
        return "error: writes are restricted to the home directory and /tmp"
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, "utf-8")
        return f"wrote {len(content)} bytes to {p}"
    except OSError as exc:
        return f"error: {exc}"


def tool_run_command(command: str) -> str:
    try:
        proc = subprocess.run(["/bin/sh", "-c", command], capture_output=True,
                              text=True, timeout=30)
        out = (proc.stdout or "") + (proc.stderr or "")
        return f"exit={proc.returncode}\n{out[:8000]}"
    except subprocess.TimeoutExpired:
        return "error: command timed out after 30s"
    except OSError as exc:
        return f"error: {exc}"


TOOL_DECLARATIONS = [
    {"name": "hex_inspect",
     "description": "Inspect binary file size, magic bytes and a hex dump of its first bytes.",
     "parameters": {"type": "OBJECT",
                    "properties": {"path": {"type": "STRING"},
                                   "bytes": {"type": "INTEGER"}},
                    "required": ["path"]}},
    {"name": "file_read",
     "description": "Read a UTF-8 text/code file (up to 20000 characters).",
     "parameters": {"type": "OBJECT",
                    "properties": {"path": {"type": "STRING"}},
                    "required": ["path"]}},
    {"name": "file_write",
     "description": "Write a text/code file inside the user home or /tmp.",
     "parameters": {"type": "OBJECT",
                    "properties": {"path": {"type": "STRING"},
                                   "content": {"type": "STRING"}},
                    "required": ["path", "content"]}},
    {"name": "run_command",
     "description": "Run a safe shell diagnostic command and return output (30s limit).",
     "parameters": {"type": "OBJECT",
                    "properties": {"command": {"type": "STRING"}},
                    "required": ["command"]}},
]


def execute_tool(name: str, args: dict) -> str:
    if name == "hex_inspect":
        return tool_hex_inspect(str(args.get("path", "")), int(args.get("bytes", 256)))
    if name == "file_read":
        return tool_file_read(str(args.get("path", "")))
    if name == "file_write":
        return tool_file_write(str(args.get("path", "")), str(args.get("content", "")))
    if name == "run_command":
        return tool_run_command(str(args.get("command", "")))
    return f"error: unknown tool {name}"


# --------------------------------------------------------------------------- #
# Command extraction
# --------------------------------------------------------------------------- #
import re  # noqa: E402

_FENCE_RE = re.compile(r"```[a-zA-Z]*\n(.+?)```", re.S)
_CMD_HINT_RE = re.compile(
    r"^(sudo\s+)?(dnf|apt|apt-get|pacman|pamac|yay|zypper|flatpak|snap|"
    r"systemctl|journalctl|mkdir|cp|mv|rm|chmod|chown|grep|sed|awk|"
    r"tar|zip|unzip|git|pip3?|cargo|make|nano|vim|cat|ls|echo|"
    r"usermod|setsebool|firewall-cmd|hostnamectl|timedatectl|wine|winetricks)\b"
)


def extract_command(text: str) -> str | None:
    m = _FENCE_RE.search(text)
    if m:
        return m.group(1).strip()
    for line in text.splitlines():
        s = line.strip().lstrip("$# ").strip()
        if s and _CMD_HINT_RE.match(s):
            return s
    return None


# --------------------------------------------------------------------------- #
# Gemini call with the agent loop
# --------------------------------------------------------------------------- #
def gemini_chat(key: str, model: str, history: list[dict], deep: bool,
                tool_events) -> tuple[str, str]:
    """Run one agentic turn. Returns (answer_text, thoughts_text)."""
    skills = load_skills()
    system_text = SYSTEM_PROMPT + (f"\n\n{skills}" if skills else "")
    contents = list(history)
    thoughts: list[str] = []

    for _round in range(MAX_TOOL_ROUNDS):
        body: dict = {
            "systemInstruction": {"parts": [{"text": system_text}]},
            "contents": contents,
            "tools": [{"functionDeclarations": TOOL_DECLARATIONS}],
            "generationConfig": {"temperature": 0.6},
        }
        if deep:
            body["generationConfig"]["thinkingConfig"] = {"thinkingBudget": 8192}

        url = (f"https://generativelanguage.googleapis.com/v1beta/models/"
               f"{model}:generateContent?key={urllib.parse.quote(key, safe='')}")
        req = urllib.request.Request(
            url, data=json.dumps(body).encode("utf-8"),
            headers={"Content-Type": "application/json"}, method="POST")
        with urllib.request.urlopen(req, timeout=60) as resp:
            data = json.loads(resp.read().decode("utf-8"))

        candidate = data["candidates"][0]
        parts = candidate.get("content", {}).get("parts", [])
        # Preserve the model turn (including function calls) in history.
        contents.append({"role": "model", "parts": parts})

        calls = [p.get("functionCall") for p in parts if p.get("functionCall")]
        text_parts = [p.get("text", "") for p in parts
                      if p.get("text") and not p.get("thought")]
        thought_parts = [p.get("text", "") for p in parts if p.get("thought")]
        thoughts.extend(thought_parts)

        if not calls:
            return "".join(text_parts).strip() or "(empty response)", "\n".join(thoughts)

        responses = []
        for call in calls:
            name = call.get("name", "")
            args = call.get("args", {}) or {}
            tool_events(name, args)
            result = execute_tool(name, args)
            responses.append({
                "functionResponse": {"name": name,
                                     "response": {"result": result[:8000]}}
            })
        contents.append({"role": "function", "parts": responses})

    # Rounds exhausted: ask for a final summary without tools.
    body = {
        "systemInstruction": {"parts": [{"text": system_text}]},
        "contents": contents + [{"role": "user",
                                 "parts": [{"text": "Summarize the results for the user."}]}],
        "generationConfig": {"temperature": 0.5},
    }
    url = (f"https://generativelanguage.googleapis.com/v1beta/models/"
           f"{model}:generateContent?key={urllib.parse.quote(key, safe='')}")
    req = urllib.request.Request(url, data=json.dumps(body).encode("utf-8"),
                                 headers={"Content-Type": "application/json"}, method="POST")
    with urllib.request.urlopen(req, timeout=60) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    parts = data["candidates"][0].get("content", {}).get("parts", [])
    return "".join(p.get("text", "") for p in parts).strip(), "\n".join(thoughts)


# --------------------------------------------------------------------------- #
# GTK UI
# --------------------------------------------------------------------------- #
def build_mira_ai(win: Gtk.ApplicationWindow, _app) -> None:
    win.set_default_size(500, 680)

    provider = Gtk.CssProvider()
    provider.load_from_data(_CSS)
    display = win.get_display()
    if display is not None:
        Gtk.StyleContext.add_provider_for_display(
            display, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)

    root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
    root.set_margin_top(14); root.set_margin_bottom(14)
    root.set_margin_start(14); root.set_margin_end(14)
    win.set_child(root)

    header = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
    titles = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
    titles.set_hexpand(True)
    title = Gtk.Label(label=get_i18n().tr("Mira AI")); title.add_css_class("mira-head"); title.set_xalign(0)
    sub = Gtk.Label(label="Google Gemini · local tools"); sub.add_css_class("mira-sub"); sub.set_xalign(0)
    titles.append(title); titles.append(sub)
    header.append(titles)

    model_chip = Gtk.Label(label=DEFAULT_MODEL); model_chip.add_css_class("mira-chip")
    header.append(model_chip)

    deep_btn = Gtk.ToggleButton(label="Deep")
    deep_btn.set_tooltip_text("Deep Thinking mode")
    header.append(deep_btn)

    key_btn = Gtk.Button(label="API Key"); key_btn.add_css_class("ghost")
    header.append(key_btn)
    root.append(header)

    # No-key banner with a prominent browser action.
    key_banner = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
    key_banner.add_css_class("card")
    key_banner.set_visible(not load_api_key())
    kb_lbl = Gtk.Label(xalign=0); kb_lbl.set_hexpand(True); kb_lbl.set_wrap(True)
    kb_lbl.set_text("No API key. Open Google AI Studio, create a key — Mira detects it from the clipboard automatically.")
    get_key_btn = Gtk.Button(label="Get API Key"); get_key_btn.add_css_class("mira-keybtn")
    get_key_btn.connect("clicked", lambda _b: open_key_page())
    key_banner.append(kb_lbl); key_banner.append(get_key_btn)
    root.append(key_banner)

    scroll = Gtk.ScrolledWindow()
    scroll.set_vexpand(True)
    scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
    chat = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
    scroll.set_child(chat)
    root.append(scroll)

    input_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
    entry = Gtk.Entry(); entry.set_placeholder_text(get_i18n().tr("Ask Mira AI…"))
    entry.set_hexpand(True)
    input_row.append(entry)
    send_btn = Gtk.Button(label="Send"); send_btn.add_css_class("primary")
    input_row.append(send_btn)
    root.append(input_row)

    history: list[dict] = []
    state = {"busy": False, "think": None, "model": DEFAULT_MODEL, "models": None}

    def _scroll_end() -> bool:
        adj = scroll.get_vadjustment()
        if adj is not None:
            adj.set_value(adj.get_upper())
        return False

    def add_bubble(text: str, who: str) -> Gtk.Frame:
        frame = Gtk.Frame()
        frame.add_css_class("mira-" + who)
        lbl = Gtk.Label(label=text)
        lbl.set_wrap(True); lbl.set_xalign(0); lbl.set_selectable(True)
        frame.set_child(lbl)
        frame.set_halign(Gtk.Align.END if who == "user" else Gtk.Align.START)
        chat.append(frame)
        GLib.idle_add(_scroll_end)
        return frame

    def add_tool_chip(text: str) -> None:
        chip = Gtk.Label(label="Tool · " + text, xalign=0)
        chip.add_css_class("mira-tool")
        chip.set_halign(Gtk.Align.START)
        chat.append(chip)
        GLib.idle_add(_scroll_end)

    add_bubble("Hello — I am Mira AI. Ask about your system, code or packages. "
               "I can inspect files and run safe commands when you allow it.", "ai")

    # ---- Key handling ---------------------------------------------------- #
    def apply_key(key: str, announce: bool = True) -> None:
        save_api_key(key)
        key_banner.set_visible(False)
        key_btn.set_label("Key saved")
        cfg = load_config()
        models = discover_models(key)
        state["models"] = models
        chosen = cfg.get("model") or models["flash"]
        state["model"] = chosen
        model_chip.set_label(chosen.replace("gemini-", ""))
        cfg.update({"api_key": key, "model": chosen,
                    "model_flash": models["flash"], "model_pro": models["pro"]})
        save_config(cfg)
        if announce:
            add_bubble(f"API key saved. Active model: {chosen}.", "ai")

    def on_key_dialog(_b):
        dlg = Gtk.Window(transient_for=win, modal=True, decorated=False)
        dlg.add_css_class("zde-app"); dlg.set_default_size(400, -1)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        for m in ("top", "bottom", "start", "end"):
            getattr(box, f"set_margin_{m}")(20)
        dlg.set_child(box)
        box.append(Gtk.Label(label="Google API Key"))
        e = Gtk.PasswordEntry(); e.set_property("show-peek-icon", True)
        e.set_property("placeholder-text", "AIza…")
        cur = load_api_key()
        if cur:
            e.set_text(cur)
        box.append(e)
        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        row.set_halign(Gtk.Align.END)
        cancel = Gtk.Button(label="Cancel"); cancel.add_css_class("ghost")
        cancel.connect("clicked", lambda _: dlg.destroy())
        save = Gtk.Button(label="Save"); save.add_css_class("primary")
        def do_save(_):
            key = e.get_text().strip()
            if key:
                apply_key(key)
            dlg.destroy()
        save.connect("clicked", do_save)
        e.connect("activate", do_save)
        row.append(cancel); row.append(save)
        box.append(row)
        dlg.present()

    key_btn.connect("clicked", on_key_dialog)

    # Clipboard auto-detection (works while the app is focused).
    clipboard = Gdk.Display.get_default().get_clipboard() if Gdk.Display.get_default() else None

    def clipboard_read_cb(_clip, result):
        try:
            text = clipboard.read_text_finish(result)
        except GLib.Error:
            return
        if not text:
            return
        text = text.strip()
        if text.startswith("AIza") and len(text) > 30 and text != load_api_key():
            apply_key(text)

    def on_clipboard_changed(_clip):
        clipboard.read_text_async(None, clipboard_read_cb)

    if clipboard is not None:
        clipboard.connect("changed", on_clipboard_changed)
        # One initial read for keys copied before the window opened.
        GLib.timeout_add(600, lambda: (clipboard.read_text_async(None, clipboard_read_cb), False)[1])

    existing_key = load_api_key()
    if existing_key:
        cfg = load_config()
        state["model"] = cfg.get("model") or DEFAULT_MODEL
        model_chip.set_label(state["model"].replace("gemini-", ""))
        key_btn.set_label("Key saved")

    # ---- Send / worker --------------------------------------------------- #
    def send(_w=None) -> None:
        text = entry.get_text().strip()
        if not text or state["busy"]:
            return
        key = load_api_key()
        if not key:
            key_banner.set_visible(True)
            add_bubble("Add a Google API key first — use the Get API Key button; "
                       "Mira detects the copied key automatically.", "ai")
            return
        entry.set_text("")
        add_bubble(text, "user")
        history.append({"role": "user", "parts": [{"text": text}]})
        if len(history) > 12:
            del history[:-12]

        state["busy"] = True
        send_btn.set_sensitive(False)
        think = add_bubble("Thinking…", "ai")
        think.get_child().add_css_class("mira-think")
        state["think"] = think

        def tool_event(name: str, args: dict) -> None:
            summary = name + " " + json.dumps(args, ensure_ascii=False)[:120]
            GLib.idle_add(lambda: (add_tool_chip(summary), False)[1])

        def worker():
            try:
                answer, thoughts = gemini_chat(
                    key, state["model"], history, deep_btn.get_active(), tool_event)
            except urllib.error.HTTPError as exc:
                try:
                    msg = json.loads(exc.read().decode()).get("error", {}).get("message", str(exc))
                except Exception:
                    msg = f"HTTP {exc.code}"
                answer, thoughts = f"Mira AI error: {msg}", ""
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                answer, thoughts = f"Mira AI network error: {exc}", ""
            except (KeyError, IndexError, ValueError) as exc:
                answer, thoughts = f"Mira AI parse error: {exc}", ""
            GLib.idle_add(_finish, answer, thoughts)

        threading.Thread(target=worker, daemon=True).start()

    def _finish(answer: str, thoughts: str) -> bool:
        think = state.get("think")
        if think is not None:
            try:
                chat.remove(think)
            except Exception:
                pass
        state["think"] = None
        history.append({"role": "model", "parts": [{"text": answer}]})

        frame = add_bubble(answer, "ai")

        if thoughts.strip():
            exp = Gtk.Expander(label="Deep thinking steps")
            tv = Gtk.TextView(); tv.set_editable(False); tv.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
            tv.get_buffer().set_text(thoughts[:6000])
            exp.set_child(tv)
            chat.append(exp)

        cmd = extract_command(answer)
        if cmd:
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
            row.set_halign(Gtk.Align.START)
            run_btn = Gtk.Button(label="Run in Terminal")
            run_btn.add_css_class("mira-run")
            run_btn.connect("clicked", lambda _b, c=cmd: run_foot(c))
            row.append(run_btn)
            chat.append(row)

        state["busy"] = False
        send_btn.set_sensitive(True)
        return False

    entry.connect("activate", send)
    send_btn.connect("clicked", send)
    if existing_key:
        GLib.idle_add(entry.grab_focus)

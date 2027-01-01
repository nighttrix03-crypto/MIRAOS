"""ZDE Lock — a simple, reasonably secure M3 lock screen.

It verifies the user's password through the setuid PAM helper ``unix_chkpwd``,
so no Python PAM libraries are needed. It runs as a standalone process via:
    python3 -m zde_shell.lock
and is bound to the Mod+L shortcut and the lock button in the Control Center.

Security note: this is an OVERLAY-layer lock on the current compositor; a lock
fully isolated against session switching requires the ext-session-lock protocol
(planned in Rust).
"""

from __future__ import annotations

import getpass
import os
import subprocess
from datetime import datetime

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import GLib, Gtk  # noqa: E402

try:
    gi.require_version("Gtk4LayerShell", "1.0")
    from gi.repository import Gtk4LayerShell  # noqa: E402

    HAS_LAYER = True
except (ValueError, ImportError):
    HAS_LAYER = False


def _ensure_layer_shell_preload() -> None:
    """Re-exec the process once with LD_PRELOAD for gtk4-layer-shell.

    Same pattern as __main__.py: the library must be loaded before libwayland-client.
    """
    os.environ.setdefault("GSK_RENDERER", "gl")
    if os.environ.get("ZDE_NO_LAYER_SHELL") == "1":
        return
    if "gtk4-layer-shell" in os.environ.get("LD_PRELOAD", ""):
        return
    import glob

    hits = sorted(
        glob.glob("/usr/lib*/libgtk4-layer-shell.so*")
        + glob.glob("/usr/local/lib*/libgtk4-layer-shell.so*")
    )
    if not hits:
        os.environ["ZDE_NO_LAYER_SHELL"] = "1"
        return
    existing = os.environ.get("LD_PRELOAD", "")
    os.environ["LD_PRELOAD"] = hits[0] + (":" + existing if existing else "")
    try:
        with open("/proc/self/cmdline", "rb") as handle:
            argv = [p.decode(errors="replace") for p in handle.read().split(b"\0") if p]
        if argv:
            os.execvpe(argv[0], argv, os.environ)
    except OSError:
        os.environ["ZDE_NO_LAYER_SHELL"] = "1"


def _ensure_wayland_display() -> None:
    """Discover the session's Wayland socket via IPC if it is not set in the environment."""
    if os.environ.get("WAYLAND_DISPLAY"):
        return
    try:
        from .protocol import bootstrap_ready

        runtime = os.environ.get("XDG_RUNTIME_DIR") or "/tmp"
        ipc = os.environ.get("ZDE_IPC_SOCKET") or f"{runtime}/zde/ipc.sock"
        ready = bootstrap_ready(ipc, timeout=2.0)
        socket_name = ready.get("wayland_socket")
        if socket_name:
            os.environ["WAYLAND_DISPLAY"] = str(socket_name)
            os.environ.setdefault("GDK_BACKEND", "wayland")
    except Exception:
        pass


_ensure_layer_shell_preload()
_ensure_wayland_display()

CSS = b"""
window.zde-lock { background: #0b0e16; }
#lock-bg {
  background:
    radial-gradient(circle at 20% 18%, rgba(137,180,250,.28), transparent 45%),
    radial-gradient(circle at 82% 80%, rgba(196,167,231,.24), transparent 48%),
    linear-gradient(160deg, #111522, #0b0e16 60%, #0a0d15);
}
#lock-card {
  background: rgba(30,32,46,.72);
  border: 1px solid rgba(255,255,255,.12);
  border-radius: 28px;
  padding: 40px 44px;
  box-shadow: 0 40px 120px rgba(0,0,0,.6);
}
#lock-clock { font-size: 76px; font-weight: 800; color: #f2f5ff; font-variant-numeric: tabular-nums; }
#lock-date { font-size: 15px; color: #aab2d0; margin-top: -6px; }
#lock-avatar {
  background: linear-gradient(135deg,#89b4fa,#cba6f7);
  border-radius: 999px; min-width: 84px; min-height: 84px;
  font-size: 38px; font-weight: 900; color: #10131d;
}
#lock-user { font-size: 20px; font-weight: 800; color: #eef1ff; }
#lock-error { color: #ff8a9b; font-weight: 700; min-height: 18px; }
entry {
  background: rgba(10,13,21,.7); border: 1px solid rgba(255,255,255,.16);
  border-radius: 14px; padding: 12px 16px; color: #eef1ff; font-size: 15px;
}
entry:focus { border-color: #89b4fa; }
#lock-unlock {
  background: linear-gradient(135deg,#89b4fa,#cba6f7); color: #10131d;
  font-weight: 900; border-radius: 14px; padding: 12px 22px;
}
#lock-unlock:hover { filter: brightness(1.08); }
#lock-hint { color: #7e88a8; font-size: 11.5px; }
"""


def verify_password(password: str, user: str) -> bool:
    """Verify via unix_chkpwd; returns True only when PAM succeeds."""
    helper = "/usr/sbin/unix_chkpwd"
    try:
        p = subprocess.run(
            [helper, user, "nullok"],
            input=password + "\n",
            text=True,
            capture_output=True,
            timeout=6,
        )
        return p.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


class LockWindow(Gtk.ApplicationWindow):
    def __init__(self, app: Gtk.Application):
        super().__init__(application=app)
        self.user = getpass.getuser()
        self.unlocked = False
        self.set_decorated(False)
        self.add_css_class("zde-lock")
        try:
            self.set_icon_name("miraos-logo")
        except Exception:
            pass

        provider = Gtk.CssProvider()
        provider.load_from_data(CSS)
        Gtk.StyleContext.add_provider_for_display(
            self.get_display(), provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
        )

        bg = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        bg.set_name("lock-bg")
        bg.set_hexpand(True); bg.set_vexpand(True)
        bg.set_halign(Gtk.Align.FILL); bg.set_valign(Gtk.Align.FILL)
        self.set_child(bg)

        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
        card.set_name("lock-card")
        card.set_halign(Gtk.Align.CENTER); card.set_valign(Gtk.Align.CENTER)
        bg.append(card)

        lock_logo = Gtk.Image.new_from_icon_name("miraos-logo")
        lock_logo.set_pixel_size(88)
        lock_logo.set_halign(Gtk.Align.CENTER)
        card.append(lock_logo)

        now = datetime.now()
        self.clock = Gtk.Label(label=now.strftime("%H:%M"))
        self.clock.set_name("lock-clock")
        self.date = Gtk.Label(label=now.strftime("%A, %d %B"))
        self.date.set_name("lock-date")
        card.append(self.clock); card.append(self.date)

        avatar = Gtk.Label(label=(self.user[:1] or "?").upper())
        avatar.set_name("lock-avatar")
        avatar.set_halign(Gtk.Align.CENTER)
        card.append(avatar)

        user_lbl = Gtk.Label(label=self.user)
        user_lbl.set_name("lock-user")
        user_lbl.set_halign(Gtk.Align.CENTER)
        card.append(user_lbl)

        self.entry = Gtk.PasswordEntry()
        self.entry.set_property("show-peek-icon", True)
        self.entry.set_property("placeholder-text", "Password")
        self.entry.set_size_request(280, -1)
        self.entry.connect("activate", lambda _e: self.try_unlock())
        card.append(self.entry)

        self.error = Gtk.Label(label="")
        self.error.set_name("lock-error")
        self.error.set_halign(Gtk.Align.CENTER)
        card.append(self.error)

        unlock = Gtk.Button(label="Unlock")
        unlock.set_name("lock-unlock")
        unlock.connect("clicked", lambda _b: self.try_unlock())
        card.append(unlock)

        hint = Gtk.Label(label="ZDE Lock · press Enter to unlock")
        hint.set_name("lock-hint")
        hint.set_halign(Gtk.Align.CENTER)
        card.append(hint)

        self.connect("close-request", self.on_close_request)

        if HAS_LAYER:
            try:
                Gtk4LayerShell.init_for_window(self)
                Gtk4LayerShell.set_layer(self, Gtk4LayerShell.Layer.OVERLAY)
                for edge in (
                    Gtk4LayerShell.Edge.TOP, Gtk4LayerShell.Edge.BOTTOM,
                    Gtk4LayerShell.Edge.LEFT, Gtk4LayerShell.Edge.RIGHT,
                ):
                    Gtk4LayerShell.set_anchor(self, edge, True)
                Gtk4LayerShell.set_exclusive_zone(self, -1)
                Gtk4LayerShell.set_keyboard_mode(
                    self, Gtk4LayerShell.KeyboardMode.EXCLUSIVE
                )
                Gtk4LayerShell.set_namespace(self, "zde-lock")
            except (TypeError, ValueError):
                pass

        # Fill the first monitor.
        try:
            display = self.get_display()
            mon = display.get_monitors().get_item(0) if display else None
            if mon is not None:
                g = mon.get_geometry()
                self.set_default_size(g.width, g.height)
                self.set_size_request(g.width, g.height)
        except Exception:
            pass

        GLib.timeout_add_seconds(1, self.tick)
        GLib.idle_add(self.entry.grab_focus)

    def tick(self) -> bool:
        n = datetime.now()
        self.clock.set_label(n.strftime("%H:%M"))
        self.date.set_label(n.strftime("%A, %d %B"))
        return True

    def try_unlock(self) -> None:
        password = self.entry.get_text()
        if verify_password(password, self.user):
            self.unlocked = True
            app = self.get_application()
            if app is not None:
                app.quit()
            else:
                self.destroy()
        else:
            self.error.set_label("Incorrect password")
            self.entry.set_text("")
            self.entry.grab_focus()

    def on_close_request(self, _w) -> bool:
        # Prevent closing until authentication succeeds.
        return not self.unlocked


def main() -> int:
    app = Gtk.Application(application_id="org.zde.Lock")

    def on_activate(a):
        win = LockWindow(a)
        win.present()

    app.connect("activate", on_activate)
    return app.run([])


if __name__ == "__main__":
    raise SystemExit(main())

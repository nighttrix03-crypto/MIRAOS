"""MiraOS OTA Updater — cloud updates straight from the GitHub repository.

MiraOS 2.0 ships a lightweight over-the-air updater: it clones (once) the
official MIRAOS repository, checks the `main` branch for new commits, shows
the changelog, and on request applies the update in place:

    git pull --ff-only
      -> smart rebuild: the Rust compositor is recompiled only when files
         under compositor/ changed (install.sh decides via timestamps);
         Python shell, apps, icons and launchers are refreshed immediately
      -> the running shell is restarted smoothly

Usage:
    mira-update            # GTK window when a display is available, else CLI
    mira-update gui        # force the GTK window
    mira-update check      # print status + changelog, change nothing
    mira-update update     # apply the update non-interactively
    mira-update --repo URL # override the repository (advanced)

All comments are English by project policy; user-facing strings are English.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import threading
from pathlib import Path

REPO_URL = "https://github.com/nighttrix03-crypto/MIRAOS.git"
BRANCH = "main"
DATA_DIR = Path.home() / ".local" / "share" / "miraos"
REPO_DIR = DATA_DIR / "updater" / "repo"
VERSION_MARK = DATA_DIR / "installed-version"
ZDE_ROOT = Path(__file__).resolve().parents[2]


# --------------------------------------------------------------------------
# Git helpers (each call is timeout-guarded so the UI never hangs).
# --------------------------------------------------------------------------
def _git(args: list[str], cwd: Path | None = None,
         timeout: float = 120.0) -> tuple[int, str]:
    try:
        p = subprocess.run(["git", *args], cwd=str(cwd) if cwd else None,
                           capture_output=True, text=True, timeout=timeout)
        return p.returncode, (p.stdout + p.stderr).strip()
    except (OSError, subprocess.TimeoutExpired) as exc:
        return 1, str(exc)


def ensure_clone(repo_url: str = REPO_URL) -> tuple[bool, str]:
    """Clone the repository once; return (ok, message)."""
    if (REPO_DIR / ".git").is_dir():
        return True, "repository ready"
    if shutil.which("git") is None:
        return False, "git is not installed"
    REPO_DIR.parent.mkdir(parents=True, exist_ok=True)
    code, out = _git(["clone", "--branch", BRANCH, repo_url, str(REPO_DIR)],
                     timeout=600.0)
    if code != 0:
        return False, out or "clone failed"
    return True, "repository cloned"


def baseline_commit() -> str:
    """The commit recorded at the last install ("" when unknown)."""
    try:
        return VERSION_MARK.read_text("utf-8").strip()[:40]
    except OSError:
        return ""


def write_baseline(commit: str) -> None:
    try:
        VERSION_MARK.parent.mkdir(parents=True, exist_ok=True)
        VERSION_MARK.write_text(commit + "\n", "utf-8")
    except OSError:
        pass


def fetch_remote() -> tuple[bool, str]:
    code, out = _git(["fetch", "origin", BRANCH], cwd=REPO_DIR, timeout=300.0)
    return code == 0, out


def remote_head() -> str:
    code, out = _git(["rev-parse", f"origin/{BRANCH}"], cwd=REPO_DIR)
    return out if code == 0 else ""


def local_head() -> str:
    code, out = _git(["rev-parse", "HEAD"], cwd=REPO_DIR)
    return out if code == 0 else ""


def changelog(base: str, limit: int = 40) -> list[tuple[str, str, str]]:
    """(short_hash, subject, relative_date) for base..origin/main."""
    if not base:
        # Unknown baseline: show the most recent commits instead.
        code, out = _git(["log", f"--max-count={limit}",
                          "--pretty=format:%h%x1f%s%x1f%cr",
                          f"origin/{BRANCH}"], cwd=REPO_DIR)
    else:
        code, out = _git(["log", "--pretty=format:%h%x1f%s%x1f%cr",
                          f"{base}..origin/{BRANCH}"], cwd=REPO_DIR)
    commits = []
    if code == 0:
        for line in out.splitlines():
            parts = line.split("\x1f")
            if len(parts) >= 2:
                commits.append((parts[0], parts[1],
                                parts[2] if len(parts) > 2 else ""))
    return commits


def changed_files(base: str) -> list[str]:
    if not base:
        return []
    code, out = _git(["diff", "--name-only", f"{base}..origin/{BRANCH}"],
                     cwd=REPO_DIR)
    return out.splitlines() if code == 0 else []


def restart_shell() -> str:
    """Restart the running shell smoothly (systemd first, then pkill)."""
    if shutil.which("systemctl"):
        p = subprocess.run(["systemctl", "--user", "restart", "zde-shell.service"],
                           capture_output=True, text=True, timeout=20)
        if p.returncode == 0:
            return "shell restarted via systemd"
    # Fallback: terminate the shell process; the session script or the user
    # relaunches it from the menu.
    subprocess.run(["pkill", "-f", "python3 -m zde_shell"],
                   capture_output=True, timeout=10)
    return ("shell stopped — relaunch ZDE from the menu or run "
            "systemctl --user start zde-shell.service")


def apply_update(progress=lambda msg: None) -> tuple[bool, str]:
    """Pull, smart-rebuild and restart. Returns (ok, message)."""
    ok, msg = ensure_clone()
    if not ok:
        return False, msg
    ok, _ = fetch_remote()
    if not ok:
        return False, "fetch failed (offline?)"
    base = baseline_commit()
    code, out = _git(["pull", "--ff-only", "origin", BRANCH], cwd=REPO_DIR,
                     timeout=600.0)
    if code != 0:
        return False, out or "pull --ff-only failed (local divergence?)"

    changed = changed_files(base) if base else []
    rust_touched = any(f.startswith("compositor/") for f in changed)
    progress("Rust engine: " + ("rebuilding compositor..." if rust_touched
                                else "unchanged — skipped"))

    # install.sh rebuilds the compositor only when its sources are newer
    # than the installed binary, installs shell + binary, then the apps
    # script refreshes Python files, icons and launchers immediately.
    install_sh = REPO_DIR / "scripts" / "install.sh"
    apps_sh = REPO_DIR / "scripts" / "install-core-apps.sh"
    if not install_sh.is_file():
        return False, "staged install scripts are missing from the clone"
    env = dict(os.environ)
    env["CARGO_BUILD_JOBS"] = env.get("CARGO_BUILD_JOBS", "3")
    env["CARGO_INCREMENTAL"] = "0"
    env["CARGO_PROFILE_DEV_DEBUG"] = "0"
    p = subprocess.run(["bash", str(install_sh)], env=env,
                       capture_output=True, text=True, timeout=1800)
    if p.returncode != 0:
        return False, (p.stdout + p.stderr)[-800:] or "install.sh failed"
    progress("Shell + binary installed")
    if apps_sh.is_file():
        subprocess.run(["bash", str(apps_sh)], env=env,
                       capture_output=True, text=True, timeout=600)
    progress("Apps, icons and launchers refreshed")

    head = local_head()
    if head:
        write_baseline(head)
    note = restart_shell()
    progress(note)
    return True, f"updated to {head[:8] or 'latest'} — {note}"


# --------------------------------------------------------------------------
# CLI mode.
# --------------------------------------------------------------------------
def cli_check(repo_url: str) -> int:
    ok, msg = ensure_clone(repo_url)
    if not ok:
        print(f"error: {msg}")
        return 1
    ok, _ = fetch_remote()
    if not ok:
        print("error: fetch failed (offline?)")
        return 1
    base = baseline_commit()
    remote = remote_head()
    commits = changelog(base)
    print(f"repository : {REPO_DIR}")
    print(f"installed  : {base[:8] or 'unknown (no version marker)'}")
    print(f"remote main: {remote[:8] or '?'}")
    if not commits:
        print("status     : up to date")
        return 0
    print(f"status     : {len(commits)} new commit(s) available")
    print("changelog  :")
    for h, subject, when in commits[:20]:
        print(f"  {h}  {subject}  ({when})")
    return 0


def cli_update(repo_url: str) -> int:
    def progress(msg: str) -> None:
        print(f"[mira-update] {msg}", flush=True)
    ok, msg = apply_update(progress)
    print(("ok: " if ok else "error: ") + msg)
    return 0 if ok else 1


# --------------------------------------------------------------------------
# GTK mode.
# --------------------------------------------------------------------------
def gui_main(repo_url: str = REPO_URL) -> int:
    import gi

    gi.require_version("Gtk", "4.0")
    gi.require_version("Gdk", "4.0")
    from gi.repository import GLib, Gdk, Gtk  # noqa: F401

    from .common import activate_icon_theme, build_css, settings

    class UpdaterApp(Gtk.Application):
        def __init__(self):
            super().__init__(application_id="org.miraos.updater")
            self.win: Gtk.ApplicationWindow | None = None

        def do_activate(self):
            if self.win is not None:
                self.win.present()
                return
            # Reuse the shared ZDE theme + icon preferences so the updater
            # looks like the rest of the system.
            try:
                activate_icon_theme()
                prefs = settings()
                provider = Gtk.CssProvider()
                provider.load_from_data(
                    build_css(str(prefs.get("theme", "catppuccin-mocha"))))
                display = Gdk.Display.get_default()
                if display is not None:
                    Gtk.StyleContext.add_provider_for_display(
                        display, provider,
                        Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION)
            except Exception:
                pass
            win = Gtk.ApplicationWindow(application=self)
            win.set_title("MiraOS Updates")
            win.set_default_size(560, 520)
            win.add_css_class("zde-app")
            try:
                win.set_icon_name("miraos-logo")
            except Exception:
                pass
            self.win = win

            root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
            root.set_margin_top(18); root.set_margin_bottom(16)
            root.set_margin_start(20); root.set_margin_end(20)
            win.set_child(root)

            head = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
            logo = Gtk.Image.new_from_icon_name("miraos-logo")
            logo.set_pixel_size(40)
            head.append(logo)
            titles = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
            titles.set_valign(Gtk.Align.CENTER)
            h = Gtk.Label(label="MiraOS 2.0 Updates")
            h.add_css_class("h1"); h.set_xalign(0)
            s = Gtk.Label(label="Cloud updates from the official repository")
            s.add_css_class("muted"); s.set_xalign(0)
            titles.append(h); titles.append(s)
            head.append(titles)
            root.append(head)

            status_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
            status_card.add_css_class("card")
            installed_lbl = Gtk.Label(xalign=0)
            installed_lbl.add_css_class("muted")
            remote_lbl = Gtk.Label(xalign=0)
            remote_lbl.add_css_class("muted")
            status_card.append(installed_lbl)
            status_card.append(remote_lbl)
            root.append(status_card)

            log_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
            log_card.add_css_class("card")
            log_title = Gtk.Label(label="Changelog")
            log_title.set_xalign(0)
            log_card.append(log_title)
            scroll = Gtk.ScrolledWindow()
            scroll.set_vexpand(True)
            scroll.set_min_content_height(180)
            log_list = Gtk.ListBox()
            log_list.add_css_class("zde-app-list")
            scroll.set_child(log_list)
            log_card.append(scroll)
            root.append(log_card)

            progress_lbl = Gtk.Label(xalign=0)
            progress_lbl.add_css_class("muted")
            progress_lbl.set_wrap(True)
            root.append(progress_lbl)

            btn_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
            check_btn = Gtk.Button(label="Check for updates")
            check_btn.add_css_class("ghost")
            install_btn = Gtk.Button(label="Install Update Now")
            install_btn.add_css_class("primary")
            install_btn.set_sensitive(False)
            btn_row.append(check_btn); btn_row.append(install_btn)
            root.append(btn_row)

            state = {"remote": "", "count": 0, "busy": False}

            def set_status(text: str):
                progress_lbl.set_text(text)

            def fill_commits(commits):
                while log_list.get_first_child() is not None:
                    log_list.remove(log_list.get_first_child())
                if not commits:
                    row = Gtk.ListBoxRow()
                    lbl = Gtk.Label(label="No new commits — system is up to date.",
                                    xalign=0)
                    lbl.add_css_class("muted")
                    row.set_child(lbl)
                    log_list.append(row)
                    return
                for h, subject, when in commits:
                    row = Gtk.ListBoxRow()
                    box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
                    box.set_margin_top(6); box.set_margin_bottom(6)
                    hash_lbl = Gtk.Label(label=h)
                    hash_lbl.add_css_class("chip")
                    subj = Gtk.Label(label=subject, xalign=0)
                    subj.set_hexpand(True); subj.set_ellipsize(3)
                    when_lbl = Gtk.Label(label=when)
                    when_lbl.add_css_class("muted")
                    box.append(hash_lbl); box.append(subj); box.append(when_lbl)
                    row.set_child(box)
                    log_list.append(row)

            def do_check():
                if state["busy"]:
                    return
                state["busy"] = True
                check_btn.set_sensitive(False)
                install_btn.set_sensitive(False)
                set_status("Checking the repository...")

                def work():
                    ok, msg = ensure_clone(repo_url)
                    if not ok:
                        GLib.idle_add(fail, msg)
                        return
                    ok, _ = fetch_remote()
                    if not ok:
                        GLib.idle_add(fail, "Fetch failed (offline?)")
                        return
                    base = baseline_commit()
                    remote = remote_head()
                    commits = changelog(base)
                    state["remote"] = remote
                    state["count"] = len(commits)

                    def apply():
                        installed_lbl.set_text(
                            f"Installed: {base[:8] or 'unknown'}")
                        remote_lbl.set_text(
                            f"Remote {BRANCH}: {remote[:8] or '?'}")
                        fill_commits(commits)
                        if commits:
                            set_status(f"{len(commits)} update(s) available.")
                            install_btn.set_sensitive(True)
                        else:
                            set_status("System is up to date.")
                        check_btn.set_sensitive(True)
                        state["busy"] = False
                        return False

                    GLib.idle_add(apply)

                def fail(msg):
                    set_status(msg)
                    check_btn.set_sensitive(True)
                    state["busy"] = False
                    return False

                threading.Thread(target=work, daemon=True).start()

            def do_install(_b):
                if state["busy"] or state["count"] == 0:
                    return
                state["busy"] = True
                install_btn.set_sensitive(False)
                check_btn.set_sensitive(False)
                set_status("Installing update (build + install + restart)...")

                def work():
                    ok, msg = apply_update(
                        lambda m: GLib.idle_add(set_status, m))
                    def done():
                        set_status(("Success: " if ok else "Failed: ") + msg)
                        check_btn.set_sensitive(True)
                        state["busy"] = False
                        state["count"] = 0
                        install_btn.set_sensitive(False)
                        return False
                    GLib.idle_add(done)

                threading.Thread(target=work, daemon=True).start()

            check_btn.connect("clicked", lambda _b: do_check())
            install_btn.connect("clicked", do_install)
            win.connect("close-request", lambda *_a: (self.quit(), False)[1])
            win.present()
            # Kick off the first check automatically.
            GLib.timeout_add(300, lambda: (do_check(), False)[1])

    return UpdaterApp().run([sys.argv[0]])


def main(argv: list[str] | None = None) -> int:
    args = list(argv if argv is not None else sys.argv[1:])
    repo_url = REPO_URL
    if "--repo" in args:
        i = args.index("--repo")
        if i + 1 < len(args):
            repo_url = args[i + 1]
            del args[i:i + 2]
    mode = args[0] if args else ""
    if mode == "check":
        return cli_check(repo_url)
    if mode == "update":
        return cli_update(repo_url)
    if mode == "gui":
        return gui_main(repo_url)
    # Default: GUI when a display exists, CLI check otherwise.
    if os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"):
        return gui_main(repo_url)
    return cli_check(repo_url)


if __name__ == "__main__":
    raise SystemExit(main())
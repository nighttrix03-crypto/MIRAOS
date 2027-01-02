"""Mira Store — unified software center for MiraOS.

The store detects the running distribution and hardware, then installs any
application through the best available source in this order:

    native distro packages (pacman / dnf / apt)
      -> Arch User Repository (yay)
      -> Flatpak (Flathub, user scope)
      -> Snap
      -> AppImage (downloaded into ~/Applications)

It also manages the Windows compatibility layer (Wine / Proton / Lutris)
and the Android layer (Waydroid), and wires AB Download Manager into Brave
through a managed browser policy.

Every long operation runs on a worker thread; UI updates hop back to the
GTK main loop through GLib.idle_add. Comments in this module are English
by project policy; user-facing strings pass through the shared i18n
engine (zde_shell.i18n via apps.zde_apps.common).
"""

from __future__ import annotations

import glob
import gzip
import json
import os
import platform
import re
import shutil
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Gdk", "4.0")
from gi.repository import GLib, Gdk, Gtk  # noqa: E402

from .common import init_i18n, run_foot, settings  # noqa: E402

STATE_DIR = Path.home() / ".config" / "miraos"
STATE_FILE = STATE_DIR / "store-state.json"
APPIMAGE_DIR = Path.home() / "Applications"
FLATHUB_REMOTE = "https://dl.flathub.org/repo/flathub.flatpakrepo"
ABDM_EXTENSION_ID = "bbobopahenonfdgjgaleledndnnfhooj"
ABDM_POLICY_PATH = "/etc/brave/policies/managed/miraos-abdm.json"


# --------------------------------------------------------------------------- #
# System detection
# --------------------------------------------------------------------------- #
def detect_system() -> dict:
    """Return distribution family, hardware summary and virtualization."""
    info: dict = {
        "distro": "unknown",
        "family": "unknown",
        "pretty": platform.platform(),
        "ram_gb": 0.0,
        "cpu": platform.processor() or "x86_64",
        "gpu": "",
        "is_vm": False,
        "virt": "none",
        "backends": [],
    }

    os_release: dict[str, str] = {}
    try:
        for line in Path("/etc/os-release").read_text().splitlines():
            if "=" in line:
                k, v = line.split("=", 1)
                os_release[k] = v.strip().strip('"')
    except OSError:
        pass
    info["distro"] = os_release.get("ID", "unknown")
    info["pretty"] = os_release.get("PRETTY_NAME", info["pretty"])
    id_like = os_release.get("ID_LIKE", "")
    ids = {info["distro"], *id_like.split()}
    if {"arch", "manjaro", "endeavouros", "cachyos"} & ids:
        info["family"] = "arch"
    elif {"fedora", "rhel", "centos", "nobara", "almalinux"} & ids:
        info["family"] = "fedora"
    elif {"debian", "ubuntu", "linuxmint", "pop", "zorin"} & ids:
        info["family"] = "debian"

    try:
        for line in Path("/proc/meminfo").read_text().splitlines():
            if line.startswith("MemTotal:"):
                kb = int(line.split()[1])
                info["ram_gb"] = round(kb / 1024 / 1024, 1)
                break
    except (OSError, ValueError, IndexError):
        pass

    try:
        lspci = subprocess.run(["lspci"], capture_output=True, text=True, timeout=4)
        for line in lspci.stdout.splitlines():
            if "VGA" in line or "3D controller" in line:
                info["gpu"] = line.split(":", 2)[-1].strip()
                break
    except (OSError, subprocess.SubprocessError):
        pass

    try:
        virt = subprocess.run(
            ["systemd-detect-virt"], capture_output=True, text=True, timeout=4
        )
        name = virt.stdout.strip()
        if name and name != "none":
            info["is_vm"] = True
            info["virt"] = name
    except (OSError, subprocess.SubprocessError):
        if Path("/proc/cpuinfo").exists():
            try:
                cpuinfo = Path("/proc/cpuinfo").read_text()
                if "hypervisor" in cpuinfo:
                    info["is_vm"] = True
                    info["virt"] = "virtual-machine"
            except OSError:
                pass

    for backend, binary in (
        ("pacman", "pacman"),
        ("yay", "yay"),
        ("dnf", "dnf"),
        ("apt", "apt-get"),
        ("flatpak", "flatpak"),
        ("snap", "snap"),
    ):
        if shutil.which(binary):
            info["backends"].append(backend)
    return info


# --------------------------------------------------------------------------- #
# Catalog
# --------------------------------------------------------------------------- #
# Each entry maps a stable app id to package names per backend. A backend
# value of None means "not packaged this way"; the planner skips it.
CATALOG: list[dict] = [
    {
        "id": "brave",
        "external_repo": True, "name": "Brave Browser", "icon": "brave-browser",
        "desc": "Privacy-first Chromium browser with built-in ad blocking.",
        "cat": "Internet",
        "pkgs": {"aur": "brave-bin", "dnf": "brave-browser", "apt": "brave-browser",
                 "flatpak": "com.brave.Browser", "snap": "brave"},
    },
    {
        "id": "abdm", "name": "AB Download Manager", "icon": "ab-download-manager",
        "desc": "Fast open-source download manager with browser integration.",
        "cat": "Internet", "special": "abdm",
        "pkgs": {"aur": "ab-download-manager-bin", "flatpak": None},
    },
    {
        "id": "firefox", "name": "Firefox", "icon": "firefox",
        "desc": "The independent, open-source web browser.",
        "cat": "Internet",
        "pkgs": {"pacman": "firefox", "dnf": "firefox", "apt": "firefox-esr",
                 "flatpak": "org.mozilla.firefox", "snap": "firefox"},
    },
    {
        "id": "vscode",
        "external_repo": True, "name": "Visual Studio Code", "icon": "com.visualstudio.code",
        "desc": "Code editor with extensions, debugging and Git.",
        "cat": "Development",
        "pkgs": {"aur": "visual-studio-code-bin", "dnf": "code",
                 "flatpak": "com.visualstudio.code", "snap": "code --classic"},
    },
    {
        "id": "git", "name": "Git", "icon": "git",
        "desc": "Distributed version control system.",
        "cat": "Development",
        "pkgs": {"pacman": "git", "dnf": "git", "apt": "git", "flatpak": None},
    },
    {
        "id": "vlc", "name": "VLC Media Player", "icon": "vlc",
        "desc": "Plays every audio and video format without extra codecs.",
        "cat": "Media",
        "pkgs": {"pacman": "vlc", "dnf": "vlc", "apt": "vlc",
                 "flatpak": "org.videolan.VLC", "snap": "vlc"},
    },
    {
        "id": "obs", "name": "OBS Studio", "icon": "com.obsproject.Studio",
        "desc": "Live streaming and screen recording studio.",
        "cat": "Media",
        "pkgs": {"pacman": "obs-studio", "dnf": "obs-studio", "apt": "obs-studio",
                 "flatpak": "com.obsproject.Studio", "snap": "obs-studio"},
    },
    {
        "id": "gimp", "name": "GIMP", "icon": "gimp",
        "desc": "Professional image editing and digital painting.",
        "cat": "Graphics",
        "pkgs": {"pacman": "gimp", "dnf": "gimp", "apt": "gimp",
                 "flatpak": "org.gimp.GIMP", "snap": "gimp"},
    },
    {
        "id": "inkscape", "name": "Inkscape", "icon": "org.inkscape.Inkscape",
        "desc": "Vector graphics editor (SVG-first).",
        "cat": "Graphics",
        "pkgs": {"pacman": "inkscape", "dnf": "inkscape", "apt": "inkscape",
                 "flatpak": "org.inkscape.Inkscape"},
    },
    {
        "id": "libreoffice", "name": "LibreOffice", "icon": "libreoffice-writer",
        "desc": "Full office suite: Writer, Calc, Impress and more.",
        "cat": "Office",
        "pkgs": {"pacman": "libreoffice-fresh", "dnf": "libreoffice",
                 "apt": "libreoffice", "flatpak": "org.libreoffice.LibreOffice",
                 "snap": "libreoffice"},
    },
    {
        "id": "telegram", "name": "Telegram Desktop", "icon": "org.telegram.desktop",
        "desc": "Fast, secure messaging with cloud sync.",
        "cat": "Internet",
        "pkgs": {"pacman": "telegram-desktop", "dnf": "telegram-desktop",
                 "flatpak": "org.telegram.desktop", "snap": "telegram-desktop"},
    },
    {
        "id": "discord",
        "external_repo": True, "name": "Discord", "icon": "com.discordapp.Discord",
        "desc": "Voice, video and text for communities and gaming.",
        "cat": "Internet",
        "pkgs": {"aur": "discord", "flatpak": "com.discordapp.Discord",
                 "snap": "discord"},
    },
    {
        "id": "spotify",
        "external_repo": True, "name": "Spotify", "icon": "com.spotify.Client",
        "desc": "Music and podcasts streaming client.",
        "cat": "Media",
        "pkgs": {"aur": "spotify", "flatpak": "com.spotify.Client",
                 "snap": "spotify"},
    },
    {
        "id": "steam", "name": "Steam", "icon": "steam",
        "desc": "Gaming platform and Proton compatibility.",
        "cat": "Gaming",
        "pkgs": {"pacman": "steam", "dnf": "steam", "apt": "steam-installer",
                 "flatpak": "com.valvesoftware.Steam"},
    },
    {
        "id": "lutris", "name": "Lutris", "icon": "net.lutris.Lutris",
        "desc": "Unified launcher for Windows and retro games.",
        "cat": "Windows",
        "pkgs": {"pacman": "lutris", "dnf": "lutris", "apt": "lutris",
                 "flatpak": "net.lutris.Lutris"},
    },
    {
        "id": "wine", "name": "Wine", "icon": "wine",
        "desc": "Run Windows applications and games on Linux.",
        "cat": "Windows",
        "pkgs": {"pacman": "wine wine-mono wine-gecko winetricks",
                 "dnf": "wine wine-mono", "apt": "wine64 winetricks",
                 "flatpak": None},
    },
    {
        "id": "waydroid", "name": "Waydroid", "icon": "waydroid",
        "desc": "Run Android apps in native containers on Wayland.",
        "cat": "Android",
        "pkgs": {"aur": "waydroid", "pacman": "waydroid",
                 "dnf": "waydroid", "apt": "waydroid"},
    },
    {
        "id": "vlc-codecs", "name": "Media Codecs (full)", "icon": "multimedia-codec",
        "desc": "H.264/H.265 and proprietary media codecs.",
        "cat": "Media",
        "pkgs": {"pacman": "gst-plugins-bad gst-plugins-ugly ffmpeg",
                 "dnf": "gstreamer1-plugins-bad-free gstreamer1-plugins-ugly-free ffmpeg",
                 "apt": "ubuntu-restricted-extras"},
    },
    {
        "id": "vm-guest", "name": "Virtual Machine Guest Tools", "icon": "spice-vdagent",
        "desc": "Clipboard, resize and shared folders for QEMU/VirtualBox/VMware.",
        "cat": "System", "only_vm": True,
        "pkgs": {"pacman": "qemu-guest-agent spice-vdagent virtualbox-guest-utils",
                 "dnf": "qemu-guest-agent spice-vdagent",
                 "apt": "qemu-guest-agent spice-vdagent virtualbox-guest-utils"},
    },
    {
        "id": "flatpak", "name": "Flatpak + Flathub", "icon": "flatpak",
        "desc": "Universal apps and the Flathub repository.",
        "cat": "System",
        "pkgs": {"pacman": "flatpak", "dnf": "flatpak", "apt": "flatpak"},
    },
]

CATEGORIES = ["Discover", "Internet", "Development", "Media", "Graphics",
              "Office", "Gaming", "Windows", "Android", "System"]

# ---------------------------------------------------------------------------
# Remote discovery: local AppStream metadata + Flathub search API.
#
# Any application name typed in the search bar is resolved against:
#   1. local AppStream databases (distro + flatpak) and the installed icon
#      themes (Papirus-Dark first) for the real, high-resolution icon;
#   2. the Flathub search API (async urllib) for everything else, with the
#      real app icon downloaded into a local cache.
# Everything runs on worker threads; the UI is never blocked.
# ---------------------------------------------------------------------------

APPSTREAM_GLOBS = (
    "/usr/share/app-info/**/*.xml.gz",
    "/usr/share/app-info/**/*.xml",
    "/var/lib/flatpak/appstream/*/x86_64/appstream.xml.gz",
    "/var/lib/flatpak/appstream/*/x86_64/appstream.xml",
    "/var/lib/flatpak/appstream/*/x86_64/active/*.xml.gz",
)
INDEX_CACHE = Path.home() / ".cache" / "miraos" / "appstream-index.json"
ICON_CACHE_DIR = Path.home() / ".cache" / "miraos" / "store-icons"
FLATHUB_SEARCH_URL = "https://flathub.org/api/v2/search"
INDEX_MAX_AGE_DAYS = 7
INDEX_MAX_COMPONENTS = 40000


def _parse_appstream_file(path: Path, out: list) -> None:
    """Stream one AppStream XML (gzip optional) into compact dicts."""
    opener = gzip.open if path.name.endswith(".gz") else open
    try:
        with opener(path, "rb") as fh:  # noqa: SIM115
            for _event, elem in ET.iterparse(fh, events=("end",)):
                if not elem.tag.endswith("component"):
                    continue
                comp: dict = {}
                for child in elem:
                    tag = child.tag.split("}")[-1]
                    if tag in ("id", "name", "summary", "pkgname"):
                        text = (child.text or "").strip()
                        if text and tag not in comp:
                            comp[tag] = text[:140]
                    elif (tag == "icon" and child.get("name")
                          and "icon_name" not in comp):
                        comp["icon_name"] = child.get("name", "")[:100]
                if comp.get("name") and comp.get("id"):
                    out.append(comp)
                elem.clear()
    except (OSError, ET.ParseError, ValueError):
        pass


def build_appstream_index(force: bool = False) -> list:
    """Compact index of every AppStream component, cached on disk for 7 days."""
    if INDEX_CACHE.is_file() and not force:
        try:
            cached = json.loads(INDEX_CACHE.read_text("utf-8"))
            age_days = (time.time() - float(cached.get("built", 0))) / 86400.0
            if age_days < INDEX_MAX_AGE_DAYS and isinstance(cached.get("apps"), list):
                return cached["apps"]
        except (OSError, ValueError, TypeError):
            pass
    index: list = []
    seen_paths: set = set()
    for pattern in APPSTREAM_GLOBS:
        for f in glob.glob(pattern, recursive=True):
            rp = os.path.realpath(f)
            if rp in seen_paths:
                continue
            seen_paths.add(rp)
            _parse_appstream_file(Path(f), index)
            if len(index) >= INDEX_MAX_COMPONENTS:
                break
        if len(index) >= INDEX_MAX_COMPONENTS:
            break
    uniq: list = []
    seen_ids: set = set()
    for comp in index:
        if comp["id"] not in seen_ids:
            seen_ids.add(comp["id"])
            uniq.append(comp)
    try:
        INDEX_CACHE.parent.mkdir(parents=True, exist_ok=True)
        INDEX_CACHE.write_text(
            json.dumps({"built": time.time(), "apps": uniq}), "utf-8")
    except OSError:
        pass
    return uniq


def _theme():
    try:
        display = Gdk.Display.get_default()
        if display is None:
            return None
        return Gtk.IconTheme.get_for_display(display)
    except Exception:
        return None


def resolve_app_icon(names) -> str:
    """First theme-resolvable icon among candidate names (Papirus first)."""
    theme = _theme()
    papirus = Path.home() / ".local/share/icons/Papirus-Dark"
    for raw in names:
        for name in {str(raw).strip(), str(raw).strip().lower()}:
            if not name:
                continue
            if theme is not None:
                try:
                    if theme.has_icon(name):
                        return name
                except Exception:
                    pass
            for root in (papirus, Path("/usr/share/pixmaps")):
                if root.is_dir():
                    hits = list(root.glob(f"*/apps/{name}.*")) or \
                        list(root.glob(f"{name}.*"))
                    if hits:
                        return name
    return ""


def flathub_search(query: str, timeout: float = 6.0) -> list:
    """Query the Flathub search API; tolerant of response shapes."""
    url = FLATHUB_SEARCH_URL + "?" + urllib.parse.urlencode({"q": query})
    req = urllib.request.Request(url, headers={"User-Agent": "MiraOS-Store/2.0"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read().decode("utf-8", "replace"))
    except (OSError, ValueError, urllib.error.URLError):
        return []
    results = data
    if isinstance(data, dict):
        results = (data.get("results") or data.get("apps")
                   or data.get("hits") or [])
    out: list = []
    if isinstance(results, list):
        for item in results[:12]:
            if not isinstance(item, dict):
                continue
            app_id = str(item.get("app_id") or item.get("id")
                         or item.get("bundle") or "")
            name = str(item.get("name") or item.get("title") or app_id)
            if not app_id and not name:
                continue
            out.append({
                "id": app_id or name,
                "app_id": app_id,
                "name": name[:80],
                "desc": str(item.get("summary") or item.get("description")
                            or "")[:160],
                "icon_url": str(item.get("icon") or item.get("icon_url")
                                or item.get("logo") or ""),
                "source": "Flathub",
            })
    return out


def download_icon(url: str, key: str) -> str:
    """Cache a remote icon on disk; return the local path or ''."""
    if not url.startswith(("http://", "https://")):
        return ""
    try:
        low = url.lower()
        ext = ".png"
        if ".svg" in low:
            ext = ".svg"
        elif ".jpg" in low or ".jpeg" in low:
            ext = ".jpg"
        stem = re.sub(r"[^A-Za-z0-9]+", "-", key).strip("-")[:60] or "icon"
        path = ICON_CACHE_DIR / f"{stem}{ext}"
        if path.is_file() and path.stat().st_size > 0:
            return str(path)
        req = urllib.request.Request(url,
                                     headers={"User-Agent": "MiraOS-Store/2.0"})
        with urllib.request.urlopen(req, timeout=8) as resp:
            data = resp.read()
        if data:
            ICON_CACHE_DIR.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
            return str(path)
    except (OSError, ValueError, urllib.error.URLError):
        pass
    return ""


# --------------------------------------------------------------------------- #
# Persistent state (AppImage installs and user choices)
# --------------------------------------------------------------------------- #
def load_state() -> dict:
    try:
        return json.loads(STATE_FILE.read_text("utf-8"))
    except (OSError, ValueError):
        return {"appimages": {}}


def save_state(state: dict) -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    STATE_FILE.write_text(json.dumps(state, indent=2), "utf-8")


# --------------------------------------------------------------------------- #
# Install planning and command building
# --------------------------------------------------------------------------- #
def plan_install(app: dict, system: dict) -> tuple[str, str] | None:
    """Return (backend, package-spec) for the best available source."""
    pkgs = app.get("pkgs", {})
    family = system["family"]
    # Apps whose native package lives in a third-party repository are more
    # reliable from Flathub on non-Arch systems (no extra repo setup needed).
    if (
        family != "arch"
        and app.get("external_repo")
        and "flatpak" in system["backends"]
        and pkgs.get("flatpak")
    ):
        return "flatpak", pkgs["flatpak"]
    order: list[str] = []
    if family == "arch":
        order = ["pacman", "aur", "flatpak", "snap"]
    elif family == "fedora":
        order = ["dnf", "flatpak", "snap"]
    elif family == "debian":
        order = ["apt", "flatpak", "snap"]
    else:
        order = ["flatpak", "snap"]
    for backend in order:
        spec = pkgs.get(backend)
        if spec and (backend in system["backends"] or backend in ("aur",)):
            if backend == "aur" and "yay" not in system["backends"]:
                continue
            return backend, spec
    # AppImage fallback for apps that publish one.
    if app.get("special") == "abdm":
        return "appimage", "ab-download-manager"
    return None


def build_command(backend: str, spec: str) -> list[str]:
    """Build the argv executed through a shell (pkexec handles auth)."""
    if backend == "pacman":
        return ["pkexec", "pacman", "-S", "--needed", "--noconfirm", *spec.split()]
    if backend == "aur":
        # AUR builds must run as the normal user; foot shows build output.
        inner = f"yay -S --needed --noconfirm {spec}"
        return ["foot", "-e", "bash", "-lc", inner]
    if backend == "dnf":
        return ["pkexec", "dnf", "install", "-y", *spec.split()]
    if backend == "apt":
        return ["pkexec", "apt-get", "install", "-y", *spec.split()]
    if backend == "flatpak":
        return ["flatpak", "install", "-y", "--user", "flathub", spec]
    if backend == "snap":
        return ["pkexec", "snap", "install", *spec.split()]
    return ["true"]


def is_installed(app: dict, system: dict, state: dict) -> bool:
    if app["id"] in state.get("appimages", {}):
        return True
    for cmd in (app.get("pkgs", {}).get("pacman") or "").split():
        if shutil.which(cmd):
            return True
    for cmd in (app.get("pkgs", {}).get("dnf") or "").split():
        if shutil.which(cmd):
            return True
    flatpak_id = app.get("pkgs", {}).get("flatpak")
    if flatpak_id and shutil.which("flatpak"):
        try:
            out = subprocess.run(
                ["flatpak", "list", "--user", "--app", "--columns=application"],
                capture_output=True, text=True, timeout=6,
            )
            if flatpak_id in out.stdout:
                return True
        except (OSError, subprocess.SubprocessError):
            pass
    return False


# --------------------------------------------------------------------------- #
# AppImage handling (AB Download Manager and generic GitHub projects)
# --------------------------------------------------------------------------- #
def install_abdm_appimage(report) -> tuple[bool, str]:
    """Download the latest AB Download Manager AppImage from GitHub."""
    try:
        req = urllib.request.Request(
            "https://api.github.com/repos/amir1376/ab-download-manager/releases/latest",
            headers={"Accept": "application/vnd.github+json", "User-Agent": "MiraStore/2.0"},
        )
        with urllib.request.urlopen(req, timeout=20) as resp:
            release = json.loads(resp.read().decode("utf-8"))
        asset_url = None
        asset_name = "ABDownloadManager.AppImage"
        for asset in release.get("assets", []):
            name = asset.get("name", "")
            if name.lower().endswith(".appimage") and (
                "x86_64" in name or "amd64" in name or "x64" in name
            ):
                asset_url = asset["browser_download_url"]
                asset_name = name
                break
        if asset_url is None:
            for asset in release.get("assets", []):
                if asset.get("name", "").lower().endswith(".appimage"):
                    asset_url = asset["browser_download_url"]
                    asset_name = asset["name"]
                    break
        if asset_url is None:
            return False, "No AppImage asset found in the latest release."

        APPIMAGE_DIR.mkdir(parents=True, exist_ok=True)
        target = APPIMAGE_DIR / asset_name
        report(f"Downloading {asset_name}…")
        with urllib.request.urlopen(asset_url, timeout=120) as src, open(target, "wb") as dst:
            total = int(src.headers.get("Content-Length", 0))
            done = 0
            while True:
                chunk = src.read(1 << 16)
                if not chunk:
                    break
                dst.write(chunk)
                done += len(chunk)
                if total:
                    report(f"Downloading… {done * 100 // total}%")
        target.chmod(0o755)

        desktop = Path.home() / ".local/share/applications/ab-download-manager.desktop"
        desktop.parent.mkdir(parents=True, exist_ok=True)
        desktop.write_text(
            "[Desktop Entry]\nType=Application\nName=AB Download Manager\n"
            "Comment=Download manager (Mira Store AppImage)\n"
            f"Exec={target}\nIcon=ab-download-manager\nTerminal=false\n"
            "Categories=Network;FileTransfer;\n",
            "utf-8",
        )
        state = load_state()
        state.setdefault("appimages", {})["abdm"] = str(target)
        save_state(state)
        return True, f"Installed to {target}"
    except (OSError, ValueError, KeyError) as exc:
        return False, f"AppImage install failed: {exc}"


def configure_brave_abdm_policy() -> tuple[bool, str]:
    """Write the managed Brave policy that force-installs the ABDM extension."""
    policy = {
        "ExtensionInstallForcelist": [
            f"{ABDM_EXTENSION_ID};https://clients2.google.com/service/update2/crx"
        ],
        "ExtensionInstallSources": [
            "https://abdownloadmanager.com/*",
            "https://chromewebstore.google.com/*",
        ],
        "DownloadRestrictions": 0,
    }
    payload = json.dumps(policy, indent=2)
    # pkexec writes the root-owned policy path through tee.
    cmd = (
        "mkdir -p /etc/brave/policies/managed && "
        f"cat > {ABDM_POLICY_PATH} <<'JSON'\n{payload}\nJSON\n"
        "chmod 644 " + ABDM_POLICY_PATH
    )
    try:
        p = subprocess.run(["pkexec", "bash", "-c", cmd], timeout=120)
        if p.returncode == 0:
            return True, "Brave policy installed. Restart Brave; the AB DM extension appears automatically."
        return False, "Policy installation cancelled or failed (authentication required)."
    except (OSError, subprocess.SubprocessError) as exc:
        return False, f"Policy error: {exc}"


# --------------------------------------------------------------------------- #
# GTK UI
# --------------------------------------------------------------------------- #
def build_store(win: Gtk.ApplicationWindow, _app) -> None:
    system = detect_system()
    state = load_state()
    i18n = init_i18n(settings())

    def tr(key: str) -> str:
        return i18n.tr(key)

    # Optional metadata merged into catalog entries (version + approximate
    # package size in MB) so cards and the details pane stay informative.
    ENRICH: dict[str, tuple[str, int]] = {
        "brave": ("1.74.x", 95), "abdm": ("1.8.x", 40), "firefox": ("133.x", 75),
        "vscode": ("1.96.x", 110), "vlc": ("3.0.x", 60), "gimp": ("3.0.x", 130),
        "inkscape": ("1.4.x", 90), "libreoffice": ("24.8.x", 320),
        "steam": ("latest", 45), "lutris": ("0.5.x", 25), "obs": ("30.x", 55),
        "discord": ("stable", 120), "spotify": ("latest", 85), "telegram": ("5.x", 30),
        "files": ("latest", 15), "mpv": ("0.38", 20), "kdenlive": ("24.x", 150),
        "blender": ("4.3.x", 280), "gparted": ("1.6", 12), "synaptic": ("0.97", 8),
        "whatsapp": ("2.2487", 65),
    }
    for app in CATALOG:
        extra = ENRICH.get(app["id"])
        if extra:
            app.setdefault("version", extra[0])
            app.setdefault("size_mb", extra[1])

    root = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
    root.set_margin_top(14); root.set_margin_bottom(14)
    root.set_margin_start(16); root.set_margin_end(16)
    win.set_child(root)

    # Header: title + detected system profile.
    head = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
    title = Gtk.Label(label="Mira Store")
    title.add_css_class("h1"); title.set_xalign(0)
    head.append(title)
    head.set_hexpand(True)
    profile = Gtk.Label(xalign=1)
    vm = " · VM" if system["is_vm"] else ""
    profile.set_markup(
        f"<span size='small' alpha='70%'>{GLib.markup_escape_text(system['pretty'])}"
        f" · {system['ram_gb']} GB RAM{vm}</span>"
    )
    head.append(profile)
    root.append(head)

    # Search + category bar.
    search = Gtk.SearchEntry()
    search.set_placeholder_text(tr("Search for an app or setting…  (e.g. firefox, vlc)"))
    root.append(search)

    # Source filter chips: Auto Best or one specific package source.
    SOURCES = [("auto", "Auto Best"), ("native", "Native Repo"),
               ("aur", "AUR/Copr"), ("flatpak", "Flatpak"),
               ("snap", "Snap"), ("appimage", "AppImage")]
    src_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
    src_bar.add_css_class("zde-cats")
    src_bar.set_hexpand(True)
    src_buttons: dict[str, Gtk.Button] = {}
    current_source = {"name": "auto"}

    def set_source(name: str) -> None:
        current_source["name"] = name
        for sid, b in src_buttons.items():
            b.remove_css_class("zde-cat-active")
            if sid == name:
                b.add_css_class("zde-cat-active")
        refresh()

    for sid, label in SOURCES:
        b = Gtk.Button(label=tr(label))
        b.add_css_class("zde-cat")
        b.connect("clicked", lambda _b, s=sid: set_source(s))
        src_buttons[sid] = b
        src_bar.append(b)
    src_buttons["auto"].add_css_class("zde-cat-active")
    root.append(src_bar)

    cat_bar = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
    cat_bar.set_hexpand(True)
    root.append(cat_bar)

    # Progress + status + output.
    progress = Gtk.ProgressBar()
    progress.set_visible(False)
    progress.set_show_text(True)
    root.append(progress)
    status = Gtk.Label(xalign=0)
    status.add_css_class("muted")
    status.set_text(
        "Sources: " + (", ".join(system["backends"]) or "none detected")
        + (" · virtual machine optimizations available" if system["is_vm"] else "")
    )
    root.append(status)

    output_view = Gtk.TextView()
    output_view.set_editable(False)
    output_view.set_wrap_mode(Gtk.WrapMode.WORD_CHAR)
    output_view.set_monospace(True)
    output_view.set_top_margin(6); output_view.set_bottom_margin(6)
    out_scroll = Gtk.ScrolledWindow()
    out_scroll.set_min_content_height(110)
    out_scroll.set_max_content_height(160)
    out_scroll.set_child(output_view)
    # Collapsible live progress log (Expander replaces a plain revealer).
    out_revealer = Gtk.Expander(label="Install log")
    out_revealer.set_expanded(False)
    out_revealer.set_child(out_scroll)
    root.append(out_revealer)
    out_buffer = output_view.get_buffer()

    def append_output(text: str) -> None:
        out_buffer.insert(out_buffer.get_end_iter(), text + "\n")

    pulse_id = {"id": 0}

    def set_busy(busy: bool, text: str = "") -> None:
        progress.set_visible(busy)
        if busy:
            progress.set_fraction(0.08)
            progress.set_text(text or "Working…")
            if not pulse_id["id"]:
                pulse_id["id"] = GLib.timeout_add(120, _pulse)
        else:
            if pulse_id["id"]:
                GLib.source_remove(pulse_id["id"]); pulse_id["id"] = 0
            progress.set_fraction(1.0)
            progress.set_text(text)

    def _pulse() -> bool:
        progress.pulse()
        return True

    # Main split: category rail + card list.
    body = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
    body.set_vexpand(True)
    root.append(body)

    rail = Gtk.ListBox()
    rail.add_css_class("zde-app-list")
    rail.set_size_request(150, -1)
    rail_rows: dict[str, Gtk.ListBoxRow] = {}
    for cat in CATEGORIES:
        row = Gtk.ListBoxRow()
        row.set_child(Gtk.Label(label=tr(cat), xalign=0))
        row._cat = cat  # type: ignore[attr-defined]
        rail.append(row)
        rail_rows[cat] = row
    rail.select_row(rail_rows["Discover"])
    rail_frame = Gtk.Frame(); rail_frame.add_css_class("card")
    rail_frame.set_child(rail)
    body.append(rail_frame)

    list_box = Gtk.ListBox()
    list_box.add_css_class("zde-app-list")
    list_box.set_selection_mode(Gtk.SelectionMode.SINGLE)
    scroll = Gtk.ScrolledWindow()
    scroll.set_hexpand(True); scroll.set_vexpand(True)
    scroll.set_child(list_box)

    # Remote discovery section (AppStream + Flathub) under the catalog list;
    # it becomes visible while a search query is active.
    remote_box = Gtk.ListBox()
    remote_box.add_css_class("zde-app-list")
    remote_box.set_selection_mode(Gtk.SelectionMode.SINGLE)
    remote_scroll = Gtk.ScrolledWindow()
    remote_scroll.set_min_content_height(0)
    remote_scroll.set_child(remote_box)
    remote_header = Gtk.Label(xalign=0)
    remote_header.add_css_class("zde-menu-title")
    remote_status = Gtk.Label(xalign=0)
    remote_status.add_css_class("muted")
    remote_section = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
    remote_section.set_visible(False)
    remote_section.append(remote_header)
    remote_section.append(remote_status)
    remote_section.append(remote_scroll)

    cards_col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
    cards_col.append(scroll)
    cards_col.append(remote_section)
    cards_frame = Gtk.Frame(); cards_frame.add_css_class("card")
    cards_frame.set_child(cards_col)
    body.append(cards_frame)

    # Details pane: rich information for the currently selected app.
    det_frame = Gtk.Frame(); det_frame.add_css_class("card")
    det_frame.set_size_request(225, -1)
    det_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
    det_box.set_margin_top(12); det_box.set_margin_bottom(12)
    det_box.set_margin_start(12); det_box.set_margin_end(12)
    det_frame.set_child(det_box)
    body.append(det_frame)

    def show_details(app: dict) -> None:
        while True:
            child = det_box.get_first_child()
            if child is None:
                break
            det_box.remove(child)
        icon = _app_image(app, 64)
        icon.set_halign(Gtk.Align.CENTER)
        det_box.append(icon)
        name = Gtk.Label(label=app["name"]); name.add_css_class("h1")
        name.set_wrap(True); name.set_justify(Gtk.Justification.CENTER)
        det_box.append(name)
        desc = Gtk.Label(label=app["desc"]); desc.set_wrap(True); desc.set_xalign(0)
        desc.add_css_class("muted")
        det_box.append(desc)
        plan = plan_install(app, system)
        # Remote apps carry their own source label (AppStream / Flathub).
        if app.get("remote"):
            source_name = str(app.get("source") or "remote")
        else:
            source_name = plan[0] if plan else "appimage"
        chip = Gtk.Label(label=f"source: {source_name}")
        chip.add_css_class("chip"); chip.set_halign(Gtk.Align.CENTER)
        det_box.append(chip)
        # Live metadata row: version, approximate size and install status.
        info_bits = []
        if app.get("version"):
            info_bits.append(f"v{app['version']}")
        if app.get("size_mb"):
            info_bits.append(f"~{app['size_mb']} MB")
        installed = is_installed(app, system, state)
        info_bits.append(tr("Installed") if installed else tr("Not installed"))
        info = Gtk.Label(label=" · ".join(info_bits))
        info.add_css_class("muted"); info.set_halign(Gtk.Align.CENTER)
        info.set_wrap(True)
        det_box.append(info)
        cats = Gtk.Label(label=app.get("cat", ""))
        cats.add_css_class("muted"); cats.set_halign(Gtk.Align.CENTER)
        det_box.append(cats)
        if app.get("remote") and not app.get("app_id"):
            # Local AppStream hit: the app already lives on this system.
            note = Gtk.Label(label=tr("Found on this system"))
            note.add_css_class("muted"); note.set_halign(Gtk.Align.CENTER)
            det_box.append(note)
        elif installed:
            row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
            upd = Gtk.Button(label=tr("Update")); upd.add_css_class("ghost")
            upd.connect("clicked", lambda _b, a=app: run_install(a))
            rm = Gtk.Button(label=tr("Remove")); rm.add_css_class("ghost")
            rm.connect("clicked", lambda _b, a=app: run_remove(a))
            row.append(upd); row.append(rm)
            det_box.append(row)
        else:
            b = Gtk.Button(label=tr("Install")); b.add_css_class("primary")
            b.connect("clicked", lambda _b, a=app: run_install(a))
            det_box.append(b)

    def on_row_selected(_lb, row) -> None:
        app = getattr(row, "_zde_app", None)
        if app:
            show_details(app)

    list_box.connect("row-selected", on_row_selected)
    remote_box.connect("row-selected", on_row_selected)

    current_cat = {"name": "Discover"}
    query = {"text": ""}

    def _icon(name: str) -> Gtk.Image:
        theme = Gtk.IconTheme.get_for_display(win.get_display())
        if name and theme.has_icon(name):
            return Gtk.Image.new_from_icon_name(name)
        return Gtk.Image.new_from_icon_name("application-x-executable-symbolic")

    def _app_image(app: dict, size: int) -> Gtk.Image:
        """Real icon for a catalog or remote app: downloaded file first,
        then the best theme match (Papirus-Dark preferred), generic last."""
        icon_file = str(app.get("icon_file") or "")
        if icon_file and Path(icon_file).is_file():
            img = Gtk.Image.new_from_file(icon_file)
        else:
            candidates = [app.get("icon", "")]
            candidates += list(app.get("icon_candidates", []))
            img = _icon(resolve_app_icon([c for c in candidates if c]))
        img.set_pixel_size(size)
        return img

    def run_install(app: dict, source_override: str | None = None) -> None:
        plan = None
        if source_override:
            spec = app.get("pkgs", {}).get(source_override)
            if spec:
                plan = (source_override, spec)
        if plan is None:
            plan = plan_install(app, system)
        if plan is None:
            # Last-resort AppImage for AB DM.
            if app.get("special") == "abdm":
                plan = ("appimage", "ab-download-manager")
            else:
                status.set_text("No compatible source found for this system.")
                return
        backend, spec = plan
        status.set_text(f"{app['name']}: installing via {backend}…")
        append_output(f"$ mira-store install {app['id']}  [{backend}:{spec}]")
        set_busy(True, f"Installing {app['name']} via {backend}…")
        out_revealer.set_expanded(True)

        def worker():
            ok, msg = False, ""
            try:
                if backend == "appimage" and spec == "ab-download-manager":
                    def report(line: str):
                        GLib.idle_add(lambda: (append_output(line), False)[1])
                    ok, msg = install_abdm_appimage(report)
                else:
                    argv = build_command(backend, spec)
                    proc = subprocess.run(argv, capture_output=True, text=True, timeout=1800)
                    ok = proc.returncode == 0
                    msg = (proc.stdout or "")[-400:] + (proc.stderr or "")[-400:]
            except subprocess.TimeoutExpired:
                msg = "Operation timed out."
            except OSError as exc:
                msg = str(exc)

            def done():
                set_busy(False, "Installed" if ok else "Failed")
                status.set_text(("OK: " if ok else "FAIL: ") + f"{app['name']}: {msg[-140:]}")
                append_output(msg.strip() or ("Done." if ok else "Failed."))
                refresh()
                return False
            GLib.idle_add(done)

        threading.Thread(target=worker, daemon=True).start()

    def run_remove(app: dict) -> None:
        plan = plan_install(app, system)
        if not plan:
            return
        backend, spec = plan
        if app["id"] in state.get("appimages", {}):
            path = Path(state["appimages"].pop(app["id"]))
            save_state(state)
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass
            refresh()
            return
        if backend == "flatpak":
            argv = ["flatpak", "uninstall", "--user", "-y", spec]
        elif backend == "pacman":
            argv = ["pkexec", "pacman", "-Rns", "--noconfirm", *spec.split()]
        elif backend == "dnf":
            argv = ["pkexec", "dnf", "remove", "-y", *spec.split()]
        elif backend == "apt":
            argv = ["pkexec", "apt-get", "remove", "-y", *spec.split()]
        else:
            status.set_text("Removal for this source must be done in its manager.")
            return
        set_busy(True, f"Removing {app['name']}…")

        def worker():
            try:
                p = subprocess.run(argv, capture_output=True, text=True, timeout=900)
                msg = (p.stderr or p.stdout or "")[-300:]
                ok = p.returncode == 0
            except (OSError, subprocess.SubprocessError) as exc:
                ok, msg = False, str(exc)
            GLib.idle_add(lambda: (
                set_busy(False, "Removed" if ok else "Remove failed"),
                status.set_text(msg[-140:]), refresh(), False)[3])

        threading.Thread(target=worker, daemon=True).start()

    def make_card(app: dict) -> Gtk.ListBoxRow:
        row = Gtk.ListBoxRow()
        box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        box.set_margin_top(8); box.set_margin_bottom(8)
        box.set_margin_start(10); box.set_margin_end(10)
        row.set_child(box)

        box.append(_app_image(app, 40))

        texts = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
        texts.set_hexpand(True)
        name = Gtk.Label(xalign=0); name.set_markup(f"<b>{GLib.markup_escape_text(app['name'])}</b>")
        desc = Gtk.Label(xalign=0); desc.set_text(app["desc"])
        desc.add_css_class("muted"); desc.set_wrap(True)
        texts.append(name); texts.append(desc)

        plan = plan_install(app, system)
        source_name = plan[0] if plan else "appimage"
        pkgs = app.get("pkgs", {})
        all_sources = [s for s in ("pacman", "dnf", "apt", "aur", "flatpak", "snap")
                       if pkgs.get(s)]
        if app.get("special") == "abdm":
            all_sources.append("appimage")
        bits = [f"best: {source_name}"]
        if app.get("version"):
            bits.append(f"v{app['version']}")
        if app.get("size_mb"):
            bits.append(f"~{app['size_mb']} MB")
        if all_sources:
            bits.append("sources: " + ", ".join(all_sources))
        meta = Gtk.Label(xalign=0)
        meta.set_markup(f"<span size='small' alpha='65%'>{GLib.markup_escape_text(' · '.join(bits))}</span>")
        texts.append(meta)
        box.append(texts)

        installed = is_installed(app, system, state)
        if installed:
            btn = Gtk.Button(label=tr("Remove"))
            btn.add_css_class("ghost")
            btn.connect("clicked", lambda _b, a=app: run_remove(a))
        else:
            btn = Gtk.Button(label=tr("Install"))
            btn.add_css_class("primary")
            btn.connect("clicked", lambda _b, a=app: run_install(a))
        box.append(btn)

        # Source override menu.
        menu = Gtk.MenuButton()
        menu.set_icon_name("view-more-symbolic")
        pop = Gtk.Popover()
        pop_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        pop_box.set_margin_top(6); pop_box.set_margin_bottom(6)
        pop_box.set_margin_start(6); pop_box.set_margin_end(6)
        for backend in ("pacman", "aur", "dnf", "apt", "flatpak", "snap"):
            spec = app.get("pkgs", {}).get(backend)
            if spec:
                b = Gtk.Button(label=f"Install via {backend}")
                b.add_css_class("ghost")
                b.connect("clicked", lambda _b, a=app, src=backend: (pop.popdown(), run_install(a, src)))
                pop_box.append(b)
        if app.get("special") == "abdm":
            b = Gtk.Button(label="Install AppImage (GitHub)")
            b.add_css_class("ghost")
            b.connect("clicked", lambda _b, a=app: (pop.popdown(), run_install(a, "appimage")))
            pop_box.append(b)
        pop.set_child(pop_box)
        menu.set_popover(pop)
        box.append(menu)
        row._zde_app = app  # type: ignore[attr-defined]
        return row

    def clear_list() -> None:
        child = list_box.get_first_child()
        while child is not None:
            nxt = child.get_next_sibling()
            list_box.remove(child)
            child = nxt

    # ---- Remote discovery UI machinery (AppStream index + Flathub API) ----
    remote_state = {"token": 0, "index": None, "building": False,
                    "debounce": 0}

    def clear_remote() -> None:
        child = remote_box.get_first_child()
        while child is not None:
            nxt = child.get_next_sibling()
            remote_box.remove(child)
            child = nxt

    def make_remote_card(item: dict) -> Gtk.ListBoxRow:
        row = Gtk.ListBoxRow()
        box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=12)
        box.set_margin_top(6); box.set_margin_bottom(6)
        box.set_margin_start(10); box.set_margin_end(10)
        row.set_child(box)
        img = _app_image(item, 34)
        row._zde_img = img  # type: ignore[attr-defined]
        box.append(img)
        texts = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        texts.set_hexpand(True)
        nm = Gtk.Label(xalign=0)
        nm.set_markup(f"<b>{GLib.markup_escape_text(item['name'])}</b>")
        texts.append(nm)
        if item.get("desc"):
            d = Gtk.Label(xalign=0); d.set_text(item["desc"])
            d.add_css_class("muted"); d.set_wrap(True)
            d.set_max_width_chars(52)
            texts.append(d)
        src = Gtk.Label(xalign=0)
        src.set_markup(
            f"<span size='small' alpha='60%'>"
            f"{GLib.markup_escape_text(str(item.get('source', 'Remote')))}"
            f"</span>")
        texts.append(src)
        box.append(texts)
        if item.get("app_id"):
            btn = Gtk.Button(label=tr("Install"))
            btn.add_css_class("primary")
            btn.connect("clicked", lambda _b, a=item: run_install(a))
            box.append(btn)
        else:
            note = Gtk.Label(label=tr("On this system"))
            note.add_css_class("muted")
            box.append(note)
        row._zde_app = item  # type: ignore[attr-defined]
        return row

    def populate_appstream(token: int, q: str) -> bool:
        if token != remote_state["token"]:
            return False
        index = remote_state["index"] or []
        hits = []
        for comp in index:
            blob = " ".join((comp.get("name", ""), comp.get("summary", ""),
                             comp.get("id", ""), comp.get("pkgname", ""))).casefold()
            if q in blob:
                hits.append(comp)
            if len(hits) >= 8:
                break
        clear_remote()
        for comp in hits:
            candidates = [comp.get("icon_name", ""), comp.get("pkgname", ""),
                          comp.get("id", ""), comp.get("name", "")]
            item = {
                "id": comp.get("id", comp.get("name", "")),
                "name": comp.get("name", "?"),
                "desc": comp.get("summary", ""),
                "cat": "Discover",
                "pkgs": {},
                "remote": True,
                "source": "AppStream",
                "icon": resolve_app_icon(candidates),
                "icon_candidates": candidates,
                "icon_file": "",
            }
            remote_box.append(make_remote_card(item))
        remote_status.set_text(
            f"{len(hits)} local AppStream match(es)" if hits
            else "No local AppStream matches — checking Flathub…")
        return False

    def add_flathub_row(token: int, item: dict) -> bool:
        if token != remote_state["token"]:
            return False
        remote_box.append(make_remote_card(item))
        return False

    def run_remote_search(token: int, q: str) -> None:
        # 1) Local AppStream index: instant when cached, otherwise built
        #    once in the background (the flatpak archive is large).
        if remote_state["index"] is not None:
            populate_appstream(token, q)
        elif not remote_state["building"]:
            remote_state["building"] = True
            remote_status.set_text("Building the local AppStream index…")

            def build_worker():
                idx = build_appstream_index()
                remote_state["index"] = idx
                remote_state["building"] = False
                if token == remote_state["token"]:
                    GLib.idle_add(populate_appstream, token, q)

            threading.Thread(target=build_worker, daemon=True).start()
        # 2) Flathub API (fully async; icons cached on disk).
        def flathub_worker():
            results = flathub_search(q)
            if token != remote_state["token"]:
                return
            added = 0
            for item in results:
                if item.get("icon_url") and added < 6:
                    item["icon_file"] = download_icon(
                        item["icon_url"], item["id"] or item["name"])
                if token != remote_state["token"]:
                    return
                item.setdefault("cat", "Discover")
                item.setdefault("pkgs", {"flatpak": item.get("app_id", "")}
                                 if item.get("app_id") else {})
                item.setdefault("remote", True)
                item.setdefault("icon_candidates",
                                [item.get("name", ""), item.get("id", "")])
                GLib.idle_add(add_flathub_row, token, item)
                added += 1
            if added == 0 and token == remote_state["token"]:
                remote_status.set_text(
                    "No Flathub matches (offline or nothing found).")
        threading.Thread(target=flathub_worker, daemon=True).start()

    def schedule_remote_search(q: str) -> None:
        # Debounce keystrokes so the API is queried once per pause.
        if remote_state["debounce"]:
            GLib.source_remove(remote_state["debounce"])
            remote_state["debounce"] = 0
        remote_state["debounce"] = GLib.timeout_add(
            350, lambda: (start_remote_search(q), False)[1])

    def start_remote_search(q: str) -> None:
        remote_state["token"] += 1
        token = remote_state["token"]
        clear_remote()
        remote_status.set_text("Searching AppStream and Flathub…")
        run_remote_search(token, q)

    def refresh() -> None:
        clear_list()
        q = query["text"].casefold()
        cat = current_cat["name"]
        src = current_source["name"]
        for app in CATALOG:
            if cat != "Discover" and app["cat"] != cat:
                continue
            if app.get("only_vm") and not system["is_vm"] and cat == "Discover":
                continue
            # Source filter chips (Auto Best keeps every app visible).
            pkgs = app.get("pkgs", {})
            native = bool(pkgs.get("pacman") or pkgs.get("dnf") or pkgs.get("apt"))
            if src == "native" and not native:
                continue
            if src == "aur" and not pkgs.get("aur"):
                continue
            if src == "flatpak" and not pkgs.get("flatpak"):
                continue
            if src == "snap" and not pkgs.get("snap"):
                continue
            if src == "appimage" and app.get("special") != "abdm" and (
                    native or pkgs.get("flatpak") or pkgs.get("snap")):
                continue
            if q and q not in (app["name"] + " " + app["desc"] + " " + app["id"]).casefold():
                continue
            list_box.append(make_card(app))
        if list_box.get_first_child() is None:
            empty = Gtk.Label(label="No matching apps.")
            empty.add_css_class("muted")
            list_box.append(empty)
        else:
            first = list_box.get_first_child()
            first_app = getattr(first, "_zde_app", None)
            if first_app:
                list_box.select_row(first)
                show_details(first_app)
        # Remote discovery for the active query (debounced, async).
        if q and len(q) >= 2:
            remote_section.set_visible(True)
            remote_header.set_label(f"Remote matches for '{query['text']}'")
            schedule_remote_search(q)
        else:
            remote_section.set_visible(False)

    def on_search(entry: Gtk.SearchEntry) -> None:
        query["text"] = entry.get_text()
        refresh()

    def on_cat(_lb, row: Gtk.ListBoxRow) -> None:
        current_cat["name"] = row._cat  # type: ignore[attr-defined]
        refresh()

    search.connect("search-changed", on_search)
    rail.connect("row-activated", on_cat)

    # ---- Special tooling cards (Wine / Waydroid / Brave integration) ------ #
    tools = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
    tools.set_margin_top(4)

    def tool_button(label: str, cb, style: str = "ghost") -> Gtk.Button:
        b = Gtk.Button(label=label)
        b.add_css_class(style)
        b.connect("clicked", cb)
        tools.append(b)
        return b

    def wine_init(_b):
        prefix = Path.home() / ".local/share/miraos/wine"
        prefix.mkdir(parents=True, exist_ok=True)
        run_foot(f"export WINEPREFIX={prefix}; wineboot -i && echo Wine prefix ready")

    def wine_run_exe(_b):
        dialog = Gtk.FileDialog(title="Select a Windows executable")
        def opened(_d, result):
            try:
                f = dialog.open_finish(result)
                if f and f.get_path():
                    prefix = Path.home() / ".local/share/miraos/wine"
                    run_foot(f"export WINEPREFIX={prefix}; wine {f.get_path()!r}")
            except GLib.Error:
                pass
        dialog.open(win, None, opened)

    def waydroid_init(_b):
        run_foot("pkexec waydroid init && waydroid session start")

    def waydroid_ui(_b):
        subprocess.Popen(["waydroid", "show-full-ui"], start_new_session=True,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def brave_policy(_b):
        ok, msg = configure_brave_abdm_policy()
        status.set_text(msg)
        append_output(msg)

    tool_button("Initialize Wine", wine_init)
    tool_button("Run .exe with Wine", wine_run_exe)
    tool_button("Initialize Waydroid", waydroid_init)
    tool_button("Open Android UI", waydroid_ui)
    tool_button("Brave + AB DM integration", brave_policy, "primary")
    root.append(tools)

    refresh()

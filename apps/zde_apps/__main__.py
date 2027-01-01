"""ZDE apps entry point:  python3 -m zde_apps <app-key>"""

from __future__ import annotations

import sys

from .common import launch
from . import booster_app, guard_app, installer_app, media_apps, mira_ai, mira_store, system_apps, welcome_app, wine_studio

APPS = {
    "files":    ("zde-files",    " Files",      860, 580, media_apps.build_files),
    "viewer":   ("zde-viewer",   " Image Viewer",      940, 680, media_apps.build_viewer),
    "media":    ("zde-media",    " Media Player",   800, 560, media_apps.build_media),
    "shot":     ("zde-shot",     " Screenshot",       500, 470, media_apps.build_shot),
    "monitor":  ("zde-monitor",  " System Monitor",    720, 600, system_apps.build_monitor),
    "drivers":  ("zde-drivers",  " Drivers",       700, 540, system_apps.build_drivers),
    "notes":    ("zde-notes",    " Notes",       660, 580, system_apps.build_notes),
    "calc":     ("zde-calc",     " Calculator",       380, 580, system_apps.build_calc),
    "cleaner":  ("zde-cleaner",  " Cleaner",     580, 580, system_apps.build_cleaner),
    "booster":  ("zde-booster",  " Mira Booster",  640, 620, booster_app.build_booster),
    "guard":    ("mira-guard",   " Mira Smart Guard", 640, 560, guard_app.build_guard),
    "wine":     ("zde-wine",     " Mira Wine Studio", 880, 640, wine_studio.build_wine_studio),
    "installer":("zde-installer"," MiraOS Installer", 760, 620, installer_app.build_installer),
    "store":    ("mira-store",   " Mira Store",    980, 680, mira_store.build_store),
    "welcome":  ("mira-welcome", " Welcome to MiraOS", 680, 580, welcome_app.build_welcome),
    "mira-ai":  ("mira-ai",      " Mira AI",   480, 640, mira_ai.build_mira_ai),
}


def main() -> int:
    key = sys.argv[1] if len(sys.argv) > 1 else ""
    if key not in APPS:
        print(f"zde-apps: unknown app '{key}'. Available: {', '.join(APPS)}", file=sys.stderr)
        return 2
    _id, title, w, h, build = APPS[key]
    return launch(key, title, w, h, build)


if __name__ == "__main__":
    raise SystemExit(main())

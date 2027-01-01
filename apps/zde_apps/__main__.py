"""نقطة تشغيل تطبيقات ZDE:  python3 -m zde_apps <app-key>"""

from __future__ import annotations

import sys

from .common import launch
from . import media_apps, mira_ai, store, system_apps

APPS = {
    "files":    ("zde-files",    " ملفات ZDE",      860, 580, media_apps.build_files),
    "viewer":   ("zde-viewer",   " عارض الصور",      940, 680, media_apps.build_viewer),
    "media":    ("zde-media",    " مشغّل الوسائط",   800, 560, media_apps.build_media),
    "shot":     ("zde-shot",     " لقطات ZDE",       500, 470, media_apps.build_shot),
    "monitor":  ("zde-monitor",  " مراقب النظام",    720, 600, system_apps.build_monitor),
    "drivers":  ("zde-drivers",  " التعريفات",       700, 540, system_apps.build_drivers),
    "notes":    ("zde-notes",    " مفكرة ZDE",       660, 580, system_apps.build_notes),
    "calc":     ("zde-calc",     " آلة حاسبة",       380, 580, system_apps.build_calc),
    "cleaner":  ("zde-cleaner",  " منظف النظام",     580, 580, system_apps.build_cleaner),
    "software": ("zde-software", " ZDE Software",    980, 680, store.build_store),
    "mira-ai":  ("mira-ai",      " مساعد Mira AI",   480, 640, mira_ai.build_mira_ai),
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

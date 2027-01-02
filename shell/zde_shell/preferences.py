"""User preferences: a single JSON file at $XDG_CONFIG_HOME/zde/settings.json.

This is currently the actual persistence layer. In the future it is intended to
be managed by the Blood service (`daemons/blood-state/`) over UDS; this file
remains the automatic fallback path when the Blood interpreter is absent.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

DEFAULTS: dict[str, Any] = {
    "theme": "catppuccin-mocha",
    "gap": 6,
    "wallpaper": "",
    "terminal": "foot",
    "autostart": True,
}

THEMES = (
    "catppuccin-mocha",
    "tokyo-night",
    "rose-pine",
    "nord",
    "dracula",
    "gruvbox_dark",
    "one_dark",
    "everforest",
    "kanagawa",
    "monokai_pro",
    "solarized_dark",
    "cyberpunk",
    "catppuccin_latte",
    "macos_sonoma",
    "macos_sequoia_dark",
    "macos_sequoia_light",
    "pylon_material3",
    "nordic_frost",
    "midnight_oled",
    "emerald_glass",
)


def config_dir() -> Path:
    base = os.environ.get("XDG_CONFIG_HOME")
    root = Path(base) if base else Path.home() / ".config"
    path = root / "zde"
    path.mkdir(parents=True, exist_ok=True)
    return path


def config_path() -> Path:
    return config_dir() / "settings.json"


def load() -> dict[str, Any]:
    data = dict(DEFAULTS)
    try:
        raw = json.loads(config_path().read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            for key, value in raw.items():
                data[key] = value
    except (OSError, ValueError):
        pass
    # Normalize values.
    if data.get("theme") not in THEMES:
        data["theme"] = DEFAULTS["theme"]
    try:
        data["gap"] = max(0, min(64, int(data.get("gap", 6))))
    except (TypeError, ValueError):
        data["gap"] = 6
    return data


def save(values: dict[str, Any]) -> None:
    current = load()
    current.update(values)
    tmp = config_path().with_suffix(".json.tmp")
    tmp.write_text(json.dumps(current, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, config_path())

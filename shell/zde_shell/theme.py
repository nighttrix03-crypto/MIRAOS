"""Theme loading: a color file (@define-color) plus the unified app.css stylesheet."""

from __future__ import annotations

from pathlib import Path

from . import preferences

_PKG = Path(__file__).parent


def theme_file(name: str) -> Path:
    path = _PKG / "themes" / f"{name}.css"
    if path.is_file():
        return path
    return _PKG / "themes" / f"{preferences.DEFAULTS['theme']}.css"


def build_css(name: str) -> bytes:
    tokens = theme_file(name).read_text(encoding="utf-8")
    app_css = (_PKG / "app.css").read_text(encoding="utf-8")
    return (tokens + "\n" + app_css).encode("utf-8")


def apply_to_provider(provider, name: str) -> None:
    provider.load_from_data(build_css(name))

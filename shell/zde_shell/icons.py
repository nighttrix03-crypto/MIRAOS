"""Icon resolution helpers: prefer the Papirus theme, degrade gracefully.

ZDE targets a professional look, so the shell and its apps resolve icon
names against the *live* icon theme and prefer the crisp Papirus artwork
when it is installed (user install in ~/.local/share/icons or a distro
package). Every lookup falls back through a candidate list and finally to
a symbolic name, so the UI never renders a broken icon on systems without
Papirus.
"""

from __future__ import annotations

from pathlib import Path

_PREFERRED = "Papirus-Dark"


def _theme_roots():
    """Icon theme search roots, most specific first."""
    yield Path.home() / ".local/share/icons"
    yield Path("/usr/local/share/icons")
    yield Path("/usr/share/icons")


def papirus_available() -> bool:
    """True when a Papirus-Dark theme directory exists in any root."""
    for root in _theme_roots():
        if (root / _PREFERRED / "index.theme").is_file():
            return True
    return False


def activate_preferred_theme() -> None:
    """Point GTK at Papirus-Dark when the theme is installed.

    Called once at shell startup and by every app launch. It is a no-op
    when Papirus is missing, so host systems keep their configured theme.
    """
    if not papirus_available():
        return
    try:
        from gi.repository import Gtk

        settings = Gtk.Settings.get_default()
        if settings is not None:
            settings.set_property("gtk-icon-theme-name", _PREFERRED)
    except Exception:
        pass


def resolve(candidates, fallback: str = "application-x-executable") -> str:
    """Return the first candidate present in the live icon theme.

    `candidates` is any iterable of icon names ordered by preference (for
    example Papirus names first, symbolic names last). When nothing matches
    the first candidate is returned anyway so callers keep a stable value.
    """
    names = list(candidates)
    if not names:
        return fallback
    try:
        from gi.repository import Gdk, Gtk

        display = Gdk.Display.get_default()
        if display is not None:
            theme = Gtk.IconTheme.get_for_display(display)
            if theme is not None:
                for name in names:
                    if name and theme.has_icon(name):
                        return name
    except Exception:
        pass
    return names[0]

"""خلفية سطح مكتب اختيارية: طبقة layer-shell خلفية تعرض صورة Cover.

لا تُنشأ إلا عند اختيار المستخدم صورة، حتى يبقى السلوك الافتراضي (لون المُركّب)
خفيفاً وبدون أي سطح إضافي.
"""

from __future__ import annotations

import gi

gi.require_version("Gtk", "4.0")
from gi.repository import Gtk  # noqa: E402

try:
    gi.require_version("Gtk4LayerShell", "1.0")
    from gi.repository import Gtk4LayerShell  # noqa: E402

    HAS_LAYER_SHELL = True
except (ValueError, ImportError):
    HAS_LAYER_SHELL = False


class BackgroundWindow(Gtk.ApplicationWindow):
    def __init__(self, app, image_path: str):
        super().__init__(application=app)
        self.set_decorated(False)
        self.set_can_focus(False)

        picture = Gtk.Picture.new_for_filename(image_path)
        picture.set_content_fit(Gtk.ContentFit.COVER)
        picture.set_hexpand(True)
        picture.set_vexpand(True)
        self.set_child(picture)

        if HAS_LAYER_SHELL:
            try:
                Gtk4LayerShell.init_for_window(self)
                Gtk4LayerShell.set_layer(self, Gtk4LayerShell.Layer.BACKGROUND)
                # تثبيت على كل الحواف => ملء الشاشة.
                for edge in (
                    Gtk4LayerShell.Edge.TOP,
                    Gtk4LayerShell.Edge.BOTTOM,
                    Gtk4LayerShell.Edge.LEFT,
                    Gtk4LayerShell.Edge.RIGHT,
                ):
                    Gtk4LayerShell.set_anchor(self, edge, True)
                Gtk4LayerShell.set_exclusive_zone(self, -1)
                Gtk4LayerShell.set_keyboard_mode(
                    self, Gtk4LayerShell.KeyboardMode.NONE
                )
                Gtk4LayerShell.set_namespace(self, "zde-background")
            except (TypeError, ValueError):
                pass

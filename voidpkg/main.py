"""Application entry point, Adwaita styling, and persistent settings for VoidPkg."""

from __future__ import annotations

import sys

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
gi.require_version("Gdk", "4.0")
from gi.repository import Adw, Gdk, Gio, Gtk

from voidpkg import APP_ID
from voidpkg.config import AppConfig, clamp_font_size, normalize_updates_sort
from voidpkg.window import VoidPkgWindow

APP_CSS = """
.count-badge {
    font-weight: 600;
    padding: 2px 7px;
    border-radius: 999px;
    background-color: alpha(currentColor, 0.10);
}

.pkg-row {
    min-height: 44px;
}

.pkg-name {
    font-weight: 600;
}

.row-install-btn {
    padding: 2px 10px;
    min-height: 24px;
}

.status-pill {
    font-weight: 600;
    padding: 2px 8px;
    border-radius: 999px;
}

.pill-installed {
    background-color: alpha(@success_color, 0.16);
    color: @success_color;
}

.pill-manual {
    background-color: alpha(@accent_color, 0.16);
    color: @accent_color;
}

.pill-update {
    background-color: alpha(@warning_color, 0.20);
    color: @warning_color;
}

.pill-held {
    background-color: alpha(@error_color, 0.16);
    color: @error_color;
}

.pill-orphan {
    background-color: alpha(@warning_color, 0.14);
    color: @warning_color;
}

.pill-queued {
    background-color: alpha(@accent_bg_color, 0.25);
    color: @accent_color;
}

.pill-neutral {
    background-color: alpha(currentColor, 0.08);
    color: alpha(currentColor, 0.72);
}

.pill-button {
    padding: 2px 9px;
    min-height: 24px;
    border-radius: 999px;
}

.keycap-pill {
    font-family: monospace;
    font-weight: 600;
    padding: 3px 8px;
    border-radius: 6px;
    background-color: alpha(currentColor, 0.09);
}

.context-bar {
    padding: 8px 12px;
    border-radius: 10px;
    background-color: alpha(@accent_color, 0.10);
}

.log-drawer {
    border-top: 1px solid alpha(currentColor, 0.14);
    background-color: @view_bg_color;
}
"""


def build_font_css(base_px: int) -> str:
    """Generate dynamic CSS scaling text cleanly across the entire application."""
    px = clamp_font_size(base_px)
    small_px = max(10, px - 1)
    caption_px = max(10, px - 2)
    title_px = px + 6
    return f"""
window, dialog, popover {{
    font-size: {px}px;
}}

.title-2 {{
    font-size: {title_px}px;
}}

.pkg-name {{
    font-size: {px}px;
}}

.pkg-version,
.pill-button,
.keycap-pill,
.row-install-btn {{
    font-size: {small_px}px;
}}

.caption,
.count-badge,
.status-pill {{
    font-size: {caption_px}px;
}}

.log-drawer textview {{
    font-size: {small_px}px;
}}
"""


class VoidPkgApplication(Adw.Application):
    """Main Adw.Application instance with system theme and persistent settings."""

    def __init__(self) -> None:
        super().__init__(
            application_id=APP_ID,
            flags=Gio.ApplicationFlags.DEFAULT_FLAGS,
        )
        self._window: VoidPkgWindow | None = None
        self._config = AppConfig.load()
        self._font_css_provider: Gtk.CssProvider | None = None

    @property
    def font_size(self) -> int:
        return self._config.font_size

    def set_font_size(self, size: int) -> int:
        clamped = clamp_font_size(size)
        self._config.font_size = clamped
        self._config.save()
        self._apply_font_css(clamped)
        return clamped

    @property
    def updates_sort(self) -> str:
        return self._config.updates_sort

    def set_updates_sort(self, mode: str) -> str:
        normalized = normalize_updates_sort(mode)
        self._config.updates_sort = normalized
        self._config.save()
        return normalized

    def _apply_font_css(self, size: int) -> None:
        if self._font_css_provider is not None:
            self._font_css_provider.load_from_string(build_font_css(size))

    def do_startup(self) -> None:
        Adw.Application.do_startup(self)

        # Follow GNOME system dark/light style automatically
        style_manager = Adw.StyleManager.get_default()
        style_manager.set_color_scheme(Adw.ColorScheme.DEFAULT)

        display = Gdk.Display.get_default()
        if display is not None:
            base_provider = Gtk.CssProvider()
            base_provider.load_from_string(APP_CSS)
            Gtk.StyleContext.add_provider_for_display(
                display,
                base_provider,
                Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION,
            )

            self._font_css_provider = Gtk.CssProvider()
            self._font_css_provider.load_from_string(
                build_font_css(self._config.font_size)
            )
            Gtk.StyleContext.add_provider_for_display(
                display,
                self._font_css_provider,
                Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION + 1,
            )

    def do_activate(self) -> None:
        if self._window is None:
            self._window = VoidPkgWindow(self)
        self._window.present()


def main(argv: list[str] | None = None) -> int:
    app = VoidPkgApplication()
    return app.run(sys.argv if argv is None else argv)


if __name__ == "__main__":
    sys.exit(main())

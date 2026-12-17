"""Persistent user configuration for VoidPkg (~/.config/voidpkg/config.json)."""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass
from pathlib import Path

DEFAULT_FONT_SIZE = 14
MIN_FONT_SIZE = 11
MAX_FONT_SIZE = 24


def clamp_font_size(size: int) -> int:
    """Clamp font size to the supported range."""
    return max(MIN_FONT_SIZE, min(MAX_FONT_SIZE, int(size)))


def get_config_path() -> Path:
    """Return the XDG-compliant config file path for VoidPkg."""
    xdg_home = os.environ.get("XDG_CONFIG_HOME", "").strip()
    base = Path(xdg_home) if xdg_home else Path.home() / ".config"
    return base / "voidpkg" / "config.json"


@dataclass
class AppConfig:
    font_size: int = DEFAULT_FONT_SIZE

    @classmethod
    def load(cls, path: Path | None = None) -> "AppConfig":
        cfg_path = path or get_config_path()
        try:
            data = json.loads(cfg_path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and "font_size" in data:
                return cls(font_size=clamp_font_size(int(data["font_size"])))
        except (OSError, ValueError, TypeError):
            pass
        return cls()

    def save(self, path: Path | None = None) -> None:
        cfg_path = path or get_config_path()
        try:
            cfg_path.parent.mkdir(parents=True, exist_ok=True)
            cfg_path.write_text(
                json.dumps(asdict(self), indent=2) + "\n",
                encoding="utf-8",
            )
        except OSError:
            pass

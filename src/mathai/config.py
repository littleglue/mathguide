"""Settings + per-user paths.

Data location rules (in order):

1. ``MATHGUIDE_DATA`` environment variable;
2. a ``data`` directory next to the executable (portable mode);
3. ``%APPDATA%\\MathGuide``.

The API key may come from ``MATHGUIDE_API_KEY`` / ``DEEPSEEK_API_KEY`` in the
environment, from a ``.env`` file in the data directory, or from the settings
saved in the GUI. Nothing is baked into the executable.
"""

from __future__ import annotations

import json
import os
import sys
from dataclasses import asdict, dataclass, fields
from pathlib import Path
from typing import Any

from . import DEFAULT_BASE_URL, DEFAULT_MODEL, DEFAULT_UPDATE_URL

APP_DIRNAME = "MathGuide"
DEBUG = bool(os.environ.get("MATHGUIDE_DEBUG"))


def debug_log(message: str) -> None:
    if not DEBUG:
        return
    try:
        with open(Path(os.environ.get("TEMP", ".")) / "mathguide-debug.log", "a", encoding="utf-8") as fh:
            fh.write(message + "\n")
    except OSError:
        pass


def _exe_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    # Running from source: walk up from src/mathai/config.py to the project root.
    return Path(__file__).resolve().parents[2]


def data_dir() -> Path:
    override = os.environ.get("MATHGUIDE_DATA", "").strip()
    if override:
        path = Path(override).expanduser()
    else:
        portable = _exe_dir() / "data"
        if (portable / ".portable").exists() or (
            getattr(sys, "frozen", False) and portable.is_dir()
        ):
            path = portable
        else:
            base = os.environ.get("APPDATA") or os.environ.get("LOCALAPPDATA")
            path = (Path(base) / APP_DIRNAME) if base else (Path.home() / f".{APP_DIRNAME}")
    path.mkdir(parents=True, exist_ok=True)
    return path


def db_path() -> Path:
    return data_dir() / "mathguide.db"


def config_path() -> Path:
    return data_dir() / "config.json"


def log_path() -> Path:
    return data_dir() / "mathguide.log"


def env_api_key() -> str:
    for name in ("MATHGUIDE_API_KEY", "DEEPSEEK_API_KEY"):
        value = os.environ.get(name, "").strip()
        if value:
            return value
    env_file = data_dir() / ".env"
    if env_file.is_file():
        try:
            for line in env_file.read_text(encoding="utf-8", errors="replace").splitlines():
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                key, _, value = line.partition("=")
                if key.strip() in ("MATHGUIDE_API_KEY", "DEEPSEEK_API_KEY"):
                    value = value.strip().strip('"').strip("'")
                    if value:
                        return value
        except OSError:
            pass
    return ""


@dataclass
class Settings:
    """Every knob the GUI exposes."""

    # --- model / API ------------------------------------------------------
    api_key: str = ""
    base_url: str = DEFAULT_BASE_URL
    model: str = DEFAULT_MODEL
    # Used when the question carries an image (deepseek-chat is text-only).
    vision_model: str = "deepseek-flash"
    image_ocr: bool = True
    temperature: float = 0.3
    max_tokens: int = 8192
    timeout: float = 180.0
    stream: bool = True
    auto_save_problems: bool = True

    # --- knowledge base ---------------------------------------------------
    retrieve_enabled: bool = True
    retrieve_top_k: int = 6
    retrieve_max_chars: int = 4500
    ocr_scanned_pdf: bool = True
    ocr_dpi: int = 150
    ocr_max_pages: int = 0          # 0 = all pages
    chunk_size: int = 600
    chunk_overlap: int = 100

    # --- teaching style ---------------------------------------------------
    difficulty: str = "自动"       # 自动 / 基础 / 进阶 / 竞赛 / 考研
    show_source: bool = True
    font_size: int = 12
    # Typography (empty = auto: serif body, Cambria Math for formulas).
    font_family: str = ""
    math_family: str = ""
    line_spacing: float = 1.6      # 1.0 ~ 2.2 (leading of the transcript)
    chat_sash: int = 0             # saved position of the transcript divider

    # --- updates ----------------------------------------------------------
    auto_check_updates: bool = True
    update_url: str = ""            # empty = DEFAULT_UPDATE_URL
    last_update_check: float = 0.0  # unix timestamp of the last successful check
    skip_version: str = ""          # a version the user dismissed

    # --- window -----------------------------------------------------------
    window_geometry: str = ""
    last_tab: str = "chat"
    last_session_id: int = 0

    def validated(self) -> "Settings":
        self.api_key = (self.api_key or "").strip()
        self.base_url = (self.base_url or DEFAULT_BASE_URL).strip().rstrip("/")
        self.model = (self.model or DEFAULT_MODEL).strip()
        self.vision_model = (self.vision_model or "deepseek-flash").strip()
        try:
            self.temperature = float(self.temperature)
        except (TypeError, ValueError):
            self.temperature = 0.3
        self.temperature = max(0.0, min(self.temperature, 2.0))
        try:
            self.max_tokens = int(self.max_tokens)
        except (TypeError, ValueError):
            self.max_tokens = 8192
        self.max_tokens = max(256, min(self.max_tokens, 32768))
        try:
            self.timeout = float(self.timeout)
        except (TypeError, ValueError):
            self.timeout = 180.0
        self.timeout = max(15.0, min(self.timeout, 900.0))
        try:
            self.retrieve_top_k = int(self.retrieve_top_k)
        except (TypeError, ValueError):
            self.retrieve_top_k = 6
        self.retrieve_top_k = max(1, min(self.retrieve_top_k, 20))
        try:
            self.retrieve_max_chars = int(self.retrieve_max_chars)
        except (TypeError, ValueError):
            self.retrieve_max_chars = 4500
        self.retrieve_max_chars = max(500, min(self.retrieve_max_chars, 20000))
        try:
            self.ocr_dpi = int(self.ocr_dpi)
        except (TypeError, ValueError):
            self.ocr_dpi = 150
        self.ocr_dpi = max(100, min(self.ocr_dpi, 300))
        try:
            self.ocr_max_pages = int(self.ocr_max_pages)
        except (TypeError, ValueError):
            self.ocr_max_pages = 0
        self.ocr_max_pages = max(0, self.ocr_max_pages)
        try:
            self.chunk_size = int(self.chunk_size)
        except (TypeError, ValueError):
            self.chunk_size = 600
        self.chunk_size = max(300, min(self.chunk_size, 3000))
        try:
            self.chunk_overlap = int(self.chunk_overlap)
        except (TypeError, ValueError):
            self.chunk_overlap = 100
        self.chunk_overlap = max(0, min(self.chunk_overlap, self.chunk_size // 2))
        try:
            self.font_size = int(self.font_size)
        except (TypeError, ValueError):
            self.font_size = 12
        self.font_size = max(9, min(self.font_size, 22))
        self.font_family = (self.font_family or "").strip()[:40]
        self.math_family = (self.math_family or "").strip()[:40]
        try:
            self.line_spacing = float(self.line_spacing)
        except (TypeError, ValueError):
            self.line_spacing = 1.6
        self.line_spacing = max(1.0, min(self.line_spacing, 2.2))
        try:
            self.chat_sash = int(self.chat_sash)
        except (TypeError, ValueError):
            self.chat_sash = 0
        self.chat_sash = max(0, min(self.chat_sash, 4000))
        self.update_url = (self.update_url or "").strip()
        if self.update_url and not self.update_url.startswith(("http://", "https://")):
            self.update_url = ""
        try:
            self.last_update_check = float(self.last_update_check or 0.0)
        except (TypeError, ValueError):
            self.last_update_check = 0.0
        self.last_update_check = max(0.0, self.last_update_check)
        self.skip_version = (self.skip_version or "").strip()[:40]
        return self

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "Settings":
        known = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in data.items() if k in known}).validated()


def load_settings() -> Settings:
    path = config_path()
    settings = Settings()
    if path.is_file():
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                settings = Settings.from_dict(data)
        except (OSError, json.JSONDecodeError):
            settings = Settings()
    if not settings.api_key:
        settings.api_key = env_api_key()
    return settings.validated()


def save_settings(settings: Settings) -> None:
    path = config_path()
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(
            json.dumps(settings.to_dict(), ensure_ascii=False, indent=2), encoding="utf-8"
        )
        os.replace(tmp, path)
    except OSError:
        pass


def mask_key(key: str) -> str:
    key = (key or "").strip()
    if len(key) <= 10:
        return "未配置" if not key else "••••"
    return f"{key[:6]}…{key[-4:]}"


def update_manifest_url(settings: "Settings") -> str:
    """Where the updater reads ``latest.json`` from."""
    return (settings.update_url or "").strip() or DEFAULT_UPDATE_URL

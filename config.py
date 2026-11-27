"""Configuration for PhotoCraft Selection & Patch Bridge.

No API keys, no model endpoints, no network services. This tool only talks to
the local PhotoCraft control port. The 64-hex token is shared with the native
launcher through ``config.json``.

Resolution order: config.json, then environment, then defaults.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import threading
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

APP_DIR = Path(__file__).resolve().parent
CONFIG_PATH = APP_DIR / "config.json"
TEMP_DIR = APP_DIR / ".tmp"

TOKEN_RE = re.compile(r"^[0-9a-fA-F]{64}$")
DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8765

FORMATS = ("PNG", "JPG", "WEBP")
FIT_EXACT = "exact"
FIT_ASPECT = "aspect"


def new_control_token() -> str:
    return secrets.token_hex(32)


def is_valid_token(token: str) -> bool:
    return bool(TOKEN_RE.match(token or ""))


def default_save_dir() -> Path:
    """Default patch folder: ~/Pictures/PhotoCraft_Patches (created on use)."""
    path = Path.home() / "Pictures" / "PhotoCraft_Patches"
    try:
        path.mkdir(parents=True, exist_ok=True)
    except OSError:  # pragma: no cover - read-only home
        pass
    return path


def _coerce_bool(value: Any, fallback: bool) -> bool:
    if isinstance(value, bool):
        return value
    if value is None:
        return fallback
    return str(value).strip().lower() in {"1", "true", "yes", "on"}


def _coerce_port(value: Any, fallback: int = DEFAULT_PORT) -> int:
    try:
        port = int(str(value).strip())
    except (TypeError, ValueError):
        return fallback
    return port if 1 <= port <= 65535 else fallback


def _coerce_format(value: Any) -> str:
    text = str(value or "").strip().upper()
    if text == "JPEG":
        text = "JPG"
    return text if text in FORMATS else "PNG"


def _coerce_fit(value: Any) -> str:
    text = str(value or "").strip().lower()
    return text if text in (FIT_EXACT, FIT_ASPECT) else FIT_EXACT


@dataclass
class Config:
    photocraft_host: str = DEFAULT_HOST
    photocraft_port: int = DEFAULT_PORT
    control_token: str = ""

    #: Export / slot behaviour.
    save_dir: str = ""
    auto_save_on_extract: bool = True
    export_format: str = "PNG"
    auto_copy_on_select: bool = False
    create_extracted_layer: bool = True
    replace_extracted_layer: bool = True
    fit_mode: str = FIT_EXACT
    always_on_top: bool = True

    connect_timeout: float = 4.0
    response_timeout: float = 120.0
    temp_dir: str = str(TEMP_DIR)
    config_path: str = ""
    _lock: threading.RLock = field(default_factory=threading.RLock, repr=False, compare=False)

    @classmethod
    def load(cls, config_path: Path | None = None) -> "Config":
        target = Path(config_path or CONFIG_PATH)
        stored: dict[str, Any] = {}
        if target.exists():
            try:
                loaded = json.loads(target.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    stored = loaded
            except (OSError, ValueError):
                stored = {}

        def pick(key: str, env_key: str, default: Any) -> Any:
            if key in stored and stored[key] not in (None, ""):
                return stored[key]
            env_value = os.getenv(env_key)
            if env_value not in (None, ""):
                return env_value
            return default

        token = str(pick("control_token", "PHOTOCRAFT_CONTROL_TOKEN", "")).strip()
        if not is_valid_token(token):
            token = new_control_token()

        cfg = cls(
            photocraft_host=str(pick("photocraft_host", "PHOTOCRAFT_HOST", DEFAULT_HOST)).strip()
            or DEFAULT_HOST,
            photocraft_port=_coerce_port(pick("photocraft_port", "PHOTOCRAFT_PORT", DEFAULT_PORT)),
            control_token=token,
            save_dir=str(pick("save_dir", "PATCH_SAVE_DIR", "") or ""),
            auto_save_on_extract=_coerce_bool(
                pick("auto_save_on_extract", "PATCH_AUTO_SAVE", True), True
            ),
            export_format=_coerce_format(pick("export_format", "PATCH_FORMAT", "PNG")),
            auto_copy_on_select=_coerce_bool(
                pick("auto_copy_on_select", "PATCH_AUTO_COPY", False), False
            ),
            create_extracted_layer=_coerce_bool(
                pick("create_extracted_layer", "PATCH_CREATE_LAYER", True), True
            ),
            replace_extracted_layer=_coerce_bool(
                pick("replace_extracted_layer", "PATCH_REPLACE_LAYER", True), True
            ),
            fit_mode=_coerce_fit(pick("fit_mode", "PATCH_FIT_MODE", FIT_EXACT)),
            always_on_top=_coerce_bool(
                pick("always_on_top", "PHOTOCRAFT_ALWAYS_ON_TOP", True), True
            ),
            connect_timeout=float(pick("connect_timeout", "PHOTOCRAFT_CONNECT_TIMEOUT", 4.0)),
            response_timeout=float(pick("response_timeout", "PHOTOCRAFT_RESPONSE_TIMEOUT", 120.0)),
            temp_dir=str(pick("temp_dir", "PHOTOCRAFT_TEMP_DIR", str(TEMP_DIR))),
            config_path=str(target),
        )
        if not target.exists():
            cfg.save(target)
        return cfg

    def save(self, path: Path | None = None) -> Path:
        target = Path(path or self.config_path or CONFIG_PATH)
        target.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "photocraft_host": self.photocraft_host,
            "photocraft_port": self.photocraft_port,
            "control_token": self.control_token,
            "save_dir": self.save_dir,
            "auto_save_on_extract": self.auto_save_on_extract,
            "export_format": self.export_format,
            "auto_copy_on_select": self.auto_copy_on_select,
            "create_extracted_layer": self.create_extracted_layer,
            "replace_extracted_layer": self.replace_extracted_layer,
            "fit_mode": self.fit_mode,
            "always_on_top": self.always_on_top,
            "connect_timeout": self.connect_timeout,
            "response_timeout": self.response_timeout,
            "temp_dir": self.temp_dir,
        }
        target.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        return target

    def update(self, **changes: Any) -> None:
        with self._lock:
            if "photocraft_port" in changes:
                changes["photocraft_port"] = _coerce_port(
                    changes["photocraft_port"], self.photocraft_port
                )
            if "control_token" in changes:
                token = str(changes["control_token"]).strip()
                if not is_valid_token(token):
                    raise ValueError("Control token must be exactly 64 hex characters.")
                changes["control_token"] = token
            if "export_format" in changes:
                changes["export_format"] = _coerce_format(changes["export_format"])
            if "fit_mode" in changes:
                changes["fit_mode"] = _coerce_fit(changes["fit_mode"])
            for key in (
                "auto_copy_on_select", "create_extracted_layer",
                "replace_extracted_layer", "always_on_top", "auto_save_on_extract",
            ):
                if key in changes:
                    changes[key] = _coerce_bool(changes[key], getattr(self, key))
            for key, value in changes.items():
                if hasattr(self, key) and not key.startswith("_"):
                    setattr(self, key, value)
            self.save()

    @property
    def address(self) -> tuple[str, int]:
        return (self.photocraft_host, self.photocraft_port)

    @property
    def address_label(self) -> str:
        return f"{self.photocraft_host}:{self.photocraft_port}"

    @property
    def output_dir(self) -> Path:
        """The active patch folder, created on demand."""
        path = Path(self.save_dir).expanduser() if self.save_dir else default_save_dir()
        try:
            path.mkdir(parents=True, exist_ok=True)
        except OSError:  # pragma: no cover - read-only location
            pass
        return path

    def work_dir(self) -> Path:
        path = Path(self.temp_dir).expanduser()
        path.mkdir(parents=True, exist_ok=True)
        return path

    def as_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data.pop("_lock", None)
        data.pop("config_path", None)
        return data


_cache: Config | None = None


def get_config(reload: bool = False) -> Config:
    global _cache
    if _cache is None or reload:
        _cache = Config.load()
    return _cache

"""Unified configuration with explicit env, dotenv, JSON and default precedence."""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any, ClassVar
from urllib.parse import urlparse

from pydantic import PrivateAttr
from pydantic_settings import BaseSettings, SettingsConfigDict

from .errors import AppError

ROOT = Path(__file__).resolve().parents[2]


class ConfigError(AppError):
    def __init__(self, variable: str, expectation: str, value: Any = None):
        detail = f"{variable}：应为{expectation}"
        if value is not None:
            detail += f"（当前值：{value}）"
        super().__init__("CONFIG_INVALID", detail)
        self.variable = variable


_DEFAULTS: dict[str, Any] = {
    "VLM_PROVIDER": "deepseek", "VLM_API_KEY": "", "VLM_BASE_URL": "https://api.deepseek.com/v1", "VLM_MODEL": "deepseek-flash",
    "VLM_FALLBACK_PROVIDER": "", "VLM_FALLBACK_API_KEY": "", "VLM_FALLBACK_BASE_URL": "", "VLM_FALLBACK_MODEL": "",
    "VLM_TIMEOUT": 180.0, "VLM_MAX_RETRIES": 3, "VLM_BACKOFF_BASE": 1.0, "VLM_IMAGE_MAX_EDGE": 1536,
    "VLM_IMAGE_QUALITY": 88, "VLM_SUPPORTS_DETAIL": True, "VLM_IMAGE_MAX_IMAGES": 0,
    "VLM_REQUEST_MAX_BYTES": 20 * 1024 * 1024, "VLM_FALLBACK_IMAGE_MAX_EDGE": 1536,
    "VLM_FALLBACK_IMAGE_MAX_IMAGES": 0, "VLM_FALLBACK_SUPPORTS_DETAIL": True,
    "DEEPSEEK_API_KEY": "", "DEEPSEEK_BASE_URL": "https://api.deepseek.com/v1", "DEEPSEEK_MODEL": "deepseek-flash",
    "CPV_OUTPUT_DIR": str(ROOT / "output"), "CPV_JOBS_DIR": str(ROOT / "output" / "_jobs"),
    "CPV_ARCHIVE_DIR": str(ROOT / "output" / "_archive"), "CPV_WORKBENCH_DIR": str(ROOT / "workbench"),
    "CPV_JOB_CONCURRENCY": 2, "CPV_CV_TIMEOUT": 180.0, "CPV_VLM_TIMEOUT": 180.0,
    "CPV_SINGLE_TIMEOUT": 180.0, "CPV_LOG_LEVEL": "INFO", "CPV_LOG_FORMAT": "json", "CPV_CONFIG_FILE": "", "CPV_ENV_FILE": "",
}
_FIELDS = {
    "VLM_PROVIDER": str, "VLM_API_KEY": str, "VLM_BASE_URL": str, "VLM_MODEL": str,
    "VLM_FALLBACK_PROVIDER": str, "VLM_FALLBACK_API_KEY": str, "VLM_FALLBACK_BASE_URL": str, "VLM_FALLBACK_MODEL": str,
    "VLM_TIMEOUT": float, "VLM_MAX_RETRIES": int, "VLM_BACKOFF_BASE": float, "VLM_IMAGE_MAX_EDGE": int,
    "VLM_IMAGE_QUALITY": int, "VLM_SUPPORTS_DETAIL": bool, "VLM_IMAGE_MAX_IMAGES": int, "VLM_REQUEST_MAX_BYTES": int,
    "VLM_FALLBACK_IMAGE_MAX_EDGE": int, "VLM_FALLBACK_IMAGE_MAX_IMAGES": int, "VLM_FALLBACK_SUPPORTS_DETAIL": bool,
    "DEEPSEEK_API_KEY": str, "DEEPSEEK_BASE_URL": str, "DEEPSEEK_MODEL": str,
    "CPV_OUTPUT_DIR": str, "CPV_JOBS_DIR": str, "CPV_ARCHIVE_DIR": str, "CPV_WORKBENCH_DIR": str,
    "CPV_JOB_CONCURRENCY": int, "CPV_CV_TIMEOUT": float, "CPV_VLM_TIMEOUT": float, "CPV_SINGLE_TIMEOUT": float,
    "CPV_LOG_LEVEL": str, "CPV_LOG_FORMAT": str, "CPV_CONFIG_FILE": str, "CPV_ENV_FILE": str,
}


def _dotenv(path: Path) -> dict[str, str]:
    values = {}
    if not path.is_file():
        return values
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        values[key.strip().upper()] = value.strip().strip('"').strip("'")
    return values


def _json(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise ConfigError("CPV_CONFIG_FILE", "可读取的 JSON 文件", path) from error
    if not isinstance(value, dict):
        raise ConfigError("CPV_CONFIG_FILE", "JSON 对象", path)
    return {str(key).upper(): value for key, value in value.items()}


def _as_bool(value: Any, variable: str) -> bool:
    if isinstance(value, bool):
        return value
    if str(value).strip().lower() in {"1", "true", "yes", "on"}:
        return True
    if str(value).strip().lower() in {"0", "false", "no", "off"}:
        return False
    raise ConfigError(variable, "布尔值 true/false", value)


def _convert(name: str, value: Any) -> Any:
    kind = _FIELDS[name]
    if kind is str:
        return str(value).strip()
    if kind is bool:
        return _as_bool(value, name)
    try:
        return kind(value)
    except (TypeError, ValueError) as error:
        raise ConfigError(name, "合法的数值", value) from error


def _valid_url(name: str, value: str, allow_empty: bool = False) -> None:
    if allow_empty and not value:
        return
    parsed = urlparse(value)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ConfigError(name, "带 host 的 http/https URL", value)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(extra="allow", env_prefix="")
    VLM_PROVIDER: str = _DEFAULTS["VLM_PROVIDER"]
    VLM_API_KEY: str = _DEFAULTS["VLM_API_KEY"]
    VLM_BASE_URL: str = _DEFAULTS["VLM_BASE_URL"]
    VLM_MODEL: str = _DEFAULTS["VLM_MODEL"]
    VLM_FALLBACK_PROVIDER: str = _DEFAULTS["VLM_FALLBACK_PROVIDER"]
    VLM_FALLBACK_API_KEY: str = _DEFAULTS["VLM_FALLBACK_API_KEY"]
    VLM_FALLBACK_BASE_URL: str = _DEFAULTS["VLM_FALLBACK_BASE_URL"]
    VLM_FALLBACK_MODEL: str = _DEFAULTS["VLM_FALLBACK_MODEL"]
    VLM_TIMEOUT: float = _DEFAULTS["VLM_TIMEOUT"]
    VLM_MAX_RETRIES: int = _DEFAULTS["VLM_MAX_RETRIES"]
    VLM_BACKOFF_BASE: float = _DEFAULTS["VLM_BACKOFF_BASE"]
    VLM_IMAGE_MAX_EDGE: int = _DEFAULTS["VLM_IMAGE_MAX_EDGE"]
    VLM_IMAGE_QUALITY: int = _DEFAULTS["VLM_IMAGE_QUALITY"]
    VLM_SUPPORTS_DETAIL: bool = _DEFAULTS["VLM_SUPPORTS_DETAIL"]
    VLM_IMAGE_MAX_IMAGES: int = _DEFAULTS["VLM_IMAGE_MAX_IMAGES"]
    VLM_REQUEST_MAX_BYTES: int = _DEFAULTS["VLM_REQUEST_MAX_BYTES"]
    VLM_FALLBACK_IMAGE_MAX_EDGE: int = _DEFAULTS["VLM_FALLBACK_IMAGE_MAX_EDGE"]
    VLM_FALLBACK_IMAGE_MAX_IMAGES: int = _DEFAULTS["VLM_FALLBACK_IMAGE_MAX_IMAGES"]
    VLM_FALLBACK_SUPPORTS_DETAIL: bool = _DEFAULTS["VLM_FALLBACK_SUPPORTS_DETAIL"]
    DEEPSEEK_API_KEY: str = ""
    DEEPSEEK_BASE_URL: str = _DEFAULTS["DEEPSEEK_BASE_URL"]
    DEEPSEEK_MODEL: str = _DEFAULTS["DEEPSEEK_MODEL"]
    CPV_OUTPUT_DIR: str = _DEFAULTS["CPV_OUTPUT_DIR"]
    CPV_JOBS_DIR: str = _DEFAULTS["CPV_JOBS_DIR"]
    CPV_ARCHIVE_DIR: str = _DEFAULTS["CPV_ARCHIVE_DIR"]
    CPV_WORKBENCH_DIR: str = _DEFAULTS["CPV_WORKBENCH_DIR"]
    CPV_JOB_CONCURRENCY: int = _DEFAULTS["CPV_JOB_CONCURRENCY"]
    CPV_CV_TIMEOUT: float = _DEFAULTS["CPV_CV_TIMEOUT"]
    CPV_VLM_TIMEOUT: float = _DEFAULTS["CPV_VLM_TIMEOUT"]
    CPV_SINGLE_TIMEOUT: float = _DEFAULTS["CPV_SINGLE_TIMEOUT"]
    CPV_LOG_LEVEL: str = _DEFAULTS["CPV_LOG_LEVEL"]
    CPV_LOG_FORMAT: str = _DEFAULTS["CPV_LOG_FORMAT"]
    CPV_CONFIG_FILE: str = ""
    CPV_ENV_FILE: str = ""
    _raw_values: dict[str, Any] = PrivateAttr(default_factory=dict)
    _provided_keys: set[str] = PrivateAttr(default_factory=set)

    def __init__(self, **overrides: Any):
        env_file_setting = os.environ.get("CPV_ENV_FILE")
        dotenv_path = Path(env_file_setting) if env_file_setting else (ROOT / ".env" if env_file_setting is None else None)
        dotenv = _dotenv(dotenv_path) if dotenv_path else {}
        config_name = os.environ.get("CPV_CONFIG_FILE") or dotenv.get("CPV_CONFIG_FILE") or str(ROOT / "cpv.json")
        json_values = _json(Path(config_name)) if config_name else {}
        merged = dict(_DEFAULTS)
        merged.update(json_values)
        merged.update(dotenv)
        env_values = {key: value for key, value in os.environ.items()
                      if key.upper() in _FIELDS or re.match(r"^[A-Z][A-Z0-9_]+_(API_KEY|BASE_URL|MODEL)$", key.upper())}
        merged.update(env_values)
        merged.update({key.upper(): value for key, value in overrides.items()})
        converted = {name: _convert(name, merged.get(name, default)) for name, default in _DEFAULTS.items()}
        converted["CPV_CONFIG_FILE"] = str(config_name if (os.environ.get("CPV_CONFIG_FILE") or dotenv.get("CPV_CONFIG_FILE")) else "")
        converted["CPV_ENV_FILE"] = str(env_file_setting or "")
        super().__init__(**converted)
        self._raw_values = merged
        self._provided_keys = set(json_values) | set(dotenv) | {key.upper() for key in env_values} | {key.upper() for key in overrides}
        self._validate()

    def _validate(self) -> None:
        if self.VLM_TIMEOUT <= 0:
            raise ConfigError("VLM_TIMEOUT", "大于 0", self.VLM_TIMEOUT)
        if self.VLM_MAX_RETRIES < 0:
            raise ConfigError("VLM_MAX_RETRIES", "0 到 3 的整数", self.VLM_MAX_RETRIES)
        self.VLM_MAX_RETRIES = min(3, self.VLM_MAX_RETRIES)
        if self.VLM_BACKOFF_BASE < 0:
            raise ConfigError("VLM_BACKOFF_BASE", "大于等于 0", self.VLM_BACKOFF_BASE)
        for name in ("VLM_IMAGE_MAX_EDGE", "VLM_FALLBACK_IMAGE_MAX_EDGE"):
            if getattr(self, name) < 1:
                raise ConfigError(name, "大于等于 1", getattr(self, name))
        if not 20 <= self.VLM_IMAGE_QUALITY <= 100:
            raise ConfigError("VLM_IMAGE_QUALITY", "20 到 100", self.VLM_IMAGE_QUALITY)
        for name in ("VLM_IMAGE_MAX_IMAGES", "VLM_FALLBACK_IMAGE_MAX_IMAGES"):
            if getattr(self, name) < 0:
                raise ConfigError(name, "大于等于 0", getattr(self, name))
        if self.VLM_REQUEST_MAX_BYTES < 1024:
            raise ConfigError("VLM_REQUEST_MAX_BYTES", "大于等于 1024", self.VLM_REQUEST_MAX_BYTES)
        if self.CPV_JOB_CONCURRENCY < 1:
            raise ConfigError("CPV_JOB_CONCURRENCY", "大于等于 1", self.CPV_JOB_CONCURRENCY)
        for name in ("CPV_CV_TIMEOUT", "CPV_VLM_TIMEOUT", "CPV_SINGLE_TIMEOUT"):
            if getattr(self, name) <= 0:
                raise ConfigError(name, "大于 0", getattr(self, name))
        _valid_url("VLM_BASE_URL", self.VLM_BASE_URL)
        _valid_url("VLM_FALLBACK_BASE_URL", self.VLM_FALLBACK_BASE_URL, allow_empty=True)
        if self.CPV_LOG_LEVEL.upper() not in {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}:
            raise ConfigError("CPV_LOG_LEVEL", "DEBUG/INFO/WARNING/ERROR/CRITICAL", self.CPV_LOG_LEVEL)

    def value(self, name: str, default: Any = "") -> Any:
        key = name.upper()
        if key in _FIELDS:
            return getattr(self, key)
        return self._raw_values.get(key, default)

    def is_explicit(self, name: str) -> bool:
        return name.upper() in self._provided_keys

    def public_status(self) -> dict[str, Any]:
        provider = self.VLM_PROVIDER or "deepseek"
        prefix = provider.upper().replace("-", "_")
        provider_value = lambda suffix: str(self.value(f"{prefix}_{suffix}", "") or "").strip()
        api_key = (self.VLM_API_KEY if self.is_explicit("VLM_API_KEY") else provider_value("API_KEY")) or self.DEEPSEEK_API_KEY
        base_url = (self.VLM_BASE_URL if self.is_explicit("VLM_BASE_URL") else provider_value("BASE_URL")) or self.DEEPSEEK_BASE_URL
        model = (self.VLM_MODEL if self.is_explicit("VLM_MODEL") else provider_value("MODEL")) or self.DEEPSEEK_MODEL
        fallback_provider = self.VLM_FALLBACK_PROVIDER.strip()
        fallback_prefix = fallback_provider.upper().replace("-", "_")
        fallback_value = lambda suffix: str(self.value(f"{fallback_prefix}_{suffix}", "") or "").strip()
        fallback_key = self.VLM_FALLBACK_API_KEY or fallback_value("API_KEY")
        fallback_uses_primary = False
        if not fallback_key and fallback_provider and fallback_provider == provider and api_key:
            fallback_key = api_key
            fallback_uses_primary = True
        fallback_base = self.VLM_FALLBACK_BASE_URL or fallback_value("BASE_URL")
        fallback_model = self.VLM_FALLBACK_MODEL or fallback_value("MODEL")
        return {"provider": provider, "model": model, "base_url": base_url,
                "fallback_provider": fallback_provider, "fallback_model": fallback_model,
                "fallback_base_url": fallback_base, "api_key_configured": bool(api_key),
                "fallback_api_key_configured": bool(fallback_key),
                "fallback_uses_primary_key": fallback_uses_primary,
                "job_concurrency": self.CPV_JOB_CONCURRENCY, "log_level": self.CPV_LOG_LEVEL}


_SETTINGS: Settings | None = None


def get_settings(reload: bool = False) -> Settings:
    global _SETTINGS
    if reload or _SETTINGS is None:
        _SETTINGS = Settings()
    return _SETTINGS


def clear_settings_cache() -> None:
    global _SETTINGS
    _SETTINGS = None

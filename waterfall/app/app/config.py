from __future__ import annotations
from collections.abc import Mapping
from typing import Any
import os
_DEV_SECRET_KEY = "dev-only-change-me"

def _normalize_database_url(raw_url: str) -> str:
    if raw_url.startswith("postgres://"):
        return raw_url.replace("postgres://", "postgresql://", 1)
    return raw_url


def _env_bool(name: str, default: bool) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


class Config:

    SECRET_KEY = os.environ.get("SECRET_KEY") or _DEV_SECRET_KEY
    SQLALCHEMY_DATABASE_URI = _normalize_database_url(
        os.environ.get("DATABASE_URL", "sqlite:///local_dev.db")
    )
    SQLALCHEMY_TRACK_MODIFICATIONS = False
    SQLALCHEMY_ENGINE_OPTIONS = {
        "pool_pre_ping": True,
    }
    # CSRF 與 Session Cookie 設定（對齊 SDS 4.1、6）
    WTF_CSRF_ENABLED = True
    AUTH_COOKIE_NAME = os.environ.get("AUTH_COOKIE_NAME", "waterfall_auth")
    
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = "Lax"
    SESSION_COOKIE_SECURE = _env_bool(
        "SESSION_COOKIE_SECURE",
        default=bool(os.environ.get("VERCEL")),
    )
    SESSION_TTL_HOURS = int(os.environ.get("SESSION_TTL_HOURS", "12"))

    # Mock Mail 模擬開關
    MOCK_MAIL_FORCE_FAIL = _env_bool("MOCK_MAIL_FORCE_FAIL", default=False)

def validate_runtime_config(config: Mapping[str, Any]) -> None:
    """正式環境（Vercel／production）必須提供獨立 SECRET_KEY，禁止沿用預設值。"""
    if config.get("TESTING"):
        return
    env_name = (os.environ.get("APP_ENV") or os.environ.get("FLASK_ENV") or "").strip().lower()
    is_production = bool(os.environ.get("VERCEL")) or env_name == "production"
    secret_key = str(config.get("SECRET_KEY") or "").strip()
    if is_production and (not secret_key or secret_key == _DEV_SECRET_KEY):
        raise RuntimeError("正式環境（Vercel／production）必須設定獨立的 SECRET_KEY 環境變數。")
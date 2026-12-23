from __future__ import annotations

import os
import secrets
from datetime import timedelta


def _normalize_database_url(raw_url: str | None) -> str:
    if not raw_url:
        # 僅供未設定資料庫時的本地預設；正式部署必須由環境變數注入 Neon 連線字串
        return "sqlite:///local_dev.db"
    if raw_url.startswith("postgres://"):
        return raw_url.replace("postgres://", "postgresql+psycopg://", 1)
    if raw_url.startswith("postgresql://") and "+psycopg" not in raw_url:
        return raw_url.replace("postgresql://", "postgresql+psycopg://", 1)
    return raw_url


def _resolve_secret_key() -> str:
    key = os.environ.get("SECRET_KEY")
    if key:
        return key
    if os.environ.get("VERCEL") or os.environ.get("FLASK_ENV") == "production":
        raise RuntimeError("SECRET_KEY environment variable is required in production.")
    # 本地未設定時臨時產生，不將預設密鑰寫死於 repo
    return secrets.token_hex(32)


class Config:
    SECRET_KEY = _resolve_secret_key()
    SQLALCHEMY_DATABASE_URI = _normalize_database_url(os.environ.get("DATABASE_URL"))
    SQLALCHEMY_TRACK_MODIFICATIONS = False
    SQLALCHEMY_ENGINE_OPTIONS = {
        "pool_pre_ping": True,
    }

    # Session Cookie 基本安全設定（配合 DB 端 UserSession 撤銷）
    SESSION_COOKIE_HTTPONLY = True
    SESSION_COOKIE_SAMESITE = "Lax"
    SESSION_COOKIE_SECURE = bool(os.environ.get("VERCEL"))
    PERMANENT_SESSION_LIFETIME = timedelta(days=1)

    WTF_CSRF_ENABLED = True
    MOCK_MAIL_FORCE_FAIL = os.environ.get("MOCK_MAIL_FORCE_FAIL", "false").lower() == "true"
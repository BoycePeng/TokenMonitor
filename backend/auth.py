"""Authentication via real platform browser login for TokenMonitor."""

from __future__ import annotations

import os
import secrets
from datetime import datetime, timedelta, timezone

import jwt

# ---- JWT Config ----

JWT_SECRET = os.getenv("TM_JWT_SECRET", "")
JWT_ALGORITHM = "HS256"
JWT_EXPIRE_HOURS = int(os.getenv("TM_JWT_EXPIRE_HOURS", "720"))  # 30 days default

# Auto-generate a persistent secret
if not JWT_SECRET:
    _secret_file = os.path.normpath(
        os.path.join(os.path.dirname(__file__), "..", "..", "data", ".jwt_secret")
    )
    if os.path.exists(_secret_file):
        with open(_secret_file, "r", encoding="utf-8") as f:
            JWT_SECRET = f.read().strip()
    if not JWT_SECRET:
        JWT_SECRET = secrets.token_urlsafe(32)
        os.makedirs(os.path.dirname(_secret_file), exist_ok=True)
        with open(_secret_file, "w", encoding="utf-8") as f:
            f.write(JWT_SECRET)
        # Restrict file permissions to owner-only (readable/writable by current user only)
        os.chmod(_secret_file, 0o600)

# ---- Provider registry ----
# Each provider maps to: login_url, profile_dir name, target_url after login

PROVIDERS: dict[str, dict] = {
    "codebuddy": {
        "name": "CodeBuddy 企业版",
        "login_url": "https://www.codebuddy.cn/admin/usage/subscription",
        "profile_dir": "codebuddy_enterprise",
        "target_url": "https://www.codebuddy.cn/admin/usage/subscription",
        "login_patterns": [
            r"login",
            r"signin",
            r"/auth",
        ],
        "allowed_domains": [
            r"codebuddy\.cn",
        ],
        "session_config": {
            "heartbeat_interval": 30,
            "max_recovery_attempts": 3,
        },
    },
    "glm": {
        "name": "GLM Coding Plan",
        "login_url": "https://open.bigmodel.cn",
        "profile_dir": "glm_coding_plan",
        "target_url": "https://open.bigmodel.cn",
        "login_patterns": [
            r"login",
            r"signin",
            r"/auth/login",
        ],
        "allowed_domains": [
            r"bigmodel\.cn",
        ],
        "session_config": {
            "heartbeat_interval": 30,
            "max_recovery_attempts": 3,
        },
    },
    "bailian": {
        "name": "阿里云百炼",
        "login_url": "https://bailian.console.aliyun.com/cn-beijing?tab=plan#/efm/subscription/coding-plan",
        "profile_dir": "aliyun_bailian",
        "target_url": "https://bailian.console.aliyun.com/cn-beijing?tab=plan#/efm/subscription/coding-plan",
        "login_patterns": [
            r"login\.htm",
            r"signin",
            r"passport",
            r"account\.aliyun",
            r"oauth\.aliyun",
        ],
        "allowed_domains": [
            r"bailian\.console\.aliyun",
            r"console\.aliyun",
        ],
        "session_config": {
            "heartbeat_interval": 30,
            "max_recovery_attempts": 3,
        },
    },
}


def create_token(provider: str) -> str:
    payload = {
        "sub": provider,
        "provider": provider,
        "exp": datetime.now(timezone.utc) + timedelta(hours=JWT_EXPIRE_HOURS),
        "iat": datetime.now(timezone.utc),
    }
    return jwt.encode(payload, JWT_SECRET, algorithm=JWT_ALGORITHM)


def verify_token(token: str) -> dict | None:
    try:
        payload = jwt.decode(token, JWT_SECRET, algorithms=[JWT_ALGORITHM])
        return payload
    except (jwt.ExpiredSignatureError, jwt.InvalidTokenError):
        return None


def get_provider_config(provider: str) -> dict | None:
    return PROVIDERS.get(provider)

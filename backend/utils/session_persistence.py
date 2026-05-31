"""会话状态持久化管理 — 跨重启保持登录态。

三层持久化策略:
1. Playwright 持久化上下文 (已有) — 自动保存 Cookie/localStorage
2. Cookie JSON 备份 (已有 cookie_manager) — 用于 HTTP 直接采集
3. 会话快照 (新增) — 保存完整的会话元数据用于恢复
"""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

from backend.config import STORAGE_DIR
from backend.utils.logger import get_logger

logger = get_logger(__name__)

SESSION_STORE = STORAGE_DIR / "sessions"
SESSION_STORE.mkdir(parents=True, exist_ok=True)


def save_session_snapshot(
    provider: str,
    *,
    cookies: list[dict] | None = None,
    local_storage: dict[str, str] | None = None,
    session_storage: dict[str, str] | None = None,
    current_url: str = "",
    capture_progress: dict[str, Any] | None = None,
) -> Path:
    """保存完整的会话快照到磁盘。"""
    snapshot = {
        "provider": provider,
        "saved_at": time.time(),
        "current_url": current_url,
        "cookies": cookies or [],
        "local_storage": local_storage or {},
        "session_storage": session_storage or {},
        "capture_progress": capture_progress or {},
    }
    path = SESSION_STORE / f"{provider}_session.json"
    path.write_text(
        json.dumps(snapshot, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    logger.info(
        "会话快照已保存: provider=%s, cookies=%d, url=%s",
        provider, len(cookies or []), current_url,
    )
    return path


def load_session_snapshot(provider: str) -> dict[str, Any]:
    """加载会话快照。"""
    path = SESSION_STORE / f"{provider}_session.json"
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        age = time.time() - data.get("saved_at", 0)
        if age > 86400 * 7:  # 超过 7 天视为过期
            logger.warning("会话快照已过期 (%.0f 小时前)", age / 3600)
            return {}
        return data
    except Exception:
        return {}


def is_session_fresh(provider: str, max_age_hours: int = 24) -> bool:
    """检查会话快照是否新鲜。"""
    snapshot = load_session_snapshot(provider)
    if not snapshot:
        return False
    age_hours = (time.time() - snapshot.get("saved_at", 0)) / 3600
    return age_hours <= max_age_hours


def save_capture_checkpoint(
    provider: str,
    raw_data: dict[str, Any],
    captured_endpoints: set[str],
    target_endpoints: set[str],
) -> None:
    """保存采集进度检查点（用于断点恢复）。"""
    snapshot = load_session_snapshot(provider)
    snapshot["capture_progress"] = {
        "raw_data": raw_data,
        "captured_endpoints": list(captured_endpoints),
        "target_endpoints": list(target_endpoints),
        "checkpoint_at": time.time(),
    }
    path = SESSION_STORE / f"{provider}_session.json"
    path.write_text(
        json.dumps(snapshot, ensure_ascii=False, indent=2, default=str),
        encoding="utf-8",
    )


def load_capture_checkpoint(provider: str) -> dict[str, Any]:
    """加载采集进度检查点。"""
    snapshot = load_session_snapshot(provider)
    return snapshot.get("capture_progress", {})

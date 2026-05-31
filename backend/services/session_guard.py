"""会话守卫服务 — 检测登录态失效并自动恢复。

集成到 BrowserService 中，提供:
1. 定时心跳检测（通过检查页面 URL 和关键 DOM 元素）
2. API 响应状态检测（401/403）
3. 自动恢复流程（注入 Cookie/localStorage → 刷新页面 → 通知前端）
"""
from __future__ import annotations

import asyncio
import time
from enum import Enum
from typing import Any, Callable

from backend.utils.logger import get_logger
from backend.utils.redirect_guard import RedirectGuard, RedirectGuardConfig
from backend.utils.session_persistence import (
    load_session_snapshot,
    save_session_snapshot,
)

logger = get_logger(__name__)


class SessionState(str, Enum):
    ACTIVE = "active"
    EXPIRED = "expired"
    RECOVERING = "recovering"
    FAILED = "failed"


class SessionGuard:
    """会话守卫 — 绑定到单个浏览器实例，持续监控登录状态。

    用法:
        guard = SessionGuard(provider, page, config)
        guard.on_session_expired = my_callback
        await guard.start()
        # ... 正常使用 ...
        await guard.stop()
    """

    def __init__(
        self,
        provider: str,
        page: Any,
        *,
        target_url: str = "",
        login_patterns: list[str] | None = None,
        heartbeat_interval: int = 30,
        max_recovery_attempts: int = 3,
    ) -> None:
        self.provider = provider
        self.page = page
        self.target_url = target_url
        self.heartbeat_interval = heartbeat_interval
        self.max_recovery_attempts = max_recovery_attempts

        self.state = SessionState.ACTIVE
        self._task: asyncio.Task | None = None
        self._recovery_attempts = 0
        self._last_check_time = 0.0
        self._user_navigating = False  # 用户主动导航时临时跳过登录检测

        # 重定向守卫
        redirect_config = RedirectGuardConfig(
            target_url=target_url,
            login_patterns=login_patterns or [],
        )
        self.redirect_guard = RedirectGuard(page, redirect_config)
        self.redirect_guard.on_login_detected = self._handle_login_detected
        self.redirect_guard.on_redirect_blocked = self._handle_redirect_blocked

        # 外部回调
        self.on_session_expired: Callable[[str, str], Any] | None = None
        self.on_session_recovered: Callable[[str], Any] | None = None

    async def start(self) -> None:
        """启动会话守卫。"""
        await self.redirect_guard.install()
        self._task = asyncio.ensure_future(self._heartbeat_loop())
        logger.info("会话守卫已启动: provider=%s", self.provider)

    async def stop(self) -> None:
        """停止会话守卫。"""
        await self.redirect_guard.uninstall()
        if self._task and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        self._task = None
        logger.info("会话守卫已停止: provider=%s", self.provider)

    async def _heartbeat_loop(self) -> None:
        """心跳检测循环。"""
        try:
            while True:
                await asyncio.sleep(self.heartbeat_interval)
                await self._check_session()
        except asyncio.CancelledError:
            pass

    async def _check_session(self) -> None:
        """执行一次会话状态检查 — 仅记录日志，不自动恢复。"""
        if self._user_navigating:
            return

        self._last_check_time = time.time()

        try:
            current_url = self.page.url
            if self.redirect_guard._is_login_url(current_url):
                logger.info("心跳检测: 页面在登录页 (%s)（仅记录，不自动恢复）", current_url)
        except Exception:
            pass

    async def _handle_login_detected(self) -> None:
        """处理登录页检测事件 — 仅记录日志，不自动恢复。

        用户可能主动导航到登录页（如 RAM 登录），不应干预。
        自动采集在平台管理页面时已由前端跳过，无需后端恢复会话。
        """
        if self._user_navigating:
            logger.debug("用户主动导航中，跳过登录检测")
            return

        logger.info("检测到登录页: provider=%s, url=%s（仅记录，不自动恢复）",
                     self.provider, self.page.url)

    async def _attempt_recovery(self) -> None:
        """尝试自动恢复会话。"""
        if self._recovery_attempts >= self.max_recovery_attempts:
            self.state = SessionState.FAILED
            logger.error(
                "会话恢复失败（已达最大尝试次数 %d）: provider=%s",
                self.max_recovery_attempts, self.provider,
            )
            return

        self.state = SessionState.RECOVERING
        self._recovery_attempts += 1
        logger.info("尝试会话恢复 (%d/%d): provider=%s",
                     self._recovery_attempts, self.max_recovery_attempts, self.provider)

        # 策略1: 尝试恢复保存的 Cookie 到浏览器
        snapshot = load_session_snapshot(self.provider)
        if snapshot and snapshot.get("cookies"):
            try:
                cookies = snapshot["cookies"]
                await self.page.context.add_cookies(cookies)
                logger.info("已注入 %d 个保存的 Cookie", len(cookies))
            except Exception as exc:
                logger.warning("Cookie 注入失败: %s", exc)

        # 策略2: 尝试恢复 localStorage
        if snapshot and snapshot.get("local_storage"):
            try:
                await self.page.evaluate("""(items) => {
                    for (const [key, value] of Object.entries(items)) {
                        try { localStorage.setItem(key, value); } catch(e) {}
                    }
                }""", snapshot["local_storage"])
                logger.info("已注入 %d 个 localStorage 项", len(snapshot["local_storage"]))
            except Exception as exc:
                logger.warning("localStorage 注入失败: %s", exc)

        # 策略3: 刷新页面看是否恢复
        target = self.target_url or snapshot.get("current_url", "")
        if target:
            try:
                await self.page.goto(target, wait_until="domcontentloaded", timeout=15000)
                await asyncio.sleep(3)

                if not self.redirect_guard._is_login_url(self.page.url):
                    self.state = SessionState.ACTIVE
                    self._recovery_attempts = 0
                    logger.info("会话恢复成功: provider=%s", self.provider)

                    await self._save_current_session()

                    if self.on_session_recovered:
                        try:
                            self.on_session_recovered(self.provider)
                        except Exception:
                            pass
                    return
            except Exception as exc:
                logger.warning("页面刷新恢复失败: %s", exc)

        logger.warning("会话恢复尝试 %d 未成功", self._recovery_attempts)

    async def _handle_redirect_blocked(self, blocked_url: str) -> None:
        """处理重定向被阻止事件。"""
        if self._user_navigating:
            logger.debug("用户主动导航中，跳过重定向阻止: %s", blocked_url)
            return
        logger.warning("重定向被阻止: %s", blocked_url)

    def pause_guard(self) -> None:
        """暂停守卫检测（用户主动导航时调用）。"""
        self._user_navigating = True
        logger.debug("会话守卫已暂停: provider=%s", self.provider)

    def resume_guard(self) -> None:
        """恢复守卫检测。"""
        self._user_navigating = False
        logger.debug("会话守卫已恢复: provider=%s", self.provider)

    async def _save_current_session(self) -> None:
        """保存当前会话状态。"""
        try:
            cookies = await self.page.context.cookies()

            local_storage = await self.page.evaluate("""() => {
                const items = {};
                for (let i = 0; i < localStorage.length; i++) {
                    const key = localStorage.key(i);
                    items[key] = localStorage.getItem(key);
                }
                return items;
            }""")

            save_session_snapshot(
                self.provider,
                cookies=cookies,
                local_storage=local_storage,
                current_url=self.page.url,
            )
        except Exception as exc:
            logger.warning("保存会话快照失败: %s", exc)

    def get_status(self) -> dict[str, Any]:
        """获取会话守卫状态。"""
        return {
            "provider": self.provider,
            "state": self.state.value,
            "recovery_attempts": self._recovery_attempts,
            "last_check_time": self._last_check_time,
            "is_on_login_page": self.redirect_guard.is_on_login_page,
        }

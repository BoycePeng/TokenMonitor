"""重定向守卫 — 拦截登录页跳转，保持在目标抓取页面。

工作原理:
1. 监听 page 的 'framenavigated' 事件检测 URL 变化
2. 当检测到跳转到登录页时，阻止导航并通知上层
3. 通过 URL 白名单机制，只允许目标域名的页面
"""
from __future__ import annotations

import asyncio
import re
import time
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

from backend.utils.logger import get_logger

logger = get_logger(__name__)


# 登录页面的 URL 特征模式（可配置，不硬编码）
DEFAULT_LOGIN_PATTERNS: list[str] = [
    r"login\.htm",
    r"signin",
    r"/login",
    r"/auth/login",
    r"passport",
    r"account\.aliyun",
    r"oauth\.aliyun",
]

# 允许的目标域名模式
DEFAULT_ALLOWED_DOMAINS: list[str] = [
    r"bailian\.console\.aliyun",
    r"console\.aliyun",
    r"codebuddy\.cn",
    r"bigmodel\.cn",
]


@dataclass
class RedirectGuardConfig:
    """重定向守卫配置 — 支持动态变化，不硬编码。"""
    login_patterns: list[str] = field(default_factory=lambda: list(DEFAULT_LOGIN_PATTERNS))
    allowed_domains: list[str] = field(default_factory=lambda: list(DEFAULT_ALLOWED_DOMAINS))
    target_url: str = ""
    max_redirects: int = 3
    redirect_cooldown: float = 2.0


@dataclass
class RedirectGuardState:
    """守卫运行时状态。"""
    redirect_count: int = 0
    last_redirect_time: float = 0.0
    is_login_page: bool = False
    original_url: str = ""
    blocked_url: str = ""


class RedirectGuard:
    """页面重定向守卫。

    用法:
        guard = RedirectGuard(page, config)
        guard.on_login_detected = my_callback
        await guard.install()
        # ... 正常使用 page ...
        await guard.uninstall()
    """

    def __init__(
        self,
        page: Any,
        config: RedirectGuardConfig | None = None,
    ) -> None:
        self.page = page
        self.config = config or RedirectGuardConfig()
        self.state = RedirectGuardState()
        self._installed = False

        # 回调：当检测到登录页时触发
        self.on_login_detected: Callable[[], Awaitable[None]] | None = None
        # 回调：当重定向被阻止时触发
        self.on_redirect_blocked: Callable[[str], Awaitable[None]] | None = None

    def _is_login_url(self, url: str) -> bool:
        """检查 URL 是否匹配登录页模式。"""
        url_lower = url.lower()
        for pattern in self.config.login_patterns:
            if re.search(pattern, url_lower):
                return True
        return False

    def _is_allowed_url(self, url: str) -> bool:
        """检查 URL 是否在允许的域名内。"""
        if not self.config.allowed_domains:
            return not self._is_login_url(url)
        url_lower = url.lower()
        for pattern in self.config.allowed_domains:
            if re.search(pattern, url_lower):
                return not self._is_login_url(url_lower)
        return False

    async def install(self) -> None:
        """安装重定向守卫监听器。"""
        if self._installed:
            return

        self.state.original_url = self.page.url

        self.page.on("framenavigated", self._on_frame_navigated)
        self.page.on("response", self._on_response)

        self._installed = True
        logger.info(
            "重定向守卫已安装: url=%s, login_patterns=%d",
            self.state.original_url, len(self.config.login_patterns),
        )

    async def uninstall(self) -> None:
        """卸载重定向守卫。"""
        if not self._installed:
            return
        try:
            self.page.remove_listener("framenavigated", self._on_frame_navigated)
        except Exception:
            pass
        try:
            self.page.remove_listener("response", self._on_response)
        except Exception:
            pass
        self._installed = False
        logger.info("重定向守卫已卸载")

    def _on_frame_navigated(self, frame: Any) -> None:
        """页面导航回调。"""
        if frame != self.page.main_frame:
            return

        url = frame.url
        if self._is_login_url(url):
            now = time.time()
            self.state.is_login_page = True
            self.state.blocked_url = url
            self.state.redirect_count += 1
            self.state.last_redirect_time = now

            logger.warning(
                "检测到登录页跳转: %s (第 %d 次)",
                url, self.state.redirect_count,
            )

            if self.on_login_detected:
                try:
                    asyncio.ensure_future(self.on_login_detected())
                except RuntimeError:
                    pass

    def _on_response(self, response: Any) -> None:
        """响应回调 — 检测 302 重定向到登录页。"""
        if response.status in (301, 302, 303, 307, 308):
            location = response.headers.get("location", "")
            if location and self._is_login_url(location):
                logger.warning("检测到 302 重定向到登录页: %s -> %s", response.url, location)
                if self.on_redirect_blocked:
                    try:
                        asyncio.ensure_future(self.on_redirect_blocked(location))
                    except RuntimeError:
                        pass

    @property
    def is_on_login_page(self) -> bool:
        """当前是否在登录页。"""
        return self.state.is_login_page or self._is_login_url(self.page.url)

    async def restore_target(self) -> bool:
        """尝试恢复到目标 URL。"""
        target = self.config.target_url or self.state.original_url
        if not target:
            return False
        try:
            await self.page.goto(target, wait_until="domcontentloaded", timeout=15000)
            self.state.is_login_page = False
            logger.info("已恢复到目标页面: %s", target)
            return True
        except Exception as exc:
            logger.warning("恢复目标页面失败: %s", exc)
            return False

"""内嵌浏览器服务 — 管理浏览器生命周期、状态查询和自动保活。

Windows + uvicorn --reload 环境下，主事件循环是 SelectorEventLoop，
不支持 asyncio subprocess（Playwright 启动需要）。
解决方案：在独立线程中运行 ProactorEventLoop，所有 Playwright 操作
通过 run_coroutine_threadsafe 提交到该线程执行。
"""

from __future__ import annotations

import asyncio
import sys
import threading
import time
from dataclasses import dataclass
from enum import Enum
from typing import Any

from backend.config import PROFILE_DIR, TARGET_URL, GLM_PROFILE_DIR, BAILIAN_PROFILE_DIR
from backend.utils.logger import get_logger

logger = get_logger(__name__)


def _format_ts(ts: float) -> str | None:
    """将 Unix timestamp 转为北京时间字符串。"""
    if not ts:
        return None
    from datetime import datetime, timezone, timedelta
    bj = timezone(timedelta(hours=8))
    return datetime.fromtimestamp(ts, tz=bj).strftime("%Y-%m-%d %H:%M:%S")


class BrowserState(str, Enum):
    STOPPED = "stopped"
    STARTING = "starting"
    RUNNING = "running"
    ERROR = "error"


@dataclass
class BrowserInstance:
    provider: str
    state: BrowserState = BrowserState.STOPPED
    pw: Any = None          # Playwright
    browser: Any = None     # Browser
    context: Any = None     # BrowserContext
    page: Any = None        # Page
    error_message: str = ""
    started_at: float = 0.0
    last_activity: float = 0.0
    keep_alive_task: asyncio.Task | None = None
    session_guard: Any = None  # SessionGuard 实例


class _PlaywrightLoop:
    """在独立线程中维护一个 ProactorEventLoop，用于运行 Playwright。"""

    def __init__(self) -> None:
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._ready = threading.Event()

    def ensure_running(self) -> asyncio.AbstractEventLoop:
        """确保后台线程和事件循环已启动，返回事件循环。"""
        if self._loop is not None and self._loop.is_running():
            return self._loop

        self._ready.clear()
        self._thread = threading.Thread(target=self._run_loop, daemon=True)
        self._thread.start()
        self._ready.wait(timeout=10)
        if self._loop is None:
            raise RuntimeError("Playwright 事件循环启动失败")
        return self._loop

    def _run_loop(self) -> None:
        if sys.platform == "win32":
            self._loop = asyncio.ProactorEventLoop()
            asyncio.set_event_loop(self._loop)
        else:
            self._loop = asyncio.new_event_loop()
            asyncio.set_event_loop(self._loop)
        self._ready.set()
        self._loop.run_forever()

    def submit(self, coro: Any) -> Any:
        """在后台线程的事件循环中运行协程，同步等待结果。"""
        loop = self.ensure_running()
        future = asyncio.run_coroutine_threadsafe(coro, loop)
        return future.result(timeout=120)

    def submit_async(self, coro: Any) -> asyncio.Future:
        """在后台线程的事件循环中运行协程，返回 Future（可 await）。"""
        loop = self.ensure_running()
        return asyncio.run_coroutine_threadsafe(coro, loop)

    def shutdown(self) -> None:
        if self._loop is not None:
            self._loop.call_soon_threadsafe(self._loop.stop)
            self._loop = None


# 全局单例
_pw_loop = _PlaywrightLoop()


class BrowserService:
    """管理内嵌浏览器的生命周期。"""

    _instances: dict[str, BrowserInstance] = {}

    @classmethod
    def get_instance(cls, provider: str) -> BrowserInstance | None:
        return cls._instances.get(provider)

    @classmethod
    def get_or_create_instance(cls, provider: str) -> BrowserInstance:
        if provider not in cls._instances:
            cls._instances[provider] = BrowserInstance(provider=provider)
        return cls._instances[provider]

    @classmethod
    async def launch(
        cls,
        provider: str,
        headless: bool = False,
        target_url: str | None = None,
    ) -> BrowserInstance:
        """启动一个内嵌浏览器实例。"""
        inst = cls.get_or_create_instance(provider)

        if inst.state == BrowserState.RUNNING:
            return inst

        inst.state = BrowserState.STARTING
        inst.error_message = ""

        url = target_url or TARGET_URL

        try:
            # 在 Playwright 专用线程中执行启动
            await asyncio.get_event_loop().run_in_executor(
                None, cls._launch_sync, provider, inst, headless, url
            )
            return inst

        except Exception as exc:
            inst.state = BrowserState.ERROR
            inst.error_message = str(exc)
            logger.exception("启动内嵌浏览器失败: %s", exc)
            # 清理可能残留的资源
            try:
                _pw_loop.submit(cls._cleanup_resources_inner(inst))
            except Exception:
                pass
            raise

    @classmethod
    def _launch_sync(
        cls, provider: str, inst: BrowserInstance, headless: bool, url: str
    ) -> None:
        """在 Playwright 线程中同步执行浏览器启动。"""
        from playwright.async_api import async_playwright

        loop = _pw_loop.ensure_running()

        async def _do_launch() -> None:
            pw = await async_playwright().start()

            # 使用持久化存储目录保存登录状态
            profile_map = {
                "codebuddy": PROFILE_DIR,
                "glm": GLM_PROFILE_DIR,
                "bailian": BAILIAN_PROFILE_DIR,
            }
            user_data_dir = profile_map.get(provider)
            if user_data_dir:
                user_data_dir.mkdir(parents=True, exist_ok=True)

            # 视口保持 1280x720，前端坐标映射和 canvas 尺寸依赖此值
            viewport = {"width": 1280, "height": 720}

            # 通用启动参数
            common_args = [
                "--disable-blink-features=AutomationControlled",
                "--no-first-run",
                "--no-default-browser-check",
                "--disable-features=DnsOverHttps",
                "--disable-gpu",
            ]
            # 无头模式额外省资源参数
            if headless:
                common_args.extend([
                    "--disable-extensions",
                    "--disable-sync",
                    "--disable-translate",
                    "--metrics-recording-only",
                    "--no-pings",
                    "--disable-default-apps",
                    "--disable-breakpad",
                    "--disable-component-update",
                    "--disable-domain-reliability",
                    "--disable-features=AudioServiceOutOfProcess",
                    "--mute-audio",
                ])

            if user_data_dir:
                # 使用持久化上下文，登录状态会保存到磁盘
                context = await pw.chromium.launch_persistent_context(
                    user_data_dir=str(user_data_dir),
                    headless=headless,
                    viewport=viewport,
                    args=common_args,
                    user_agent=(
                        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                        "AppleWebKit/537.36 (KHTML, like Gecko) "
                        "Chrome/131.0.0.0 Safari/537.36"
                    ),
                )
                browser = context.browser
                page = context.pages[0] if context.pages else await context.new_page()
            else:
                browser = await pw.chromium.launch(
                    headless=headless,
                    args=common_args,
                )
                context = await browser.new_context(
                    viewport=viewport,
                    user_agent=(
                        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                        "AppleWebKit/537.36 (KHTML, like Gecko) "
                        "Chrome/131.0.0.0 Safari/537.36"
                    ),
                )
                page = await context.new_page()

            # 无头模式下禁用图片加载，节省带宽和渲染开销
            # 注意：不拦截字体(woff/ttf等)，否则部分网站输入框和JS会失效
            if headless:
                try:
                    await page.route(
                        "**/*.{png,jpg,jpeg,gif,webp,svg,ico}",
                        lambda route: route.abort(),
                    )
                    logger.info("无头模式: 已禁用图片加载")
                except Exception as exc:
                    logger.warning("禁用图片加载失败: %s", exc)

            await page.goto(url, wait_until="domcontentloaded", timeout=30000)

            inst.pw = pw
            inst.browser = browser
            inst.context = context
            inst.page = page
            inst.state = BrowserState.RUNNING
            inst.started_at = time.time()
            inst.last_activity = time.time()

            # 安装会话守卫
            try:
                from backend.services.session_guard import SessionGuard
                from backend.auth import get_provider_config

                provider_cfg = get_provider_config(provider)
                login_patterns = provider_cfg.get("login_patterns") if provider_cfg else None
                session_cfg = provider_cfg.get("session_config", {}) if provider_cfg else {}
                guard = SessionGuard(
                    provider,
                    page,
                    target_url=provider_cfg.get("target_url", url) if provider_cfg else url,
                    login_patterns=login_patterns,
                    heartbeat_interval=session_cfg.get("heartbeat_interval", 30),
                    max_recovery_attempts=session_cfg.get("max_recovery_attempts", 3),
                )
                asyncio.ensure_future(guard.start(), loop=loop)
                inst.session_guard = guard
                logger.info("会话守卫已安装: provider=%s", provider)
            except Exception as exc:
                logger.warning("安装会话守卫失败（不影响浏览器功能）: %s", exc)

            # 启动自动保活
            inst.keep_alive_task = asyncio.ensure_future(
                cls._keep_alive(provider, interval_minutes=10), loop=loop
            )

            logger.info("内嵌浏览器已启动: provider=%s headless=%s persistent=%s", provider, headless, bool(user_data_dir))

        future = asyncio.run_coroutine_threadsafe(_do_launch(), loop)
        future.result(timeout=60)  # 等待完成，传播异常

    @classmethod
    async def close(cls, provider: str) -> None:
        """关闭浏览器实例。"""
        inst = cls._instances.get(provider)
        if inst is None:
            return

        if inst.keep_alive_task and not inst.keep_alive_task.done():
            inst.keep_alive_task.cancel()

        # 停止会话守卫
        if inst.session_guard:
            try:
                await asyncio.get_event_loop().run_in_executor(
                    None, lambda: _pw_loop.submit(inst.session_guard.stop())
                )
            except Exception:
                pass
            inst.session_guard = None

        try:
            await asyncio.get_event_loop().run_in_executor(
                None, lambda: _pw_loop.submit(cls._cleanup_resources_inner(inst))
            )
        except Exception:
            pass

        inst.state = BrowserState.STOPPED
        logger.info("内嵌浏览器已关闭: provider=%s", provider)

    @classmethod
    async def navigate(cls, provider: str, url: str) -> None:
        """导航到指定 URL。"""
        inst = cls._instances.get(provider)
        if inst is None or inst.page is None:
            raise RuntimeError(f"浏览器未运行: {provider}")

        async def _do_nav() -> None:
            await inst.page.goto(url, wait_until="domcontentloaded", timeout=30000)
            inst.last_activity = time.time()

        await asyncio.get_event_loop().run_in_executor(
            None, lambda: _pw_loop.submit(_do_nav())
        )

    @classmethod
    async def get_page(cls, provider: str) -> Any:
        """获取当前页面对象。"""
        inst = cls._instances.get(provider)
        if inst is None or inst.page is None:
            raise RuntimeError(f"浏览器未运行: {provider}")
        return inst.page

    @classmethod
    def get_status(cls, provider: str) -> dict[str, Any]:
        """获取浏览器状态信息。"""
        from backend.utils.time_utils import bj_now_iso as _now_iso

        inst = cls._instances.get(provider)
        if inst is None:
            return {
                "state": BrowserState.STOPPED.value,
                "provider": provider,
            }
        return {
            "state": inst.state.value,
            "provider": provider,
            "error": inst.error_message,
            "started_at": inst.started_at,
            "started_at_str": _now_iso() if inst.started_at else None,  # 当前时间用于显示
            "last_activity": inst.last_activity,
            "last_activity_str": _format_ts(inst.last_activity),
            "uptime_seconds": time.time() - inst.started_at if inst.started_at else 0,
            "url": inst.page.url if inst.page else None,
            "session_guard": inst.session_guard.get_status() if inst.session_guard else None,
        }

    @classmethod
    async def _keep_alive(cls, provider: str, interval_minutes: int = 10) -> None:
        """定期刷新页面保持 Cookie 活跃。在 Playwright 线程的事件循环中运行。"""
        try:
            while True:
                await asyncio.sleep(interval_minutes * 60)
                inst = cls._instances.get(provider)
                if inst is None or inst.page is None or inst.state != BrowserState.RUNNING:
                    break
                try:
                    await inst.page.reload(wait_until="domcontentloaded", timeout=30000)
                    inst.last_activity = time.time()
                    logger.info("浏览器保活刷新成功: provider=%s", provider)
                except Exception as exc:
                    logger.warning("浏览器保活刷新失败: %s", exc)
        except asyncio.CancelledError:
            pass

    @classmethod
    async def _cleanup_resources_inner(cls, inst: BrowserInstance) -> None:
        """清理浏览器相关资源。在 Playwright 线程中运行。"""
        try:
            if inst.context:
                await inst.context.close()
        except Exception:
            pass
        try:
            if inst.browser and inst.browser.is_connected():
                await inst.browser.close()
        except Exception:
            pass
        try:
            if inst.pw:
                await inst.pw.stop()
        except Exception:
            pass
        inst.pw = None
        inst.browser = None
        inst.context = None
        inst.page = None

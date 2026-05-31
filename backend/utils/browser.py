"""系统浏览器启动与 Playwright CDP 连接封装。"""

from __future__ import annotations

import asyncio
import random
import subprocess
from pathlib import Path
from typing import Any
from urllib.error import URLError
from urllib.request import urlopen

from playwright.async_api import Browser, BrowserContext, Playwright, async_playwright

DEBUG_PORT = 9222
CDP_URL = f"http://127.0.0.1:{DEBUG_PORT}"

BROWSER_CANDIDATES = (
    Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe"),
    Path(r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe"),
    Path(r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"),
    Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"),
)


class BrowserProfileInUseError(RuntimeError):
    """浏览器 Profile 正在被其他进程占用。"""


class BrowserNotReadyError(RuntimeError):
    """系统浏览器调试端口不可用。"""


def find_system_browser() -> Path:
    for browser_path in BROWSER_CANDIDATES:
        if browser_path.exists():
            return browser_path
    raise FileNotFoundError("未找到 Chrome 或 Edge，请先安装其中一个浏览器")


def is_cdp_ready() -> bool:
    try:
        with urlopen(f"{CDP_URL}/json/version", timeout=1) as response:
            return response.status == 200
    except (OSError, URLError):
        return False


def launch_system_browser(user_data_dir: Path, target_url: str) -> subprocess.Popen[Any]:
    browser_path = find_system_browser()
    user_data_dir.mkdir(parents=True, exist_ok=True)
    command = [
        str(browser_path),
        f"--user-data-dir={user_data_dir}",
        f"--remote-debugging-port={DEBUG_PORT}",
        "--new-window",
        target_url,
    ]
    return subprocess.Popen(command)


async def connect_to_system_browser(
    user_data_dir: Path,
    target_url: str,
    launch_if_needed: bool = True,
) -> tuple[BrowserContext, Browser, Playwright]:
    if not is_cdp_ready():
        if not launch_if_needed:
            raise BrowserNotReadyError(
                "未检测到可连接的浏览器。请先运行登录脚本，并保持该浏览器窗口打开。"
            )
        launch_system_browser(user_data_dir, target_url)
        for _ in range(30):
            if is_cdp_ready():
                break
            await asyncio.sleep(0.5)

    if not is_cdp_ready():
        raise BrowserNotReadyError(
            "系统浏览器调试端口不可用。请关闭旧窗口后重新运行登录脚本。"
        )

    pw = await async_playwright().start()
    try:
        browser = await pw.chromium.connect_over_cdp(CDP_URL)
    except Exception as exc:
        await pw.stop()
        raise BrowserNotReadyError(f"连接系统浏览器失败: {exc}") from exc

    if not browser.contexts:
        await browser.close()
        await pw.stop()
        raise BrowserNotReadyError("未找到可用浏览器上下文，请关闭旧窗口后重新运行登录脚本。")

    return browser.contexts[0], browser, pw


async def random_delay(min_sec: float = 0.5, max_sec: float = 2.0) -> None:
    await asyncio.sleep(random.uniform(min_sec, max_sec))

"""阿里云百炼控制台登录脚本。

启动系统浏览器打开百炼控制台，用户手动完成阿里云账号登录。
登录态保存到专用 Profile，供后续接口发现和采集使用。
"""
from __future__ import annotations

from backend.config import BAILIAN_PROFILE_DIR, BAILIAN_TARGET_URL, ensure_directories
from backend.utils.browser import DEBUG_PORT, launch_system_browser
from backend.utils.logger import get_logger

logger = get_logger(__name__)

BAILIAN_LOGIN_URL = "https://bailian.console.aliyun.com/cn-beijing?tab=plan#/efm/subscription/coding-plan"


def login_bailian() -> None:
    ensure_directories()
    process = launch_system_browser(BAILIAN_PROFILE_DIR, BAILIAN_LOGIN_URL)

    logger.info("已启动系统浏览器，Profile: %s", BAILIAN_PROFILE_DIR)
    print("=" * 60)
    print("已使用系统 Chrome/Edge 打开阿里云百炼控制台。")
    print(f"本窗口启用了调试端口 {DEBUG_PORT}，后续接口发现会连接这个已登录窗口。")
    print()
    print("请在浏览器中完成以下操作：")
    print("  1. 使用阿里云账号登录（扫码或账号密码）")
    print("  2. 确认能看到 Coding Plan 或 Token Plan 页面内容")
    print("  3. 确认页面数据加载完毕（能看到额度/用量信息）")
    print()
    print("完成后回到此窗口按 Enter。")
    print("=" * 60)
    input()

    if process.poll() is None:
        print("登录态已保存。请保持这个浏览器窗口打开。")
        print("接下来在另一个 cmd 窗口运行接口发现：")
        print("  python -m backend.discovery.discover_bailian")
    logger.info("登录态 Profile 已保存: %s", BAILIAN_PROFILE_DIR)


if __name__ == "__main__":
    login_bailian()

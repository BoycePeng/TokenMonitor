from __future__ import annotations

from backend.config import PROFILE_DIR, TARGET_URL, ensure_directories
from backend.utils.browser import DEBUG_PORT, launch_system_browser
from backend.utils.logger import get_logger

logger = get_logger(__name__)


def login_codebuddy() -> None:
    ensure_directories()
    process = launch_system_browser(PROFILE_DIR, TARGET_URL)

    logger.info("已启动系统浏览器，Profile: %s", PROFILE_DIR)
    print("已使用系统 Chrome/Edge 打开 CodeBuddy 企业用量页面。")
    print(f"本窗口启用了调试端口 {DEBUG_PORT}，后续接口发现会连接这个已登录窗口。")
    print("请在浏览器中手动完成企业管理员登录、验证码或 MFA。")
    print("确认进入企业用量页面后，回到此窗口按 Enter。")
    input()

    if process.poll() is None:
        print("登录态已保存。请先保持这个浏览器窗口打开，然后在另一个 cmd 运行接口发现。")
    logger.info("登录态 Profile 已保存: %s", PROFILE_DIR)


if __name__ == "__main__":
    login_codebuddy()

from __future__ import annotations

import asyncio

from backend.config import PLATFORM_ALIYUN_BAILIAN, PLATFORM_CODEBUDDY_ENTERPRISE, PLATFORM_GLM_CODING_PLAN, ensure_directories
from backend.connectors.codebuddy_enterprise_connector import CodeBuddyEnterpriseConnector
from backend.connectors.bailian_connector import BailianConnector
from backend.connectors.glm_connector import GLMCodingPlanConnector
from backend.database.db import init_db, save_bailian_snapshot, save_capture_log, save_glm_snapshots_batch, save_snapshot
from backend.http_capture import http_capture
from backend.services.browser_service import BrowserService, BrowserState, BrowserInstance
from backend.status import CaptureStatus
from backend.utils.cookie_manager import has_valid_cookies
from backend.utils.logger import get_logger
from backend.utils.session_persistence import (
    save_capture_checkpoint,
    load_capture_checkpoint,
    save_session_snapshot,
)

logger = get_logger(__name__)


async def capture_once() -> CaptureStatus:
    ensure_directories()
    init_db()

    # 策略: 有 Cookie 时优先 HTTP 采集（快速、无需浏览器）
    #       HTTP 失败或无 Cookie 时回退到 CDP 采集（需要浏览器打开）
    #       如果内嵌浏览器正在运行，优先使用内嵌浏览器采集
    provider = "codebuddy"

    # 检查内嵌浏览器是否可用
    embedded_inst = BrowserService.get_instance(provider)
    if embedded_inst and embedded_inst.state == BrowserState.RUNNING and embedded_inst.page:
        logger.info("检测到内嵌浏览器实例，直接使用内嵌浏览器采集...")
        try:
            result = await _capture_with_embedded_browser(provider, embedded_inst)
            if result["status"] == CaptureStatus.SUCCESS:
                return result["status"]
            logger.warning("内嵌浏览器采集未成功: %s, 回退到 HTTP/CDP", result["message"])
        except Exception as exc:
            logger.exception("内嵌浏览器采集异常，回退到 HTTP/CDP")

    if has_valid_cookies(provider):
        logger.info("检测到已保存的 Cookie，尝试 HTTP 直接采集...")
        try:
            result = await http_capture(provider)
            status = result["status"]
            message = result["message"]
            data = result.get("data")

            if status == CaptureStatus.SUCCESS and data is not None:
                snapshot_id = save_snapshot(data)
                save_capture_log(PLATFORM_CODEBUDDY_ENTERPRISE, status.value, f"[HTTP] {message}, snapshot_id={snapshot_id}")
                logger.info("HTTP 采集成功: snapshot_id=%s", snapshot_id)
                return status

            if status == CaptureStatus.LOGIN_REQUIRED:
                logger.warning("HTTP 采集: Cookie 已过期，回退到 CDP 采集")
                # 继续往下走 CDP 兜底
            else:
                save_capture_log(PLATFORM_CODEBUDDY_ENTERPRISE, status.value, f"[HTTP] {message}")
                logger.warning("HTTP 采集未成功: %s %s", status.value, message)
                # 非 LOGIN_REQUIRED 也尝试 CDP 兜底
        except Exception as exc:
            logger.exception("HTTP 采集异常，回退到 CDP")

    # CDP 兜底（需要浏览器保持打开）
    logger.info("使用 CDP 浏览器采集...")
    connector = CodeBuddyEnterpriseConnector()

    try:
        result = await connector.capture()
        status = result["status"]
        message = result["message"]
        data = result.get("data")

        if status == CaptureStatus.SUCCESS and data is not None:
            snapshot_id = save_snapshot(data)
            save_capture_log(PLATFORM_CODEBUDDY_ENTERPRISE, status.value, f"[CDP] {message}, snapshot_id={snapshot_id}")
            logger.info("CDP 采集成功: snapshot_id=%s", snapshot_id)
            return status

        save_capture_log(PLATFORM_CODEBUDDY_ENTERPRISE, status.value, f"[CDP] {message}")
        logger.warning("CDP 采集未成功: %s %s", status.value, message)
        return status
    except Exception as exc:
        logger.exception("CDP 采集异常")
        save_capture_log(PLATFORM_CODEBUDDY_ENTERPRISE, CaptureStatus.UNKNOWN_ERROR.value, str(exc))
        return CaptureStatus.UNKNOWN_ERROR


async def _capture_with_embedded_browser(
    provider: str,
    inst: BrowserInstance,
) -> dict:
    """使用内嵌浏览器实例进行采集。

    Playwright 运行在专用线程的事件循环中，所有 page 操作必须通过
    _pw_loop.submit 提交到该线程执行，否则会报跨事件循环错误。
    """
    from backend.parsers.codebuddy_parser import parse_codebuddy_raw
    from backend.services.browser_service import _pw_loop
    import json
    from backend.config import CODEBUDDY_CONFIG, TARGET_URL

    config_path = CODEBUDDY_CONFIG
    if not config_path.exists():
        return {"status": CaptureStatus.CONFIG_MISSING, "message": f"配置文件不存在: {config_path}", "data": None}

    config = json.loads(config_path.read_text(encoding="utf-8"))

    # 在 Playwright 线程中执行整个采集流程
    async def _do_capture() -> dict:
        page = inst.page
        if page is None:
            return {"status": CaptureStatus.LOGIN_REQUIRED, "message": "页面不可用", "data": None}

        # 关闭上下文中的多余页面
        context = inst.context
        if context:
            all_pages = context.pages
            if len(all_pages) > 1:
                logger.info("Codebuddy 浏览器发现 %d 个页面，关闭多余页面", len(all_pages))
                for extra_page in all_pages[1:]:
                    try:
                        await extra_page.close()
                    except Exception:
                        pass

        raw_data: dict = {}
        error_status = None
        error_message = ""

        def match_endpoint_type(url: str) -> str | None:
            endpoints = config.get("endpoints", {})
            lower_url = url.lower()
            for endpoint_type, endpoint_config in endpoints.items():
                pattern = str(endpoint_config.get("pattern", "")).lower()
                if pattern and pattern in lower_url:
                    return endpoint_type
            return None

        async def handle_response(response) -> None:
            nonlocal error_status, error_message
            try:
                endpoint_type = match_endpoint_type(response.url)
                if endpoint_type is None:
                    return
                if response.status in (401, 403):
                    error_status = CaptureStatus.LOGIN_REQUIRED
                    error_message = f"接口返回 {response.status}: {response.url}"
                    return
                content_type = response.headers.get("content-type", "").lower()
                if "json" not in content_type:
                    return
                raw_data[endpoint_type] = await response.json()
                logger.info("内嵌浏览器捕获接口: %s -> %s", endpoint_type, response.url)
            except Exception as exc:
                logger.debug("内嵌浏览器接口解析失败: %s", exc)

        # 绑定到所有页面
        bound_pages = []
        if context:
            for p in context.pages:
                p.on("response", handle_response)
                bound_pages.append(p)

        def on_new_page(new_page):
            new_page.on("response", handle_response)
            bound_pages.append(new_page)

        if context:
            context.on("page", on_new_page)

        try:
            await page.goto(TARGET_URL, wait_until="domcontentloaded", timeout=30000)

            # 等待数据采集：快速轮询，捕获到核心数据即继续
            elapsed = 0
            core_endpoints = {"usage_overview"}  # 核心配额数据
            while elapsed < 10:
                await asyncio.sleep(1)
                elapsed += 1
                captured = set(raw_data.keys())
                # 核心数据已采集到，立即继续
                if core_endpoints.issubset(captured):
                    logger.debug("Codebuddy 核心数据已就绪 (%ss): %s", elapsed, sorted(captured))
                    break
                # 所有接口都采集到，也继续
                expected = set(config.get("endpoints", {}).keys())
                if expected and expected.issubset(captured):
                    logger.debug("Codebuddy 所有接口已就绪 (%ss): %s", elapsed, sorted(captured))
                    break
        finally:
            for p in bound_pages:
                try:
                    p.remove_listener("response", handle_response)
                except Exception:
                    pass
            if context:
                try:
                    context.remove_listener("page", on_new_page)
                except Exception:
                    pass

        if error_status:
            return {"status": error_status, "message": error_message, "data": None}
        if not raw_data:
            return {"status": CaptureStatus.ENDPOINT_NOT_FOUND, "message": "未捕获到任何接口", "data": None}

        parsed = parse_codebuddy_raw(raw_data, config)
        core_values = (parsed.get("total_quota"), parsed.get("used_quota"), parsed.get("remaining_quota"))
        if all(v is None for v in core_values):
            return {"status": CaptureStatus.PARSER_FAILED, "message": "配额关键字段全部为空", "data": parsed}

        snapshot_id = save_snapshot(parsed)
        save_capture_log(
            PLATFORM_CODEBUDDY_ENTERPRISE,
            CaptureStatus.SUCCESS.value,
            f"[Embedded] 采集成功, snapshot_id={snapshot_id}",
        )
        return {"status": CaptureStatus.SUCCESS, "message": f"内嵌浏览器采集成功, snapshot_id={snapshot_id}", "data": parsed}

    # 通过 run_in_executor 调用 _pw_loop.submit，后者会同步等待结果
    loop = asyncio.get_event_loop()
    return await loop.run_in_executor(None, lambda: _pw_loop.submit(_do_capture()))


if __name__ == "__main__":
    final_status = asyncio.run(capture_once())
    print(final_status.value)


async def capture_glm_once() -> CaptureStatus:
    """GLM Coding Plan 并发采集入口。"""
    ensure_directories()
    init_db()

    connector = GLMCodingPlanConnector()

    try:
        result = await connector.capture()
        status = result["status"]
        message = result["message"]
        data = result.get("data")

        if status == CaptureStatus.SUCCESS and data is not None:
            # data 是多账号结果的列表
            snapshot_ids = save_glm_snapshots_batch(data)
            save_capture_log(
                PLATFORM_GLM_CODING_PLAN,
                status.value,
                f"[HTTP] {message}, snapshot_ids={snapshot_ids}",
            )
            logger.info("GLM 采集成功: snapshot_ids=%s", snapshot_ids)
            return status

        save_capture_log(PLATFORM_GLM_CODING_PLAN, status.value, message)
        logger.warning("GLM 采集未成功: %s %s", status.value, message)
        return status
    except Exception as exc:
        logger.exception("GLM 采集异常")
        save_capture_log(PLATFORM_GLM_CODING_PLAN, CaptureStatus.UNKNOWN_ERROR.value, str(exc))
        return CaptureStatus.UNKNOWN_ERROR


async def capture_bailian_once() -> CaptureStatus:
    """阿里云百炼采集入口。优先使用内嵌浏览器，回退到 CDP 系统浏览器。"""
    ensure_directories()
    init_db()

    provider = "bailian"

    # 1. 检查内嵌浏览器是否可用
    embedded_inst = BrowserService.get_instance(provider)
    if embedded_inst and embedded_inst.state == BrowserState.RUNNING and embedded_inst.page:
        logger.info("检测到百炼内嵌浏览器实例，直接使用内嵌浏览器采集...")
        try:
            result = await _capture_bailian_with_embedded_browser(provider, embedded_inst)
            if result["status"] == CaptureStatus.SUCCESS:
                return result["status"]
            logger.warning("百炼内嵌浏览器采集未成功: %s, 回退到 CDP", result["message"])
        except Exception as exc:
            logger.exception("百炼内嵌浏览器采集异常，回退到 CDP")

    # 2. 回退到 CDP 系统浏览器采集
    logger.info("使用 CDP 系统浏览器采集百炼...")
    connector = BailianConnector()

    try:
        result = await connector.capture()
        status = result["status"]
        message = result["message"]
        data = result.get("data")

        if status == CaptureStatus.SUCCESS and data is not None:
            snapshot_id = save_bailian_snapshot(data)
            save_capture_log(
                PLATFORM_ALIYUN_BAILIAN,
                status.value,
                f"[CDP] {message}, snapshot_id={snapshot_id}",
            )
            logger.info("百炼采集成功: snapshot_id=%s", snapshot_id)
            return status

        save_capture_log(PLATFORM_ALIYUN_BAILIAN, status.value, f"[CDP] {message}")
        logger.warning("百炼采集未成功: %s %s", status.value, message)
        return status
    except Exception as exc:
        logger.exception("百炼采集异常")
        save_capture_log(PLATFORM_ALIYUN_BAILIAN, CaptureStatus.UNKNOWN_ERROR.value, str(exc))
        return CaptureStatus.UNKNOWN_ERROR


async def _capture_bailian_with_embedded_browser(
    provider: str,
    inst: BrowserInstance,
) -> dict:
    """使用内嵌浏览器实例进行百炼采集。"""
    from backend.parsers.bailian_parser import parse_bailian_raw
    from backend.services.browser_service import _pw_loop
    import json
    from backend.config import BAILIAN_CONFIG, BAILIAN_TARGET_URL

    config_path = BAILIAN_CONFIG
    if not config_path.exists():
        return {"status": CaptureStatus.CONFIG_MISSING, "message": f"配置文件不存在: {config_path}", "data": None}

    config = json.loads(config_path.read_text(encoding="utf-8"))

    async def _do_capture() -> dict:
        page = inst.page
        if page is None:
            return {"status": CaptureStatus.LOGIN_REQUIRED, "message": "页面不可用", "data": None}

        # 关闭上下文中的多余页面，只保留主页面
        context = inst.context
        if context:
            all_pages = context.pages
            if len(all_pages) > 1:
                logger.info("百炼浏览器发现 %d 个页面，关闭多余页面", len(all_pages))
                for extra_page in all_pages[1:]:
                    try:
                        await extra_page.close()
                    except Exception:
                        pass

        # === 断点恢复：加载之前的采集进度 ===
        checkpoint = load_capture_checkpoint(provider)
        raw_data: dict = checkpoint.get("raw_data", {})
        already_captured = set(checkpoint.get("captured_endpoints", []))

        if already_captured:
            logger.info("从断点恢复: 已有 %d 个接口数据: %s",
                        len(already_captured), sorted(already_captured))

        error_status = None
        error_message = ""

        def match_endpoint_type(url: str) -> str | None:
            endpoints = config.get("endpoints", {})
            lower_url = url.lower()
            for endpoint_type, endpoint_config in endpoints.items():
                pattern = str(endpoint_config.get("pattern", "")).lower()
                if pattern and pattern in lower_url:
                    return endpoint_type
            return None

        async def handle_response(response) -> None:
            nonlocal error_status, error_message
            try:
                endpoint_type = match_endpoint_type(response.url)
                if endpoint_type is None:
                    return
                if response.status in (401, 403):
                    error_status = CaptureStatus.LOGIN_REQUIRED
                    error_message = f"接口返回 {response.status}: {response.url}"
                    return
                content_type = response.headers.get("content-type", "").lower()
                if "json" not in content_type:
                    return
                body = await response.json()
                # GetSubscriptionSummary 可能多次调用
                if endpoint_type == "token_plan_summary":
                    if "token_plan_summary" not in raw_data:
                        raw_data["token_plan_summary"] = []
                    raw_data["token_plan_summary"].append(body)
                    logger.info("内嵌浏览器捕获 Token Plan [%d]: %s", len(raw_data["token_plan_summary"]), response.url)
                else:
                    raw_data[endpoint_type] = body
                    logger.info("内嵌浏览器捕获接口: %s -> %s", endpoint_type, response.url)
            except Exception as exc:
                logger.debug("内嵌浏览器接口解析失败: %s", exc)

        # 将 handle_response 绑定到上下文中所有页面
        bound_pages = []
        if context:
            for p in context.pages:
                p.on("response", handle_response)
                bound_pages.append(p)
            logger.info("百炼采集: 已绑定 response 监听到 %d 个页面", len(bound_pages))

        # 监听新页面创建，自动绑定
        def on_new_page(new_page):
            new_page.on("response", handle_response)
            bound_pages.append(new_page)
            logger.info("百炼采集: 新页面创建，已绑定 response 监听, URL=%s", new_page.url)

        if context:
            context.on("page", on_new_page)

        try:
            # === 导航前保存会话快照 ===
            try:
                cookies = await page.context.cookies()
                local_storage = await page.evaluate("""() => {
                    const items = {};
                    for (let i = 0; i < localStorage.length; i++) {
                        const key = localStorage.key(i);
                        items[key] = localStorage.getItem(key);
                    }
                    return items;
                }""")
                save_session_snapshot(
                    provider,
                    cookies=cookies,
                    local_storage=local_storage,
                    current_url=page.url,
                )
            except Exception:
                pass

            navigate_urls = config.get("navigate_urls", [BAILIAN_TARGET_URL])
            required = {"seat_subscription", "token_plan_summary", "auto_renewal"}
            # coding_plan_apikeys 是页面加载信号，coding_plan_info 是配额数据（可选）

            # 第一步：导航到 token-plan，等待 TP 必需接口
            tp_url = navigate_urls[0]
            try:
                await page.goto(tp_url, wait_until="domcontentloaded", timeout=30000)
                logger.info("内嵌浏览器已导航到: %s", tp_url)
            except Exception as exc:
                logger.warning("内嵌浏览器导航失败: %s - %s", tp_url, exc)

            # 等待 TP 必需接口，最多 15 秒
            wait_time = 0
            while wait_time < 15:
                await asyncio.sleep(3)
                wait_time += 3
                captured_keys = set(raw_data.keys())
                logger.debug("百炼内嵌采集 [TP] %ss/15s, 已捕获: %s", wait_time, sorted(captured_keys))
                # 定期保存检查点
                save_capture_checkpoint(provider, raw_data, captured_keys, required)
                if required.issubset(captured_keys):
                    break

            # 第二步：导航到 coding-plan 页面获取 CP 数据
            captured_keys = set(raw_data.keys())
            cp_optional = {"coding_plan_info"}
            cp_signal = {"coding_plan_apikeys"}  # coding-plan 页面加载信号
            if not cp_optional.issubset(captured_keys) and len(navigate_urls) > 1:
                cp_url = None
                for u in navigate_urls:
                    if "coding-plan" in u.lower():
                        cp_url = u
                        break
                if cp_url:
                    logger.info("尝试导航到 coding-plan 页面...")
                    try:
                        await page.goto(cp_url, wait_until="domcontentloaded", timeout=30000)
                        logger.info("内嵌浏览器已导航到: %s", cp_url)
                    except Exception as exc:
                        logger.warning("导航到 coding-plan 失败: %s", exc)
                    # 等 CP 接口，最多 10 秒
                    cp_wait = 0
                    while cp_wait < 10:
                        await asyncio.sleep(2)
                        cp_wait += 2
                        captured_keys = set(raw_data.keys())
                        logger.debug("百炼内嵌采集 [CP] %ss/10s, 已捕获: %s", cp_wait, sorted(captured_keys))
                        save_capture_checkpoint(provider, raw_data, captured_keys, required | cp_optional)
                        if cp_optional.issubset(captured_keys):
                            break

                    # SPA 缓存兜底：如果只捕获到 apikeys 信号但没有配额接口，强制刷新页面
                    captured_keys = set(raw_data.keys())
                    if cp_signal.issubset(captured_keys) and not cp_optional.issubset(captured_keys):
                        logger.info("CP 页面已加载但配额接口未触发，尝试刷新页面...")
                        try:
                            await page.reload(wait_until="domcontentloaded", timeout=30000)
                        except Exception as exc:
                            logger.warning("CP 页面刷新失败: %s", exc)
                        # 刷新后再等 10 秒
                        reload_wait = 0
                        while reload_wait < 10:
                            await asyncio.sleep(2)
                            reload_wait += 2
                            captured_keys = set(raw_data.keys())
                            logger.debug("百炼内嵌采集 [CP-Reload] %ss/10s, 已捕获: %s", reload_wait, sorted(captured_keys))
                            save_capture_checkpoint(provider, raw_data, captured_keys, required | cp_optional)
                            if cp_optional.issubset(captured_keys):
                                break

            # 检查登录状态（仅在未捕获到任何数据时检查）
            if not raw_data:
                current_url = page.url.lower()
                if "signin" in current_url or "login.htm" in current_url:
                    return {"status": CaptureStatus.LOGIN_REQUIRED, "message": "页面跳转到登录页，请先登录", "data": None}
        finally:
            # 清理所有绑定的 response 监听
            for p in bound_pages:
                try:
                    p.remove_listener("response", handle_response)
                except Exception:
                    pass
            if context:
                try:
                    context.remove_listener("page", on_new_page)
                except Exception:
                    pass

        if error_status:
            return {"status": error_status, "message": error_message, "data": None}
        if not raw_data:
            return {"status": CaptureStatus.ENDPOINT_NOT_FOUND, "message": "未捕获到任何已确认接口", "data": None}

        parsed = parse_bailian_raw(raw_data, config)
        # 只要有 TP 或 CP 任一核心数据就算成功
        core_values = (
            parsed.get("total_quota"),
            parsed.get("remaining_quota"),
            parsed.get("token_total_value"),
            parsed.get("token_surplus_value"),
        )
        cp_values = (
            parsed.get("per_5h_pct"),
            parsed.get("per_week_pct"),
            parsed.get("per_month_pct"),
        )
        has_tp = any(v is not None for v in core_values)
        has_cp = any(v is not None for v in cp_values)
        if not has_tp and not has_cp:
            return {"status": CaptureStatus.PARSER_FAILED, "message": "配额关键字段全部为空，请检查字段映射", "data": parsed}

        snapshot_id = save_bailian_snapshot(parsed)
        save_capture_log(
            PLATFORM_ALIYUN_BAILIAN,
            CaptureStatus.SUCCESS.value,
            f"[Embedded] 采集成功, snapshot_id={snapshot_id}",
        )
        return {"status": CaptureStatus.SUCCESS, "message": f"内嵌浏览器采集成功, snapshot_id={snapshot_id}", "data": parsed}

    loop = asyncio.get_event_loop()
    return await loop.run_in_executor(None, lambda: _pw_loop.submit(_do_capture()))

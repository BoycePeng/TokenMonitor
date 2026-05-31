"""GLM Coding Plan 数据解析器。

解析智谱AI监控接口返回的 JSON 数据，提取配额、用量等关键信息。

接口来源（逆向自官方 Claude Code 插件 query-usage.mjs）：
  - /api/monitor/usage/model-usage  → 模型调用量
  - /api/monitor/usage/tool-usage   → 工具调用量
  - /api/monitor/usage/quota/limit  → 配额上限与已用百分比
"""

from __future__ import annotations

from typing import Any


def parse_glm_raw(raw_data: dict[str, Any]) -> dict[str, Any]:
    """解析 GLM 监控接口原始数据。

    Parameters
    ----------
    raw_data : dict
        key 为 endpoint 类型（model_usage / tool_usage / quota_limit），
        value 为对应接口返回的 JSON（已解析为 dict）。

    Returns
    -------
    dict
        标准化的配额与用量信息。
    """
    result: dict[str, Any] = {
        "token_usage_percentage": None,
        "token_current_usage": None,
        "token_total_limit": None,
        "token_usage_reset_at": None,
        "weekly_usage_percentage": None,
        "weekly_usage_reset_at": None,
        "mcp_usage_percentage": None,
        "mcp_current_usage": None,
        "mcp_total_limit": None,
        "mcp_usage_reset_at": None,
        "mcp_usage_details": None,
        "model_usage_json": None,
        "tool_usage_json": None,
        "raw_json": raw_data,
    }

    # 解析 quota_limit — 配额信息
    quota_data = raw_data.get("quota_limit")
    if quota_data is not None:
        _parse_quota_limit(quota_data, result)

    # 透传 model_usage 和 tool_usage 原始 JSON
    model_data = raw_data.get("model_usage")
    if model_data is not None:
        import json
        payload = model_data.get("data", model_data) if isinstance(model_data, dict) else model_data
        result["model_usage_json"] = json.dumps(payload, ensure_ascii=False) if not isinstance(payload, str) else payload

    tool_data = raw_data.get("tool_usage")
    if tool_data is not None:
        import json
        payload = tool_data.get("data", tool_data) if isinstance(tool_data, dict) else tool_data
        result["tool_usage_json"] = json.dumps(payload, ensure_ascii=False) if not isinstance(payload, str) else payload

    return result


def _parse_quota_limit(quota_data: Any, result: dict[str, Any]) -> None:
    """解析 quota/limit 接口返回。

    官方插件中的处理逻辑：
      - 返回 json.data.limits 数组
      - TOKENS_LIMIT + unit=3 → 5小时额度
      - TOKENS_LIMIT + unit=6 → 周额度
      - TIME_LIMIT   + unit=5 → MCP 月额度
    """
    if not isinstance(quota_data, dict):
        return

    # 取 data 字段，若无则直接用整个对象
    data = quota_data.get("data", quota_data)
    if not isinstance(data, dict):
        return

    limits = data.get("limits", [])
    if not isinstance(limits, list):
        return

    for limit in limits:
        if not isinstance(limit, dict):
            continue

        limit_type = limit.get("type", "")
        percentage = limit.get("percentage")
        unit = limit.get("unit")
        next_reset = limit.get("nextResetTime")

        if limit_type == "TOKENS_LIMIT":
            if unit == 3:
                # 5小时额度
                result["token_usage_percentage"] = _safe_float(percentage)
                result["token_current_usage"] = _safe_float(limit.get("currentUsage"))
                result["token_total_limit"] = _safe_float(limit.get("totol") or limit.get("total") or limit.get("usage"))
                result["token_usage_reset_at"] = _ms_to_iso(next_reset)
            elif unit == 6:
                # 周额度
                result["weekly_usage_percentage"] = _safe_float(percentage)
                result["weekly_usage_reset_at"] = _ms_to_iso(next_reset)

        elif limit_type == "TIME_LIMIT":
            result["mcp_usage_percentage"] = _safe_float(percentage)
            result["mcp_current_usage"] = _safe_float(limit.get("currentValue"))
            result["mcp_total_limit"] = _safe_float(limit.get("totol") or limit.get("total") or limit.get("usage"))
            result["mcp_usage_reset_at"] = _ms_to_iso(next_reset)
            import json
            details = limit.get("usageDetails")
            if details:
                result["mcp_usage_details"] = json.dumps(details, ensure_ascii=False) if not isinstance(details, str) else details


def _safe_float(value: Any) -> float | None:
    """安全转换为 float。"""
    if value is None:
        return None
    try:
        return float(value)
    except (ValueError, TypeError):
        return None


def _ms_to_iso(value: Any) -> str | None:
    """将毫秒时间戳转换为 ISO 8601 字符串。"""
    if value is None:
        return None
    try:
        from datetime import datetime, timezone
        ts = float(value)
        dt = datetime.fromtimestamp(ts / 1000, tz=timezone.utc)
        return dt.isoformat()
    except (ValueError, TypeError, OSError):
        return None

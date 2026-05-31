"""阿里云百炼 (Aliyun Bailian) 数据解析器。

从 CDP 捕获的原始 API 响应中提取 Token Plan / Coding Plan 配额信息。

关键说明：
- GetSeatSubscriptionSummary: 座位订阅概要，含 credits 额度和剩余天数
- GetSubscriptionSummary: 会被调用两次，通过 ProductCode 区分：
  - sfm_tokenplanteams_dp_cn: Token Plan 主订阅
  - sfm_tokenplanteamsaddon_dp_cn: Token Plan 附加包
- CheckTokenPlanAutoRenewal: 自动续费状态
"""
from __future__ import annotations

from typing import Any

from backend.parsers.json_path import get_json_path


def _default_result() -> dict[str, Any]:
    return {
        # 座位订阅（GetSeatSubscriptionSummary）
        "remaining_days": None,
        "seat_assigned": None,
        "seat_total": None,
        "spec_type": None,
        "total_quota": None,
        "remaining_quota": None,
        "used_quota": None,
        "equity_type": None,
        "equity_code": None,
        "next_flush_time": None,
        "subscription_start": None,
        "subscription_end": None,
        "product_code": None,
        # Token Plan 主订阅（GetSubscriptionSummary, product=sfm_tokenplanteams_dp_cn）
        "token_total_value": None,
        "token_surplus_value": None,
        "token_used_value": None,
        "token_total_count": None,
        "token_nearest_expire": None,
        "token_product_code": None,
        # Token Plan 附加包（GetSubscriptionSummary, product=sfm_tokenplanteamsaddon_dp_cn）
        "addon_total_value": None,
        "addon_surplus_value": None,
        "addon_total_count": None,
        "addon_product_code": None,
        # 自动续费
        "auto_renewal": None,
        "renewal_period": None,
        "renewal_period_unit": None,
        # Coding Plan 实例信息（queryCodingPlanInstanceInfoV2）
        "instance_name": None,
        "instance_type": None,
        "instance_status": None,
        "remaining_days_cp": None,
        "charge_type": None,
        "charge_amount": None,
        "auto_renew_flag": None,
        "instance_start_time": None,
        "instance_end_time": None,
        "cp_instance_id": None,
        "per_5h_used": None,
        "per_5h_total": None,
        "per_week_used": None,
        "per_week_total": None,
        "per_month_used": None,
        "per_month_total": None,
        "per_5h_pct": None,
        "per_week_pct": None,
        "per_month_pct": None,
        "per_5h_next_refresh": None,
        "per_week_next_refresh": None,
        "per_month_next_refresh": None,
        # 原始数据
        "raw_json": {},
    }


def _map_fields(source: Any, field_mapping: dict[str, str]) -> dict[str, Any]:
    mapped: dict[str, Any] = {}
    for target_field, source_path in field_mapping.items():
        mapped[target_field] = get_json_path(source, source_path)
    return mapped


def parse_bailian_raw(raw_data: dict[str, Any], config: dict[str, Any]) -> dict[str, Any]:
    """解析百炼 CDP 捕获的原始数据。

    Parameters
    ----------
    raw_data : dict
        key = endpoint_type (seat_subscription / token_plan_summary / auto_renewal)
        value = API 响应 JSON（对于 token_plan_summary 可能是列表，因为有两次调用）
    config : dict
        百炼配置文件内容，包含 endpoints 定义和 field_mapping
    """
    result = _default_result()
    result["raw_json"] = raw_data
    endpoints = config.get("endpoints", {})

    # 1. 解析座位订阅
    seat_config = endpoints.get("seat_subscription", {})
    seat_payload = raw_data.get("seat_subscription")
    if seat_payload is not None:
        result.update(_map_fields(seat_payload, seat_config.get("field_mapping", {})))

    # 2. 解析 Token Plan 订阅概要
    # GetSubscriptionSummary 会被调用两次（主订阅 + 附加包），所以 raw_data["token_plan_summary"] 是一个列表
    token_payload = raw_data.get("token_plan_summary")
    if token_payload is not None:
        token_config = endpoints.get("token_plan_summary", {})
        field_mapping = token_config.get("field_mapping", {})

        if isinstance(token_payload, list):
            # 遍历所有调用结果，按 ProductCode 区分
            for item in token_payload:
                product_code = get_json_path(item, "data.Data.ProductCode", "")
                mapped = _map_fields(item, field_mapping)

                if "addon" in str(product_code).lower():
                    # 附加包: sfm_tokenplanteamsaddon_dp_cn
                    result["addon_total_value"] = mapped.get("token_total_value")
                    result["addon_surplus_value"] = mapped.get("token_surplus_value")
                    result["addon_total_count"] = mapped.get("token_total_count")
                    result["addon_product_code"] = mapped.get("token_product_code")
                else:
                    # 主订阅: sfm_tokenplanteams_dp_cn
                    result.update(mapped)
        else:
            # 单次调用（兜底）
            result.update(_map_fields(token_payload, field_mapping))

    # 3. 解析自动续费
    renewal_config = endpoints.get("auto_renewal", {})
    renewal_payload = raw_data.get("auto_renewal")
    if renewal_payload is not None:
        result.update(_map_fields(renewal_payload, renewal_config.get("field_mapping", {})))

    # 4. 解析 Coding Plan 实例信息（含用量消耗）
    cp_config = endpoints.get("coding_plan_info", {})
    cp_payload = raw_data.get("coding_plan_info")
    if cp_payload is not None:
        result.update(_map_fields(cp_payload, cp_config.get("field_mapping", {})))
        # 计算用量百分比
        for prefix in ("per_5h", "per_week", "per_month"):
            used_key = f"{prefix}_used"
            total_key = f"{prefix}_total"
            pct_key = f"{prefix}_pct"
            used = result.get(used_key)
            total = result.get(total_key)
            if used is not None and total is not None:
                try:
                    u, t = float(used), float(total)
                    result[pct_key] = round(u / t * 100, 1) if t > 0 else None
                except (ValueError, TypeError):
                    pass

    # 5. 计算已用额度
    if result["total_quota"] is not None and result["remaining_quota"] is not None:
        try:
            total = float(result["total_quota"])
            remaining = float(result["remaining_quota"])
            result["used_quota"] = round(total - remaining, 6)
        except (ValueError, TypeError):
            pass

    if result["token_total_value"] is not None and result["token_surplus_value"] is not None:
        try:
            total = float(result["token_total_value"])
            surplus = float(result["token_surplus_value"])
            result["token_used_value"] = round(total - surplus, 6)
        except (ValueError, TypeError):
            pass

    return result

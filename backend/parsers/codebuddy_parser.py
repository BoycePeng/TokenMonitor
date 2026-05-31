from __future__ import annotations

from typing import Any

from backend.parsers.json_path import get_json_path

ENTERPRISE_FIELDS = (
    "enterprise_name",
    "enterprise_type",
    "enterprise_created_at",
    "seat_size",
    "seat_used",
    "plugin_enabled_num",
    "license_expire_at",
    "total_license",
    "used_license",
    "remaining_license",
    "license_expiration_date",
    "total_quota",
    "used_quota",
    "remaining_quota",
    "quota_reset_time",
    "quota_per_license",
    "boost_total",
    "boost_used",
    "boost_remaining",
    "cycle_start_time",
    "cycle_end_time",
    "limit_cycle_start",
    "limit_cycle_end",
    "renew_flag",
)


def _default_result() -> dict[str, Any]:
    return {
        "enterprise_name": None,
        "enterprise_type": None,
        "enterprise_created_at": None,
        "seat_size": None,
        "seat_used": None,
        "plugin_enabled_num": None,
        "license_expire_at": None,
        "total_license": None,
        "used_license": None,
        "remaining_license": None,
        "license_expiration_date": None,
        "total_quota": None,
        "used_quota": None,
        "remaining_quota": None,
        "quota_reset_time": None,
        "quota_per_license": None,
        "boost_total": None,
        "boost_used": None,
        "boost_remaining": None,
        "cycle_start_time": None,
        "cycle_end_time": None,
        "limit_cycle_start": None,
        "limit_cycle_end": None,
        "renew_flag": None,
        "members": [],
        "raw_json": {},
    }


def _map_fields(source: Any, field_mapping: dict[str, str]) -> dict[str, Any]:
    mapped: dict[str, Any] = {}
    for target_field, source_path in field_mapping.items():
        mapped[target_field] = get_json_path(source, source_path)
    return mapped


def parse_codebuddy_raw(raw_data: dict[str, Any], config: dict[str, Any]) -> dict[str, Any]:
    result = _default_result()
    result["raw_json"] = raw_data
    endpoints = config.get("endpoints", {})

    for endpoint_type in ("enterprise_info", "license", "usage_overview"):
        endpoint_config = endpoints.get(endpoint_type, {})
        payload = raw_data.get(endpoint_type)
        if payload is None:
            continue
        result.update(_map_fields(payload, endpoint_config.get("field_mapping", {})))

    member_config = endpoints.get("member_usage", {})
    member_payload = raw_data.get("member_usage")
    if member_payload is not None:
        list_path = member_config.get("list_path", "")
        member_items = get_json_path(member_payload, list_path, default=[])
        if isinstance(member_items, list):
            result["members"] = [
                _map_fields(item, member_config.get("field_mapping", {}))
                for item in member_items
                if isinstance(item, dict)
            ]

    return result

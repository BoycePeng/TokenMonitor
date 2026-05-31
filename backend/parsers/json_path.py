from __future__ import annotations

from typing import Any


def get_json_path(data: Any, path: str, default: Any = None) -> Any:
    if path in ("", None):
        return data

    current = data
    token = ""
    index_buffer = ""
    in_index = False

    def flush_token(value: Any, key: str) -> Any:
        if isinstance(value, dict) and key in value:
            return value[key]
        return default

    for char in path:
        if char == "." and not in_index:
            if token:
                current = flush_token(current, token)
                if current is default:
                    return default
                token = ""
            continue
        if char == "[":
            if token:
                current = flush_token(current, token)
                if current is default:
                    return default
                token = ""
            in_index = True
            index_buffer = ""
            continue
        if char == "]":
            if not in_index:
                return default
            try:
                index = int(index_buffer)
            except ValueError:
                return default
            if not isinstance(current, list) or index >= len(current):
                return default
            current = current[index]
            in_index = False
            index_buffer = ""
            continue
        if in_index:
            index_buffer += char
        else:
            token += char

    if token:
        current = flush_token(current, token)
        if current is default:
            return default

    if in_index:
        return default

    return current

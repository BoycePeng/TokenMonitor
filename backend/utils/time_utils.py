from datetime import datetime, timezone, timedelta

# 北京时间 UTC+8
_BJ_TZ = timezone(timedelta(hours=8))


def bj_now_iso() -> str:
    """返回当前北京时间（UTC+8）ISO 格式字符串。"""
    return datetime.now(_BJ_TZ).isoformat(timespec="seconds")

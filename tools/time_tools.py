"""Tools relevant to time operation"""

from datetime import datetime, timezone

def utc_time() -> datetime:
    """返回UTC时间（带时区信息，便于统一存储）"""
    return datetime.now(timezone.utc)

from datetime import datetime, timezone

DISCORD_EPOCH_MS = 1420070400000

def snowflake_to_timestamp_ms(snowflake_id: int) -> int:
    return (snowflake_id >> 22) + DISCORD_EPOCH_MS

def timestamp_ms_to_snowflake(timestamp_ms: int) -> int:
    if timestamp_ms <= DISCORD_EPOCH_MS:
        return 0
    return (timestamp_ms - DISCORD_EPOCH_MS) << 22

def date_str_to_snowflake_range(start_date_str: str, end_date_str: str) -> tuple[int, int]:
    """將 YYYY-MM-DD 轉換為當日 00:00:00 至 23:59:59.999 的 Snowflake ID 區間"""
    start_dt = datetime.strptime(start_date_str, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    end_dt = datetime.strptime(end_date_str, "%Y-%m-%d").replace(
        hour=23, minute=59, second=59, microsecond=999000, tzinfo=timezone.utc
    )
    if start_dt > end_dt:
        raise ValueError("起始日期不可晚於結束日期。")
    return (
        timestamp_ms_to_snowflake(int(start_dt.timestamp() * 1000)),
        timestamp_ms_to_snowflake(int(end_dt.timestamp() * 1000)),
    )

def calculate_interpolated_snowflake(start_id: int, end_id: int, progress_percent: int) -> int:
    """純數學插值：根據首尾 Snowflake ID 與進度百分比 (1-100%) 推算目標位置 ID"""
    if end_id <= start_id:
        return start_id
    clamped = max(1, min(100, progress_percent))
    start_ts = snowflake_to_timestamp_ms(start_id)
    end_ts = snowflake_to_timestamp_ms(end_id)
    target_ts = start_ts + int((end_ts - start_ts) * (clamped / 100.0))
    return timestamp_ms_to_snowflake(target_ts)

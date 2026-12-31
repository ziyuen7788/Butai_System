import pytest
from services.snowflake_math import (
    snowflake_to_timestamp_ms,
    timestamp_ms_to_snowflake,
    date_str_to_snowflake_range,
    calculate_interpolated_snowflake,
    DISCORD_EPOCH_MS,
)

def test_snowflake_roundtrip():
    ts = 1735689600000  # 2025-01-01 00:00:00 UTC
    sf = timestamp_ms_to_snowflake(ts)
    assert snowflake_to_timestamp_ms(sf) == ts

def test_snowflake_before_epoch():
    assert timestamp_ms_to_snowflake(DISCORD_EPOCH_MS - 1000) == 0

def test_date_range_validation():
    start_sf, end_sf = date_str_to_snowflake_range("2025-01-01", "2025-01-02")
    assert end_sf > start_sf
    with pytest.raises(ValueError):
        date_str_to_snowflake_range("2025-01-05", "2025-01-01")

def test_interpolation_boundaries():
    start_sf = timestamp_ms_to_snowflake(1700000000000)
    end_sf = timestamp_ms_to_snowflake(1700000100000)
    assert calculate_interpolated_snowflake(start_sf, end_sf, 1) >= start_sf
    assert calculate_interpolated_snowflake(start_sf, end_sf, 100) == end_sf
    # 邊界保護：end_id <= start_id 不得除以零
    assert calculate_interpolated_snowflake(start_sf, start_sf, 50) == start_sf

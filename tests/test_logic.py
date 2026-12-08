"""纯逻辑单元测试：CRC / 复位帧 / 周期边界 / 增量与复位判定。"""

from __future__ import annotations

import datetime as dt

import pytest
from logic import (
    HISTORY_DAY,
    HISTORY_MONTH,
    HISTORY_WEEK,
    HISTORY_YEAR,
    build_reset_energy_frame,
    crc16,
    energy_delta,
    is_period_boundary,
)


def local(*args) -> dt.datetime:
    """构造带本地时区的 datetime，避免依赖运行环境时区"""
    return dt.datetime(*args, tzinfo=dt.timezone(dt.timedelta(hours=8)))


# ---------------------------------------------------------------- CRC / 帧


def test_crc16_known_vector():
    """PZEM 复位帧 01 42 的 CRC 应为 0x1180（低字节 0x80 在前）"""
    assert crc16(b"\x01\x42") == 0x1180


def test_reset_frame_bytes():
    """与 pymodbus FramerRTU.buildFrame 的输出逐字节一致"""
    assert build_reset_energy_frame(1) == bytes.fromhex("01428011")


def test_reset_frame_uses_low_byte_of_slave():
    assert build_reset_energy_frame(0x0101) == build_reset_energy_frame(1)


@pytest.mark.parametrize("slave", [1, 2, 0x10, 0xF7])
def test_reset_frame_length_is_four(slave):
    """手册规定复位帧共 4 字节，无数据字段"""
    frame = build_reset_energy_frame(slave)
    assert len(frame) == 4
    assert frame[1] == 0x42


# ---------------------------------------------------------------- 周期边界


def test_day_boundary_same_day():
    assert not is_period_boundary(HISTORY_DAY, local(2026, 12, 8, 0, 0), local(2026, 12, 8, 23, 59))


def test_day_boundary_across_midnight():
    assert is_period_boundary(HISTORY_DAY, local(2026, 12, 8, 23, 59), local(2026, 12, 9, 0, 1))


def test_week_boundary_iso_across_year():
    """2024-12-30 与 2025-01-01 同属 ISO 2025-W01，不算跨周"""
    assert not is_period_boundary(HISTORY_WEEK, local(2024, 12, 30, 12), local(2025, 1, 1, 12))


def test_week_boundary_next_week():
    """2025-01-05（周日，W01）→ 2025-01-06（周一，W02）算跨周"""
    assert is_period_boundary(HISTORY_WEEK, local(2025, 1, 5, 23), local(2025, 1, 6, 0, 1))


def test_month_boundary():
    assert not is_period_boundary(HISTORY_MONTH, local(2026, 12, 1), local(2026, 12, 31, 23))
    assert is_period_boundary(HISTORY_MONTH, local(2026, 12, 31, 23), local(2027, 1, 1, 0, 1))


def test_year_boundary():
    assert is_period_boundary(HISTORY_YEAR, local(2026, 12, 31, 23, 59), local(2027, 1, 1, 0, 1))


def test_unknown_history_type_is_not_boundary():
    assert not is_period_boundary("hour", local(2026, 1, 1), local(2026, 12, 31))


# ---------------------------------------------------------------- 增量 / 复位


def test_delta_normal_increase():
    assert energy_delta(12.5, 10.0) == (2.5, False)


def test_delta_rounds_to_three_decimals():
    assert energy_delta(10.00049, 10.0) == (0.0, False)


def test_delta_no_change():
    assert energy_delta(10.0, 10.0) == (0.0, False)


def test_delta_decrease_is_treated_as_reset():
    """读数下降按复位处理，增量记 0，避免写入天文数字"""
    assert energy_delta(5.0, 9537.36) == (0.0, True)


def test_delta_decrease_to_zero_is_reset():
    assert energy_delta(0, 123.456) == (0.0, True)


@pytest.mark.parametrize(("state", "last_state"), [(None, 10.0), (10.0, None), (None, None)])
def test_delta_missing_value_returns_none(state, last_state):
    assert energy_delta(state, last_state) == (None, False)

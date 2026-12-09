"""纯逻辑单元测试：CRC / 复位帧 / 周期边界 / 增量与复位判定。"""

from __future__ import annotations

import datetime as dt

import pytest
from logic import (
    HISTORY_DAY,
    HISTORY_MONTH,
    HISTORY_WEEK,
    HISTORY_YEAR,
    as_float,
    build_reset_energy_frame,
    crc16,
    device_key,
    energy_delta,
    is_number,
    is_period_boundary,
    parse_state_json,
    prune_corrupt_backups,
    schema_version_is_newer,
    udp_addr_matches,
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


# ---------------------------------------------------------------- 数值净化


@pytest.mark.parametrize("value", [0, 1, 1.5, -2.5])
def test_is_number_true(value):
    assert is_number(value)


@pytest.mark.parametrize("value", [None, "1.5", "abc", True, False, [], {}])
def test_is_number_false(value):
    assert not is_number(value)


def test_as_float_accepts_numbers():
    assert as_float(3) == 3.0
    assert as_float(3.5) == 3.5


@pytest.mark.parametrize("value", [None, "3.5", True, {}, []])
def test_as_float_rejects_non_numbers(value):
    assert as_float(value) is None


def test_delta_ignores_corrupted_baseline():
    """手改坏的 state.json（字符串读数）不能让整轮更新抛异常"""
    assert energy_delta(12.5, "9537") == (None, False)
    assert energy_delta("12.5", 10.0) == (None, False)


# ---------------------------------------------------------------- 设备键


def test_device_key_includes_slave():
    """同一网关可挂多个从站，键必须带上从站号"""
    assert device_key("192.168.2.14", 1) != device_key("192.168.2.14", 2)


def test_device_key_format():
    assert device_key("192.168.2.14", 3) == "192.168.2.14:3"


# ---------------------------------------------------------------- UDP 来源校验


def test_udp_addr_matches_ip_exact():
    assert udp_addr_matches(("192.168.2.14", 9000), "192.168.2.14", 9000)


def test_udp_addr_rejects_other_host():
    assert not udp_addr_matches(("192.168.2.99", 9000), "192.168.2.14", 9000)


def test_udp_addr_rejects_other_port():
    assert not udp_addr_matches(("192.168.2.14", 9001), "192.168.2.14", 9000)


def test_udp_addr_hostname_only_checks_port():
    """host 是域名时不下结论，只校验端口"""
    assert udp_addr_matches(("10.0.0.5", 9000), "pzem.local", 9000)
    assert not udp_addr_matches(("10.0.0.5", 9001), "pzem.local", 9000)


@pytest.mark.parametrize("addr", [None, (), ("1.2.3.4",)])
def test_udp_addr_malformed(addr):
    assert not udp_addr_matches(addr, "1.2.3.4", 9000)


# ---------------------------------------------------------------- IP 归一化


def test_udp_addr_matches_ipv6_equivalent_notation():
    """同一地址的不同写法应视为相同（此前按字符串比较会误拒）"""
    assert udp_addr_matches(("::1", 9000), "0:0:0:0:0:0:0:1", 9000)
    assert udp_addr_matches(("0:0:0:0:0:0:0:1", 9000), "::1", 9000)


def test_udp_addr_matches_ipv4_mapped_ipv6():
    assert udp_addr_matches(("::ffff:192.168.2.14", 9000), "192.168.2.14", 9000)


def test_udp_addr_rejects_non_ip_source():
    """来源地址解析不成 IP 时直接拒绝"""
    assert not udp_addr_matches(("not-an-ip", 9000), "192.168.2.14", 9000)


# ---------------------------------------------------------------- 结构版本


@pytest.mark.parametrize(("value", "expected"), [(2, True), (2.0, True), (1, False), (1.0, False), (0, False)])
def test_schema_version_is_newer_numeric(value, expected):
    assert schema_version_is_newer(value, 1) is expected


@pytest.mark.parametrize("value", [None, "2", "abc", True, [], {}])
def test_schema_version_non_numeric_is_not_newer(value):
    assert schema_version_is_newer(value, 1) is False


# ---------------------------------------------------------------- 损坏备份保留


def test_prune_corrupt_backups_keeps_newest(tmp_path):
    """只保留最新 3 份，按时间戳字典序判定"""
    for stamp in ("20260101000000", "20260102000000", "20260103000000", "20260104000000"):
        (tmp_path / f"state.json.corrupt-{stamp}").write_text("{}", encoding="utf-8")
    removed = prune_corrupt_backups(str(tmp_path), "state.json", keep=3)
    remaining = sorted(p.name for p in tmp_path.iterdir())
    assert removed == ["state.json.corrupt-20260101000000"]
    assert len(remaining) == 3
    assert "state.json.corrupt-20260104000000" in remaining


def test_prune_corrupt_backups_noop_when_under_limit(tmp_path):
    (tmp_path / "state.json.corrupt-20260101000000").write_text("{}", encoding="utf-8")
    assert prune_corrupt_backups(str(tmp_path), "state.json", keep=3) == []


def test_prune_corrupt_backups_ignores_other_files(tmp_path):
    (tmp_path / "state.json").write_text("{}", encoding="utf-8")
    (tmp_path / "reset.json.corrupt-20260101000000").write_text("{}", encoding="utf-8")
    assert prune_corrupt_backups(str(tmp_path), "state.json", keep=3) == []
    assert (tmp_path / "state.json").exists()


def test_prune_corrupt_backups_missing_dir_is_safe(tmp_path):
    assert prune_corrupt_backups(str(tmp_path / "nope"), "state.json", keep=3) == []


# ---------------------------------------------------------------- 状态文件解析


def test_parse_state_json_empty_is_empty_dict():
    assert parse_state_json("") == {}
    assert parse_state_json("   \n") == {}


def test_parse_state_json_valid_object():
    assert parse_state_json('{"schema_version": 1, "energy_offset": 2.5}') == {
        "schema_version": 1,
        "energy_offset": 2.5,
    }


def test_parse_state_json_malformed_returns_none():
    assert parse_state_json('{"a": ') is None


@pytest.mark.parametrize("content", ["[1, 2]", "123", '"text"', "true", "null"])
def test_parse_state_json_non_object_returns_none(content):
    """合法 JSON 但不是对象：不能让 json_data.get() 抛 AttributeError"""
    assert parse_state_json(content) is None

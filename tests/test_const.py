r"""`sanitize_host` 生成的 entity_id 必须是 HA 认可的格式。

正则取自 Home Assistant 2026.2.3 `homeassistant/core.py`：
    _OBJECT_ID = r"(?!_)[\da-z_]+(?<!_)"
    _DOMAIN    = r"(?!.+__)" + _OBJECT_ID      # 前瞻跨过点号，整串都不能有 "__"
    VALID_ENTITY_ID = ^ _DOMAIN \. _OBJECT_ID $
"""

from __future__ import annotations

import re

import pytest
from const import make_entity_id, sanitize_host

VALID_ENTITY_ID = re.compile(r"^(?!.+__)(?!_)[\da-z_]+(?<!_)\.(?!_)[\da-z_]+(?<!_)$")

HOSTS = [
    "192.168.2.14",
    "10.0.0.1",
    "pzem.local",
    "pzem-004t.local",
    "PZEM.local",
    "pzem local",
    "2001:db8::1",
    "fe80::1%eth0",
    "socket://pzem-1",
    "设备",
    "",
]


@pytest.mark.parametrize("host", HOSTS)
def test_energy_entity_id_is_valid(host):
    entity_id = make_entity_id(sanitize_host(host), "energy")
    assert VALID_ENTITY_ID.match(entity_id), f"{host!r} -> {entity_id!r} 不是合法 entity_id"


@pytest.mark.parametrize("host", HOSTS)
def test_period_entity_ids_are_valid(host):
    ident = sanitize_host(host)
    for suffix in ("day_real", "week_history", "month_real", "year_history"):
        entity_id = make_entity_id(ident, suffix)
        assert VALID_ENTITY_ID.match(entity_id), entity_id


def test_ipv4_ident_is_backwards_compatible():
    """IPv4 的标识必须与旧实现完全一致，否则现有实体会被换掉、统计断档"""
    assert sanitize_host("192.168.2.14") == "192_168_2_14"
    assert sanitize_host("10.0.0.1") == "10_0_0_1"


def test_ipv6_double_colon_collapsed():
    assert sanitize_host("2001:db8::1") == "2001_db8_1"


def test_hostname_with_hyphen_and_case():
    assert sanitize_host("PZEM-004T.local") == "pzem_004t_local"


def test_whitespace_and_punctuation_normalised():
    assert sanitize_host("  pzem local  ") == "pzem_local"


def test_empty_host_falls_back():
    assert sanitize_host("") == "device"
    assert sanitize_host(None) == "device"


@pytest.mark.parametrize("host", ["...", "___", "- -"])
def test_meaningless_host_falls_back(host):
    assert sanitize_host(host) == "device"

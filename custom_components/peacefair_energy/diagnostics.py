"""Peacefair Energy Monitor 诊断信息导出。

在「设置 → 设备与服务 → 该集成 → 下载诊断信息」中触发，用于排查通信与统计问题。
设备地址、标题中的地址都做了掩码；阻塞操作（取锁、stat 文件）放到 executor。
"""
from __future__ import annotations

import ipaddress
import os

from homeassistant.components.sensor import SensorDeviceClass
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from .const import (
    COORDINATOR,
    DOMAIN,
    ENERGY_SENSOR,
    STORAGE_PATH,
    VERSION,
    make_entity_id,
    sanitize_host,
)


def _mask_host(value: str) -> str:
    """IPv4 保留前三段；IPv6 保留前两组；主机名整体隐藏"""
    if not value:
        return ""
    try:
        address = ipaddress.ip_address(value)
    except ValueError:
        return "***"  # 主机名的敏感程度无法判断，整体隐藏
    if address.version == 4:
        octets = value.split(".")
        return ".".join(octets[:3] + ["x"])
    groups = address.exploded.split(":")
    return ":".join(groups[:2]) + ":****"


def _storage_info(state_path: str, reset_path: str) -> dict:
    """状态文件信息（同步，需在 executor 中调用）"""
    info = {}
    for name, path in (("state", state_path), ("reset", reset_path)):
        if os.path.exists(path):
            info[name] = {"exists": True, "bytes": os.path.getsize(path)}
        else:
            info[name] = {"exists": False}
    return info


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: ConfigEntry
) -> dict:
    """返回该配置条目的诊断数据"""
    host = entry.data.get("host", "")
    masked_host = _mask_host(host)
    title = masked_host if entry.title == host else entry.title

    diagnostics: dict = {
        "version": VERSION,
        "entry": {
            "title": title,
            "protocol": entry.data.get("protocol"),
            "host": masked_host,
            "port": entry.data.get("port"),
            "slave": entry.data.get("slave"),
            "options": dict(entry.options),
        },
        "modbus": None,
        "energy": None,
    }

    # 注意：coordinator 存放在 hass.data[entry_id] 下，而不是 hass.data[DOMAIN] 下
    coordinator = hass.data.get(entry.entry_id, {}).get(COORDINATOR)
    if coordinator is not None:
        # 取锁最长可能等一个轮询周期（timeout），不能在事件循环里同步做
        hub_info = await hass.async_add_executor_job(
            lambda: coordinator.hub_diagnostics
        )
        hub_info["host"] = _mask_host(hub_info.get("host", ""))
        diagnostics["modbus"] = hub_info

        target_id = make_entity_id(sanitize_host(host), SensorDeviceClass.ENERGY)
        for sensor in hass.data.get(DOMAIN, {}).get(ENERGY_SENSOR, []):
            if sensor.entity_id != target_id:
                continue
            diagnostics["energy"] = {
                "entity_id": sensor.entity_id,
                "device_energy": (coordinator.data or {}).get(
                    SensorDeviceClass.ENERGY
                ),
                "energy_offset": sensor.energy_offset,
                "periods": {
                    name: {
                        "current": real.current_state,
                        "history": real.history_state,
                    }
                    for name, real in sensor.period_sensors.items()
                },
            }
            break

    state_file = hass.config.path(
        os.path.join(STORAGE_PATH, f"{entry.entry_id}_state.json")
    )
    reset_file = hass.config.path(
        os.path.join(STORAGE_PATH, f"{entry.entry_id}_reset.json")
    )
    diagnostics["storage"] = await hass.async_add_executor_job(
        _storage_info, state_file, reset_file
    )
    return diagnostics

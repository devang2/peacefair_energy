"""Peacefair Energy Monitor 诊断信息导出。

在「设置 → 设备与服务 → 该集成 → 下载诊断信息」中触发，
用于排查通信与统计问题。设备地址做了末位掩码处理。
"""
from __future__ import annotations

import os

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant

from .const import COORDINATOR, DOMAIN, ENERGY_SENSOR, STORAGE_PATH, VERSION, sanitize_host

TO_REDACT = ("host",)


def _mask_host(host: str) -> str:
    """IPv4 保留前三段，末段替换为 x；其它形式原样返回"""
    parts = host.split(".")
    if len(parts) == 4 and all(part.isdigit() for part in parts):
        return ".".join(parts[:3] + ["x"])
    return host


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: ConfigEntry
) -> dict:
    """返回该配置条目的诊断数据"""
    host = entry.data.get("host", "")
    diagnostics: dict = {
        "version": VERSION,
        "entry": {
            "title": entry.title,
            "protocol": entry.data.get("protocol"),
            "host": _mask_host(host),
            "port": entry.data.get("port"),
            "slave": entry.data.get("slave"),
            "options": dict(entry.options),
        },
        "modbus": None,
        "energy": None,
    }

    coordinator = hass.data.get(DOMAIN, {}).get(entry.entry_id, {}).get(COORDINATOR)
    if coordinator is not None:
        hub_info = coordinator.hub_diagnostics
        hub_info["host"] = _mask_host(hub_info.get("host", ""))
        diagnostics["modbus"] = hub_info

        ident = sanitize_host(host)
        energy_id = f"sensor.{ident}_energy"
        for sensor in hass.data.get(DOMAIN, {}).get(ENERGY_SENSOR, []):
            if sensor.entity_id != energy_id:
                continue
            diagnostics["energy"] = {
                "entity_id": sensor.entity_id,
                "device_energy": coordinator.data.get("energy"),
                "energy_offset": getattr(sensor, "energy_offset", 0.0),
                "periods": {
                    name: {
                        "current": real.current_state,
                        "history": real.history_state,
                    }
                    for name, real in getattr(sensor, "period_sensors", {}).items()
                },
            }
            break

    # 存储文件状态（只报告是否存在与大小，不导出内容）
    storage = hass.config.path(os.path.join(STORAGE_PATH, f"{entry.entry_id}_state.json"))
    reset = hass.config.path(os.path.join(STORAGE_PATH, f"{entry.entry_id}_reset.json"))
    diagnostics["storage"] = {
        name: (
            {"exists": True, "bytes": os.path.getsize(path)}
            if os.path.exists(path)
            else {"exists": False}
        )
        for name, path in (("state", storage), ("reset", reset))
    }
    return diagnostics

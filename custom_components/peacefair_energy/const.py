import re
from enum import StrEnum

DOMAIN = "peacefair_energy"
DEFAULT_SCAN_INTERVAL = 15
DEFAULT_SLAVE = 1
DEFAULT_PROTOCOL = "ModbusRTU Over UDP/IP"
DEFAULT_PORT = 9000
COORDINATOR = "coordinator"
ENERGY_SENSOR = "energy_sensor"
DEVICES = "devices"
VERSION = "0.7.14"

# 配置项：是否允许调用硬件复位服务（默认禁止，属于不可恢复操作）
CONF_ALLOW_DEVICE_RESET = "allow_device_reset"
DEFAULT_ALLOW_DEVICE_RESET = False

# state.json 中保存的显示校准偏移量（kWh）
ENERGY_OFFSET_KEY = "energy_offset"

# state.json 的结构版本，将来加字段时用于迁移
STATE_SCHEMA_VERSION = 1


class ProtocolType(StrEnum):
    RTU_OVER_TCP = "rtuovertcp"
    RTU_OVER_UDP = "rtuoverudp"


PROTOCOLS = {
    "ModbusRTU Over UDP/IP": ProtocolType.RTU_OVER_UDP,
    "ModbusRTU Over TCP/IP": ProtocolType.RTU_OVER_TCP,
}
STORAGE_PATH = f".storage/{DOMAIN}"
PLATFORMS = ["sensor"]


def sanitize_host(host: str | None) -> str:
    """把主机名 / IP 转成合法的 entity_id 片段。

    HA 的 entity_id 只允许 ``[a-z0-9_]``，且不能出现连续下划线、也不能以
    下划线开头或结尾（见 ``homeassistant.core.VALID_ENTITY_ID``）。此前只把
    ``.`` 和 ``:`` 换成下划线，遇到连字符主机名（``pzem-004t.local``）、大写、
    空格或 IPv6 的 ``::`` 会产出非法 entity_id。

    IPv4 的输出与旧实现完全一致（``192.168.2.14`` → ``192_168_2_14``）。
    """
    slug = re.sub(r"[^a-z0-9]+", "_", (host or "").strip().lower()).strip("_")
    return slug or "device"


def make_entity_id(ident: str, suffix: str) -> str:
    """构造 sensor 域的 entity_id"""
    return f"sensor.{ident}_{suffix}"

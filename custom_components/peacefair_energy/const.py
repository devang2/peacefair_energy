from enum import StrEnum

DOMAIN = "peacefair_energy"
DEFAULT_SCAN_INTERVAL = 15
DEFAULT_SLAVE = 1
DEFAULT_PROTOCOL = "ModbusRTU Over UDP/IP"
DEFAULT_PORT = 9000
COORDINATOR = "coordinator"
ENERGY_SENSOR = "energy_sensor"
DEVICES = "devices"
VERSION = "0.7.13"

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


def sanitize_host(host: str) -> str:
    """将 IP 地址中的点和冒号替换为下划线，用作实体标识符（兼容 IPv4/IPv6）"""
    return host.replace(".", "_").replace(":", "_")


def make_entity_id(ident: str, suffix: str) -> str:
    """构造 sensor 域的 entity_id"""
    return f"sensor.{ident}_{suffix}"

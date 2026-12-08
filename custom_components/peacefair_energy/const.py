from enum import StrEnum

DOMAIN = "peacefair_energy"
DEFAULT_SCAN_INTERVAL = 15
DEFAULT_SLAVE = 1
DEFAULT_PROTOCOL = "ModbusRTU Over UDP/IP"
DEFAULT_PORT = 9000
COORDINATOR = "coordinator"
ENERGY_SENSOR = "energy_sensor"
UN_SUBSCRIPT = "un_subscript"
DEVICES = "devices"
VERSION = "0.7.7"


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


def is_modbus_success(result) -> bool:
    """判断 Modbus 操作是否成功"""
    if result is None:
        return False
    if hasattr(result, "isError"):
        return not result.isError()
    return True
import logging

from pymodbus.client import ModbusTcpClient, ModbusUdpClient
from pymodbus.exceptions import ConnectionException, ModbusIOException
from pymodbus.framer import FramerType
from homeassistant.components.sensor import SensorDeviceClass

try:  # pymodbus 3.x：基类为 ModbusPDU，旧版本为 ModbusRequest
    from pymodbus.pdu import ModbusPDU
except ImportError:  # pragma: no cover
    from pymodbus.pdu import ModbusRequest as ModbusPDU

try:
    from pymodbus import __version__ as PYMODBUS_VERSION
except ImportError:  # 极端旧版本兜底
    PYMODBUS_VERSION = "3.0.0"

_LOGGER = logging.getLogger(__name__)

_CLIENT_CLASSES = {
    "rtuovertcp": ModbusTcpClient,
    "rtuoverudp": ModbusUdpClient,
}

# PZEM-004T 寄存器映射
_REG_VOLTAGE = 0
_REG_CURRENT_L = 1
_REG_CURRENT_H = 2
_REG_POWER_L = 3
_REG_POWER_H = 4
_REG_ENERGY_L = 5
_REG_ENERGY_H = 6
_REG_FREQUENCY = 7
_REG_POWER_FACTOR = 8

_REGISTER_COUNT = 9

_DIVISOR_VOLTAGE = 10
_DIVISOR_CURRENT = 1000
_DIVISOR_POWER = 10
_DIVISOR_ENERGY = 1000
_DIVISOR_FREQUENCY = 10
_DIVISOR_POWER_FACTOR = 100

_MODBUS_EXCEPTIONS = (ModbusIOException, ConnectionException, OSError)

# 连续失败达到该次数后重建连接。
# RTU over TCP/UDP 的透传网关经常出现"TCP 连接还在、设备侧早已失联"的半开状态，
# 此时 connected 仍为 True，仅靠 _client.connected 判断永远不会触发重连。
_RECONNECT_AFTER_FAILURES = 2


def slave_kwarg_name(version: str = PYMODBUS_VERSION) -> str:
    """返回 pymodbus 当前版本使用的从站地址参数名。

    pymodbus 3.7.0 起默认从站地址由 0（广播）改为 1；
    3.10.0 起 ``slave=`` 被重命名为 ``device_id=``（旧名会直接 TypeError）。
    """
    try:
        major, minor = (int(part) for part in version.split(".")[:2])
    except (ValueError, TypeError):
        # 无法解析的版本号按新 API 处理
        return "device_id"
    return "device_id" if (major, minor) >= (3, 10) else "slave"


class ModbusResetEnergyRequest(ModbusPDU):
    """PZEM-004T 硬件复位电能计数。

    依据 PZEM-004T V3.0 手册 2.5 节，帧格式共 4 字节：
    ``从站地址 + 0x42 + CRC 高字节 + CRC 低字节``，没有数据字段，
    因此 ``encode()`` 返回空，响应长度同为 4 字节。

    注意：该指令会将设备内部电能寄存器清零，且不可恢复。
    """

    _rtu_frame_size = 4
    function_code = 0x42

    def encode(self):
        return b""

    def get_response_pdu_size(self):
        return 4

    def __str__(self):
        return "ModbusResetEnergyRequest"


def _attach_device_id(request, slave: int) -> str | None:
    """把从站地址写到请求对象上（pymodbus 各版本字段名不同）"""
    for name in ("dev_id", "slave_id", "slave"):
        if hasattr(request, name):
            setattr(request, name, slave)
            return name
    return None


class ModbusHub:
    """Modbus 通信中心，负责与能源监控设备通信"""

    def __init__(self, protocol: str, host: str, port: int, slave: int):
        self._slave = slave
        self._host = host
        self._port = port
        self._protocol = protocol
        self._slave_kwarg = slave_kwarg_name()
        self._fail_count = 0
        self._offline = False

        client_cls = _CLIENT_CLASSES.get(protocol)
        if client_cls is None:
            raise ValueError(f"不支持的协议: {protocol}")
        self._client = client_cls(
            host=host, port=port, framer=FramerType.RTU, timeout=2, retries=3
        )
        _LOGGER.debug(
            "Modbus 客户端已创建: %s %s:%s slave=%s pymodbus=%s 从站参数名=%s",
            protocol,
            host,
            port,
            slave,
            PYMODBUS_VERSION,
            self._slave_kwarg,
        )

    @property
    def endpoint(self) -> str:
        """便于日志定位的设备标识"""
        return f"{self._protocol} {self._host}:{self._port} slave={self._slave}"

    def connect(self) -> bool:
        """连接到 Modbus 设备"""
        try:
            return self._client.connect()
        except _MODBUS_EXCEPTIONS as e:
            _LOGGER.warning("连接设备时出错 [%s]: %s", self.endpoint, e)
            return False

    def close(self):
        """关闭连接"""
        if self._client:
            self._client.close()

    def _mark_failure(self, detail: str) -> None:
        """记录一次通信失败：首次 WARNING，恢复前降为 DEBUG，避免轮询刷屏"""
        self._fail_count += 1
        if self._offline:
            _LOGGER.debug(
                "%s（连续第 %d 次）[%s]", detail, self._fail_count, self.endpoint
            )
        else:
            self._offline = True
            _LOGGER.warning(
                "%s [%s] pymodbus=%s；恢复前同类错误降为 debug 日志",
                detail,
                self.endpoint,
                PYMODBUS_VERSION,
            )

    def _mark_recovered(self) -> None:
        """通信恢复，复位失败计数"""
        self._fail_count = 0
        if self._offline:
            self._offline = False
            _LOGGER.info("设备通信已恢复 [%s]", self.endpoint)

    def _reset_connection(self) -> None:
        """重建连接，清除透传网关的半开连接"""
        _LOGGER.debug(
            "连续失败 %d 次，重建 Modbus 连接 [%s]", self._fail_count, self.endpoint
        )
        try:
            self.close()
        except _MODBUS_EXCEPTIONS as e:
            _LOGGER.debug("关闭连接时出错: %s", e)
        self.connect()

    def read_input_registers(self, address: int, count: int):
        """读取输入寄存器（自动适配 slave= / device_id= 参数名）"""
        try:
            return self._client.read_input_registers(
                address, count=count, **{self._slave_kwarg: self._slave}
            )
        except TypeError:
            # 版本探测失误时换另一个参数名重试一次
            self._slave_kwarg = (
                "slave" if self._slave_kwarg == "device_id" else "device_id"
            )
            _LOGGER.debug("从站参数名不适用，改用 %s=", self._slave_kwarg)
            try:
                return self._client.read_input_registers(
                    address, count=count, **{self._slave_kwarg: self._slave}
                )
            except _MODBUS_EXCEPTIONS as e:
                self._mark_failure(f"读取输入寄存器失败: {e}")
                return None
        except _MODBUS_EXCEPTIONS as e:
            self._mark_failure(f"读取输入寄存器失败: {e}")
            return None

    def reset_device_energy(self) -> bool:
        """下发 0x42 硬件复位指令（设备电能计数归零，不可恢复）。

        仅在用户明确调用服务且通过双重护栏后才会执行。
        返回 True 表示设备正常应答。
        """
        if not self._client.connected and not self.connect():
            self._mark_failure("硬件复位前无法连接到设备")
            return False

        request = ModbusResetEnergyRequest()
        id_attr = _attach_device_id(request, self._slave)
        if id_attr is None:
            _LOGGER.warning(
                "当前 pymodbus 版本（%s）无法为自定义请求设置从站地址，已中止硬件复位",
                PYMODBUS_VERSION,
            )
            return False

        try:
            try:
                result = self._client.execute(False, request)
            except TypeError:
                # 旧版本签名 execute(request)
                result = self._client.execute(request)
        except _MODBUS_EXCEPTIONS as e:
            self._mark_failure(f"硬件复位指令发送失败: {e}")
            return False

        if result is None or (hasattr(result, "isError") and result.isError()):
            _LOGGER.warning("硬件复位未获得有效响应 [%s]: %s", self.endpoint, result)
            return False

        _LOGGER.warning(
            "已向设备下发 0x42 硬件复位指令，设备电能计数已归零且不可恢复 [%s]",
            self.endpoint,
        )
        return True

    def info_gather(self, last_data=None):
        """采集设备数据"""
        data = {}
        try:
            if not self._client.connected:
                _LOGGER.debug("重新连接到设备...")
                if not self.connect():
                    self._mark_failure("无法重新连接到设备")
                    return last_data if last_data is not None else data

            result = self.read_input_registers(0, _REGISTER_COUNT)
            if (
                result is not None
                and hasattr(result, "registers")
                and len(result.registers) == _REGISTER_COUNT
            ):
                try:
                    registers = result.registers
                    data[SensorDeviceClass.VOLTAGE] = registers[_REG_VOLTAGE] / _DIVISOR_VOLTAGE
                    data[SensorDeviceClass.CURRENT] = ((registers[_REG_CURRENT_H] << 16) + registers[_REG_CURRENT_L]) / _DIVISOR_CURRENT
                    data[SensorDeviceClass.POWER] = ((registers[_REG_POWER_H] << 16) + registers[_REG_POWER_L]) / _DIVISOR_POWER
                    data[SensorDeviceClass.ENERGY] = ((registers[_REG_ENERGY_H] << 16) + registers[_REG_ENERGY_L]) / _DIVISOR_ENERGY
                    data[SensorDeviceClass.FREQUENCY] = registers[_REG_FREQUENCY] / _DIVISOR_FREQUENCY
                    data[SensorDeviceClass.POWER_FACTOR] = registers[_REG_POWER_FACTOR] / _DIVISOR_POWER_FACTOR
                    self._mark_recovered()
                except (IndexError, TypeError, ZeroDivisionError) as e:
                    _LOGGER.warning("寄存器数据解析失败: %s", e)
                    return last_data if last_data is not None else data
            else:
                if result is None:
                    # read_input_registers 已记录具体错误，这里不再重复刷 warning
                    _LOGGER.debug("本次采集无数据，沿用上次数据 [%s]", self.endpoint)
                else:
                    _LOGGER.warning(
                        "读取返回无效结果（期望 %d 个寄存器）[%s]: %s",
                        _REGISTER_COUNT,
                        self.endpoint,
                        result,
                    )
                if self._fail_count >= _RECONNECT_AFTER_FAILURES:
                    self._reset_connection()
                if last_data is not None:
                    data = last_data
        except _MODBUS_EXCEPTIONS as e:
            self._mark_failure(f"数据采集错误: {e}")
            if last_data is not None:
                data = last_data
        return data

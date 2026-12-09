import logging
import select
import socket as socket_module
import threading
from contextlib import suppress

from homeassistant.components.sensor import SensorDeviceClass
from pymodbus.client import ModbusTcpClient, ModbusUdpClient
from pymodbus.exceptions import ConnectionException, ModbusIOException
from pymodbus.framer import FramerType

from .logic import (
    FUNCTION_CODE_RESET_ENERGY,
    RESET_FRAME_SIZE,
    build_reset_energy_frame,
    crc16,
    udp_addr_matches,
)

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
        self._timeout = 2
        # 轮询与服务（复位/校准）都跑在 executor 线程里，共用同一个 socket，
        # 必须串行化，否则两次操作会互相踩坏帧。用 RLock 以允许嵌套调用 connect()。
        self._lock = threading.RLock()

        client_cls = _CLIENT_CLASSES.get(protocol)
        if client_cls is None:
            raise ValueError(f"不支持的协议: {protocol}")
        self._client = client_cls(host=host, port=port, framer=FramerType.RTU, timeout=self._timeout, retries=3)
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

    def diagnostics(self) -> dict:
        """运行状态快照（供 diagnostics 导出与实体属性使用）"""
        with self._lock:
            return {
                "protocol": self._protocol,
                "host": self._host,
                "port": self._port,
                "slave": self._slave,
                "pymodbus_version": PYMODBUS_VERSION,
                "slave_kwarg": self._slave_kwarg,
                "timeout": self._timeout,
                "connected": bool(getattr(self._client, "connected", False)),
                "consecutive_failures": self._fail_count,
                "offline": self._offline,
            }

    def connect(self) -> bool:
        """连接到 Modbus 设备"""
        with self._lock:
            try:
                return self._client.connect()
            except _MODBUS_EXCEPTIONS as e:
                _LOGGER.warning("连接设备时出错 [%s]: %s", self.endpoint, e)
                return False

    def close(self):
        """关闭连接"""
        with self._lock:
            if self._client:
                self._client.close()

    def _mark_failure(self, detail: str) -> None:
        """记录一次通信失败：首次 WARNING，恢复前降为 DEBUG，避免轮询刷屏"""
        self._fail_count += 1
        if self._offline:
            _LOGGER.debug("%s（连续第 %d 次）[%s]", detail, self._fail_count, self.endpoint)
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
        _LOGGER.debug("连续失败 %d 次，重建 Modbus 连接 [%s]", self._fail_count, self.endpoint)
        try:
            self.close()
        except _MODBUS_EXCEPTIONS as e:
            _LOGGER.debug("关闭连接时出错: %s", e)
        self.connect()

    def read_input_registers(self, address: int, count: int):
        """读取输入寄存器（自动适配 slave= / device_id= 参数名）"""
        try:
            return self._client.read_input_registers(address, count=count, **{self._slave_kwarg: self._slave})
        except TypeError:
            # 版本探测失误时换另一个参数名重试一次
            self._slave_kwarg = "slave" if self._slave_kwarg == "device_id" else "device_id"
            _LOGGER.debug("从站参数名不适用，改用 %s=", self._slave_kwarg)
            try:
                return self._client.read_input_registers(address, count=count, **{self._slave_kwarg: self._slave})
            except TypeError as e:
                # 两个参数名都不被接受：说明 pymodbus 版本超出预期，按失败处理而不是让异常冒泡
                self._mark_failure(f"从站参数名均不被接受: {e}")
                return None
            except _MODBUS_EXCEPTIONS as e:
                self._mark_failure(f"读取输入寄存器失败: {e}")
                return None
        except _MODBUS_EXCEPTIONS as e:
            self._mark_failure(f"读取输入寄存器失败: {e}")
            return None

    def _drain(self, sock) -> None:
        """清掉 socket 里的残留字节。

        部分透传网关会把请求帧原样回显，或对 0x42 返回超出预期的长度；
        这些字节若留到下一次轮询，会让 framer 解析错位。这里在持锁期间读空。
        """
        if not hasattr(sock, "fileno"):
            return
        drained = 0
        while True:
            try:
                ready, _, _ = select.select([sock], [], [], 0)
                if not ready:
                    break
                is_dgram = sock.type == socket_module.SOCK_DGRAM
                chunk = sock.recvfrom(256)[0] if is_dgram else sock.recv(256)
            except (OSError, ValueError):
                break
            if not chunk:
                break
            drained += len(chunk)
        if drained:
            _LOGGER.debug("清掉 %d 字节残留数据 [%s]", drained, self.endpoint)

    def _read_frame(self, sock, size: int) -> bytes:
        """从 socket 读取指定长度的字节（UDP 取整个数据报）"""
        if sock.type == socket_module.SOCK_DGRAM:
            data, addr = sock.recvfrom(256)
            if not udp_addr_matches(addr, self._host, self._port):
                # 来源可疑的包留在 socket 里会污染下一轮轮询，这里顺手清掉
                _LOGGER.warning("UDP 应答来源不符，已忽略 [%s]：%s", self.endpoint, addr)
                self._drain(sock)
                return b""
            return data
        buffer = b""
        while len(buffer) < size:
            chunk = sock.recv(size - len(buffer))
            if not chunk:
                break
            buffer += chunk
        return buffer

    def _send_raw(self, frame: bytes, expect_len: int) -> bytes | None:
        """通过底层 socket 收发原始 RTU 帧（绕开 pymodbus 的 PDU/framer 解析）。

        注意 UDP：pymodbus 的 UDP client 只创建 socket 并不 connect，
        其自身收发表走 ``sendto/recvfrom``；因此这里也必须用 sendto/recvfrom，
        否则未连接的 UDP socket 会直接抛 OSError。
        """
        sock = getattr(self._client, "socket", None)
        if sock is None:
            _LOGGER.warning("Modbus 客户端未建立连接，无法发送原始帧 [%s]", self.endpoint)
            return None

        prev_timeout = -1  # -1 表示未知，不恢复
        try:
            # 给本次收发一个明确的截止时间，避免设备不应答时永久挂住 executor 线程
            try:
                prev_timeout = sock.gettimeout()
                sock.settimeout(self._timeout)
            except OSError:
                prev_timeout = -1

            if sock.type == socket_module.SOCK_DGRAM:
                sock.sendto(frame, (self._host, self._port))
            else:
                sock.sendall(frame)

            response = self._read_frame(sock, expect_len)
            # 异常应答为 5 字节（地址 + 0xC2 + 异常码 + CRC）
            if len(response) >= 2 and response[1] == 0xC2 and len(response) == expect_len:
                response += self._read_frame(sock, expect_len - len(response) + 1)
            self._drain(sock)
            return response or None
        except OSError as e:
            self._mark_failure(f"原始帧收发失败: {e}")
            return None
        finally:
            if prev_timeout != -1:
                with suppress(OSError):
                    sock.settimeout(prev_timeout)

    def reset_device_energy(self) -> bool:
        """下发 0x42 硬件复位指令（设备电能计数归零，不可恢复）。

        仅在用户明确调用服务且通过双重护栏后才会执行。
        返回 True 表示设备正常应答。
        """
        with self._lock:
            return self._reset_device_energy_locked()

    def _reset_device_energy_locked(self) -> bool:
        if not self._client.connected and not self.connect():
            self._mark_failure("硬件复位前无法连接到设备")
            return False

        frame = build_reset_energy_frame(self._slave)
        response = self._send_raw(frame, RESET_FRAME_SIZE)
        if not response:
            _LOGGER.warning("硬件复位指令未收到应答 [%s]", self.endpoint)
            return False

        # 正常应答 4 字节、异常应答 5 字节；CRC 都位于最后两字节
        if len(response) < 4 or response[0] != (self._slave & 0xFF):
            _LOGGER.warning("硬件复位应答地址不匹配 [%s]: %s", self.endpoint, response.hex(" "))
            return False
        if crc16(response[:-2]) != int.from_bytes(response[-2:], "little"):
            _LOGGER.warning("硬件复位应答 CRC 校验失败 [%s]: %s", self.endpoint, response.hex(" "))
            return False
        if response[1] == 0xC2:
            code = response[2] if len(response) > 4 else 0
            _LOGGER.warning("硬件复位被设备拒绝（异常码 0x%02X）[%s]", code, self.endpoint)
            return False
        if response[1] != FUNCTION_CODE_RESET_ENERGY:
            _LOGGER.warning("硬件复位应答功能码异常 [%s]: %s", self.endpoint, response.hex(" "))
            return False

        _LOGGER.warning(
            "已向设备下发 0x42 硬件复位指令，设备电能计数已归零且不可恢复 [%s]",
            self.endpoint,
        )
        return True

    def info_gather(self, last_data=None):
        """采集设备数据"""
        with self._lock:
            return self._info_gather_locked(last_data)

    def _info_gather_locked(self, last_data=None):
        data = {}
        try:
            if not self._client.connected:
                _LOGGER.debug("重新连接到设备...")
                if not self.connect():
                    self._mark_failure("无法重新连接到设备")
                    return last_data if last_data is not None else data

            result = self.read_input_registers(0, _REGISTER_COUNT)
            if result is not None and hasattr(result, "registers") and len(result.registers) == _REGISTER_COUNT:
                try:
                    registers = result.registers
                    data[SensorDeviceClass.VOLTAGE] = registers[_REG_VOLTAGE] / _DIVISOR_VOLTAGE
                    data[SensorDeviceClass.CURRENT] = (
                        (registers[_REG_CURRENT_H] << 16) + registers[_REG_CURRENT_L]
                    ) / _DIVISOR_CURRENT
                    data[SensorDeviceClass.POWER] = (
                        (registers[_REG_POWER_H] << 16) + registers[_REG_POWER_L]
                    ) / _DIVISOR_POWER
                    data[SensorDeviceClass.ENERGY] = (
                        (registers[_REG_ENERGY_H] << 16) + registers[_REG_ENERGY_L]
                    ) / _DIVISOR_ENERGY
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

"""与 Home Assistant 无关的通用逻辑：Modbus 计算与状态文件的原子写入。

抽出来的目的：这些函数不依赖 HA 运行时，可以直接单测。
注意本模块含文件 I/O（``write_json_atomic``），不只是纯计算。
"""

from __future__ import annotations

import ipaddress
import json
import os
import tempfile
import threading
import time
from contextlib import suppress

# PZEM-004T 硬件复位（0x42）功能码
FUNCTION_CODE_RESET_ENERGY = 0x42
RESET_FRAME_SIZE = 4

# 统计周期
HISTORY_YEAR = "year"
HISTORY_MONTH = "month"
HISTORY_WEEK = "week"
HISTORY_DAY = "day"
HISTORY_TYPES = (HISTORY_DAY, HISTORY_WEEK, HISTORY_MONTH, HISTORY_YEAR)


def crc16(data: bytes) -> int:
    """Modbus RTU CRC16（多项式 0xA001，初值 0xFFFF）"""
    crc = 0xFFFF
    for byte in data:
        crc ^= byte
        for _ in range(8):
            if crc & 1:
                crc = (crc >> 1) ^ 0xA001
            else:
                crc >>= 1
    return crc


def build_reset_energy_frame(slave: int) -> bytes:
    """构造 0x42 复位帧（地址 + 功能码 + CRC，CRC 低字节在前）"""
    body = bytes((slave & 0xFF, FUNCTION_CODE_RESET_ENERGY))
    return body + crc16(body).to_bytes(2, "little")


def is_period_boundary(history_type: str, last_local, current_local) -> bool:
    """判断两个本地时间之间是否跨越了统计周期边界

    周边界按 ISO 周计算，避免跨年时把同一周拆成两周。
    """
    if history_type == HISTORY_DAY:
        return last_local.date() != current_local.date()
    if history_type == HISTORY_WEEK:
        last_iso = last_local.isocalendar()
        current_iso = current_local.isocalendar()
        return (last_iso[0], last_iso[1]) != (current_iso[0], current_iso[1])
    if history_type == HISTORY_MONTH:
        return (last_local.year, last_local.month) != (
            current_local.year,
            current_local.month,
        )
    if history_type == HISTORY_YEAR:
        return last_local.year != current_local.year
    return False


def is_number(value) -> bool:
    """是否为有效数值（排除 bool、None、字符串）"""
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def as_float(value) -> float | None:
    """把外部来源（如手改过的 JSON）的值转成 float，非法则返回 None"""
    if not is_number(value):
        return None
    return float(value)


def device_key(host: str, slave: int) -> str:
    """同一网关可能挂多个从站，重复校验与去重都必须带上从站号"""
    return f"{host}:{slave}"


def udp_addr_matches(addr, host: str, port: int) -> bool:
    """UDP 应答来源校验。

    host 为 IP 字面量时按 **IP 值**比较（同一地址的不同写法，如
    ``::1`` / ``0:0:0:0:0:0:0:1``、``::ffff:192.168.2.14`` / ``192.168.2.14``
    都视为相同），否则按端口比较——域名无法在不做 DNS 查询的前提下校验。
    """
    if not addr or len(addr) < 2:
        return False
    if addr[1] != port:
        return False
    try:
        expected = ipaddress.ip_address(host)
    except ValueError:
        return True
    try:
        actual = ipaddress.ip_address(addr[0])
    except ValueError:
        return False
    # 双栈或 IPv4 映射写法（::ffff:192.168.2.14）统一按 IPv4 比较
    if actual.version == 6 and actual.ipv4_mapped is not None:
        actual = actual.ipv4_mapped
    if expected.version == 6 and expected.ipv4_mapped is not None:
        expected = expected.ipv4_mapped
    return actual == expected


def schema_version_is_newer(value, current: int) -> bool:
    """state.json 的结构版本是否比当前代码更新（数值型才判断）"""
    return is_number(value) and value > current


def energy_delta(state, last_state) -> tuple[float | None, bool]:
    """计算两次读数之间的增量，返回 ``(增量, 是否判定为计数器复位)``

    - 任一读数缺失 → ``(None, False)``，调用方保持原值不动；
    - 读数上升 → 正常差值；
    - 读数下降 → 视为计数器被复位（0x42 或其它主站写入），增量记 0。

    不再尝试识别 32 位回绕：真实回绕需要计数器跑到 429 万 kWh，家用场景不现实，
    而把复位误判成回绕会写入天文数字污染日/周/月/年统计，代价不对称。
    """
    if not is_number(state) or not is_number(last_state):
        return None, False
    if state >= last_state:
        return round(state - last_state, 3), False
    return 0.0, True


_PATH_LOCKS: dict[str, threading.Lock] = {}
_PATH_LOCKS_GUARD = threading.Lock()
_REPLACE_RETRIES = 3
_REPLACE_RETRY_DELAY = 0.05


def _lock_for(path: str) -> threading.Lock:
    """同一路径共用一把锁：Windows 上并发 os.replace 会报 PermissionError"""
    key = os.path.abspath(path)
    with _PATH_LOCKS_GUARD:
        return _PATH_LOCKS.setdefault(key, threading.Lock())


def write_json_atomic(path: str, data: dict) -> None:
    """原子写入 JSON。

    两点缺一不可：

    1. 用 ``mkstemp`` 生成**唯一**临时文件再 ``os.replace``，避免两个写入
       撞同一个 ``.tmp`` 造出损坏 JSON；
    2. 按路径加线程锁并带少量重试——Windows 上并发替换同一目标会抛
       ``PermissionError``（Linux 的 rename 不会），串行化后彻底消除。
    """
    with _lock_for(path):
        directory = os.path.dirname(path) or "."
        os.makedirs(directory, exist_ok=True)
        fd, tmp_path = tempfile.mkstemp(dir=directory, prefix=f"{os.path.basename(path)}.", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fdesc:
                json.dump(data, fdesc, ensure_ascii=False)
                fdesc.flush()
                os.fsync(fdesc.fileno())
            for attempt in range(_REPLACE_RETRIES):
                try:
                    os.replace(tmp_path, path)
                    return
                except PermissionError:
                    if attempt == _REPLACE_RETRIES - 1:
                        raise
                    time.sleep(_REPLACE_RETRY_DELAY)
        except BaseException:
            with suppress(OSError):
                os.unlink(tmp_path)
            raise


def prune_corrupt_backups(directory: str, stem: str, keep: int = 3) -> list[str]:
    """只保留最新的 ``keep`` 份 ``<stem>.corrupt-*`` 备份，返回被删除的文件名。

    隔离出的损坏文件既不参与运行也不该无限堆积；时间戳后缀为 YYYYmmddHHMMSSffffff
    （精确到微秒、定宽），按字典序排序即等同于时间序。
    """
    prefix = f"{stem}.corrupt-"
    try:
        names = sorted(
            (name for name in os.listdir(directory) if name.startswith(prefix)),
            reverse=True,
        )
    except OSError:
        return []
    removed: list[str] = []
    for name in names[keep:]:
        with suppress(OSError):
            os.unlink(os.path.join(directory, name))
            removed.append(name)
    return removed


def parse_state_json(content: str) -> dict | None:
    """解析状态文件内容。

    返回 ``dict`` 表示可用；空内容返回 ``{}``；非法 JSON 或"合法但不是对象"
    （例如 ``[1, 2]``）返回 ``None``，由调用方按损坏处理。
    """
    if not content or not content.strip():
        return {}
    try:
        data = json.loads(content)
    except json.JSONDecodeError:
        return None
    return data if isinstance(data, dict) else None

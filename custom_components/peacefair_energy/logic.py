"""与 Home Assistant 无关的纯计算逻辑。

抽出来的目的：这些函数不依赖 HA 运行时，可以直接单测。
"""
from __future__ import annotations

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


def energy_delta(state, last_state) -> tuple[float | None, bool]:
    """计算两次读数之间的增量，返回 ``(增量, 是否判定为计数器复位)``

    - 任一读数缺失 → ``(None, False)``，调用方保持原值不动；
    - 读数上升 → 正常差值；
    - 读数下降 → 视为计数器被复位（0x42 或其它主站写入），增量记 0。

    不再尝试识别 32 位回绕：真实回绕需要计数器跑到 429 万 kWh，家用场景不现实，
    而把复位误判成回绕会写入天文数字污染日/周/月/年统计，代价不对称。
    """
    if state is None or last_state is None:
        return None, False
    if state >= last_state:
        return round(state - last_state, 3), False
    return 0.0, True

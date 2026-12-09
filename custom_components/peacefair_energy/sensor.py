import asyncio
import logging
import os
from dataclasses import dataclass

import aiofiles
from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
)
from homeassistant.const import (
    STATE_UNKNOWN,
    UnitOfElectricCurrent,
    UnitOfElectricPotential,
    UnitOfEnergy,
    UnitOfFrequency,
    UnitOfPower,
)
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import dt as dt_util

from .const import (
    COORDINATOR,
    DOMAIN,
    ENERGY_OFFSET_KEY,
    ENERGY_SENSOR,
    STATE_SCHEMA_VERSION,
    STORAGE_PATH,
    VERSION,
    make_entity_id,
    sanitize_host,
)
from .logic import (
    HISTORY_DAY,
    HISTORY_MONTH,
    HISTORY_WEEK,
    HISTORY_YEAR,
    as_float,
    energy_delta,
    is_number,
    is_period_boundary,
    parse_state_json,
    prune_corrupt_backups,
    schema_version_is_newer,
    write_json_atomic,
)

_LOGGER = logging.getLogger(__name__)

# 各传感器显示精度
PRECISION_MAP = {
    SensorDeviceClass.VOLTAGE: 1,
    SensorDeviceClass.CURRENT: 3,
    SensorDeviceClass.POWER: 1,
    SensorDeviceClass.ENERGY: 2,
    SensorDeviceClass.FREQUENCY: 1,
    SensorDeviceClass.POWER_FACTOR: 2,
}


@dataclass(frozen=True)
class SensorSpec:
    name: str
    unit: str | None = None
    icon: str | None = None
    state_class: str = "measurement"


@dataclass(frozen=True)
class HistorySpec:
    history_name: str
    real_name: str


HPG_SENSORS = {
    SensorDeviceClass.VOLTAGE: SensorSpec(name="Voltage", unit=UnitOfElectricPotential.VOLT),
    SensorDeviceClass.CURRENT: SensorSpec(name="Current", unit=UnitOfElectricCurrent.AMPERE),
    SensorDeviceClass.POWER: SensorSpec(name="Power", unit=UnitOfPower.WATT),
    SensorDeviceClass.ENERGY: SensorSpec(
        name="Energy", unit=UnitOfEnergy.KILO_WATT_HOUR, state_class="total_increasing"
    ),
    SensorDeviceClass.POWER_FACTOR: SensorSpec(name="Power Factor"),
    SensorDeviceClass.FREQUENCY: SensorSpec(name="Power Frequency", unit=UnitOfFrequency.HERTZ, icon="mdi:current-ac"),
}

HISTORIES = {
    HISTORY_YEAR: HistorySpec(
        history_name="Energy Consumption Last Year",
        real_name="Energy Consumption This Year",
    ),
    HISTORY_MONTH: HistorySpec(
        history_name="Energy Consumption Last Month",
        real_name="Energy Consumption This Month",
    ),
    HISTORY_WEEK: HistorySpec(
        history_name="Energy Consumption Last Week",
        real_name="Energy Consumption This Week",
    ),
    HISTORY_DAY: HistorySpec(
        history_name="Energy Consumption Yesterday",
        real_name="Energy Consumption Today",
    ),
}


# 同目录最多保留的损坏状态文件份数
_CORRUPT_BACKUPS_KEPT = 3
# 状态文件读取的重试次数与间隔（应对杀毒/备份进程造成的瞬时占用）
_READ_ATTEMPTS = 3
_READ_RETRY_DELAY = 0.1


def _quarantine_corrupt_file(path: str) -> str | None:
    """把损坏的状态文件改名留档（同步，需在 executor 中调用）。

    直接丢弃会让累计数据静默归零且无从追查，改名后至少能人工抢救。
    """
    target = f"{path}.corrupt-{dt_util.utcnow().strftime('%Y%m%d%H%M%S%f')}"
    try:
        os.replace(path, target)
    except OSError:
        return None
    pruned = prune_corrupt_backups(os.path.dirname(path), os.path.basename(path), keep=_CORRUPT_BACKUPS_KEPT)
    if pruned:
        _LOGGER.debug("清理过期损坏备份: %s", ", ".join(pruned))
    return target


async def _async_read_state_file(hass, path: str, label: str) -> dict:
    """读取状态文件。

    - 文件不存在（首次安装）→ 空 dict，不算异常；
    - OSError（权限/被占用）→ 只记日志，**不隔离**，避免瞬时故障把完好文件移走；
    - 内容非法或不是 JSON 对象 → 隔离留档后按空数据处理。
    """
    for attempt in range(_READ_ATTEMPTS):
        try:
            async with aiofiles.open(path) as fdesc:
                content = await fdesc.read()
            break
        except FileNotFoundError:
            return {}
        except OSError as e:
            # 权限/被占用往往是瞬时的（杀毒软件、备份进程），短暂重试一次能救回来；
            # 仍失败则明确说明后果：本次按空数据处理，下次成功保存会覆盖原文件。
            if attempt == _READ_ATTEMPTS - 1:
                _LOGGER.warning(
                    "读取 %s 失败（%s）：%s；本次按空数据处理，下一次成功保存会覆盖原文件",
                    label,
                    path,
                    e,
                )
                return {}
            await asyncio.sleep(_READ_RETRY_DELAY)

    data = parse_state_json(content)
    if data is not None:
        return data

    _LOGGER.warning("%s 内容无法解析（%s），按损坏处理", label, path)
    quarantined = await hass.async_add_executor_job(_quarantine_corrupt_file, path)
    if quarantined:
        _LOGGER.warning("%s 已改名留档为 %s；日/周/月/年累计将从 0 重新开始", label, quarantined)
    return {}


def _ensure_storage_dir(storage_dir):
    """确保存储目录存在（同步，需在 executor 中调用）"""
    if os.path.isfile(storage_dir):
        _LOGGER.warning("Storage path %s is a file, removing", storage_dir)
        os.remove(storage_dir)
    os.makedirs(storage_dir, exist_ok=True)


async def async_setup_entry(hass, config_entry, async_add_entities):
    sensors = []
    coordinator = hass.data[config_entry.entry_id][COORDINATOR]
    ident = sanitize_host(coordinator.host)
    updates = {}
    storage_dir = hass.config.path(STORAGE_PATH)
    await hass.async_add_executor_job(_ensure_storage_dir, storage_dir)
    record_file = hass.config.path(os.path.join(STORAGE_PATH, f"{config_entry.entry_id}_state.json"))
    reset_file = hass.config.path(os.path.join(STORAGE_PATH, f"{config_entry.entry_id}_reset.json"))
    json_data = await _async_read_state_file(hass, record_file, "状态文件")
    file_version = json_data.get("schema_version", 0)
    if schema_version_is_newer(file_version, STATE_SCHEMA_VERSION):
        _LOGGER.warning(
            "%s 由更高版本写入（结构版本 %s > %s），可能出现字段不兼容",
            record_file,
            file_version,
            STATE_SCHEMA_VERSION,
        )
    for history_type in HISTORIES:
        state = None
        entry_data = json_data.get(history_type)
        if isinstance(entry_data, dict):
            state = as_float(entry_data.get("history_state"))
        _LOGGER.debug("Load %s history data %s", history_type, state)
        h_sensor = HPGHistorySensor(history_type, SensorDeviceClass.ENERGY, ident, state)
        sensors.append(h_sensor)
        state = None
        last_state = None
        last_time = 0
        if isinstance(entry_data, dict):
            state = as_float(entry_data.get("real_state"))
            last_state = as_float(json_data.get("last_state"))
            last_time = as_float(json_data.get("last_time")) or 0
        r_sensor = HPGRealSensor(history_type, SensorDeviceClass.ENERGY, ident, h_sensor, state, last_state, last_time)
        sensors.append(r_sensor)
        # 保存实体对象本身：软复位/校准服务需要操作这些实例
        updates[history_type] = r_sensor
    energy_offset = as_float(json_data.get(ENERGY_OFFSET_KEY)) or 0.0
    json_data = await _async_read_state_file(hass, reset_file, "复位记录")
    last_reset = as_float(json_data.get("last_reset")) or 0
    for sensor_type in HPG_SENSORS:
        sensor = HPGSensor(coordinator, config_entry.entry_id, sensor_type, ident, updates, last_reset, energy_offset)
        sensors.append(sensor)
        if sensor_type == SensorDeviceClass.ENERGY:
            hass.data.setdefault(DOMAIN, {}).setdefault(ENERGY_SENSOR, []).append(sensor)
    async_add_entities(sensors)


class HPGBaseSensor(SensorEntity):
    def __init__(self, sensor_type, ident):
        self._state = None
        self._sensor_type = sensor_type
        self._device_info = {
            "identifiers": {(DOMAIN, ident)},
            "manufacturer": "Peacefair",
            "model": "PZEM-004T",
            "sw_version": VERSION,
            "name": "Peacefair Energy Monitor",
        }

    @property
    def state(self):
        if self._state is None:
            return STATE_UNKNOWN
        precision = PRECISION_MAP.get(self._sensor_type, 2)
        return round(self._state, precision)

    @property
    def should_poll(self):
        return False

    @property
    def device_info(self):
        return self._device_info

    @property
    def device_class(self):
        return self._sensor_type

    @property
    def unique_id(self):
        return self._unique_id

    @property
    def unit_of_measurement(self):
        return HPG_SENSORS[self._sensor_type].unit

    @property
    def icon(self):
        return HPG_SENSORS[self._sensor_type].icon

    @property
    def state_class(self):
        return HPG_SENSORS[self._sensor_type].state_class


class HPGHistorySensor(HPGBaseSensor):
    def __init__(self, history_type, sensor_type, ident, state):
        super().__init__(sensor_type, ident)
        self._unique_id = f"{DOMAIN}.{ident}_{history_type}_history"
        self.entity_id = make_entity_id(ident, f"{history_type}_history")
        self._history_type = history_type
        self._state = state

    @property
    def name(self):
        return HISTORIES[self._history_type].history_name

    @property
    def state_class(self):
        return "measurement"

    @property
    def history_state(self):
        return self._state

    @property
    def current_state(self):
        """当前周期累计值（供持久化使用）"""
        return self._state

    async def update_state(self, state):
        self._state = state
        self.async_write_ha_state()


class HPGRealSensor(HPGBaseSensor):
    def __init__(self, history_type, sensor_type, ident, history_sensor, state, last_state, last_time):
        super().__init__(sensor_type, ident)
        self._unique_id = f"{DOMAIN}.{ident}_{history_type}_real"
        self.entity_id = make_entity_id(ident, f"{history_type}_real")
        self._history_sensor = history_sensor
        self._history_type = history_type
        self._last_state = last_state
        self._last_time = last_time
        self._state = state

    @property
    def name(self):
        return HISTORIES[self._history_type].real_name

    @property
    def current_state(self):
        """本周期累计值（供持久化与软复位使用）"""
        return self._state

    @property
    def history_state(self):
        """上一周期值：委托给关联的 history 传感器（持久化需要）"""
        return self._history_sensor.history_state

    @property
    def last_state(self):
        return self._last_state

    @property
    def last_time(self):
        return self._last_time

    async def reset_current(self):
        """软复位：本周期累计归零，设备计数与基线不动"""
        self._state = 0.0
        self.async_write_ha_state()

    def reset_baseline(self, value: float = 0.0):
        """硬件复位后重设基线，避免下一轮把 0 误判成回绕"""
        self._last_state = value

    async def update_state(self, cur_time, state):
        if not is_number(state):
            # 读数缺失：保持基线与累计不动，等下一次有效读数再计算
            self.async_write_ha_state()
            return {
                "history_state": self._history_sensor.history_state,
                "real_state": self._state,
            }
        differ, was_reset = energy_delta(state, self._last_state)
        if was_reset:
            _LOGGER.warning(
                "设备电能计数由 %s 降至 %s，按复位处理（本次增量按 0 计）",
                self._last_state,
                state,
            )
        if differ is not None:
            last_local = dt_util.as_local(dt_util.utc_from_timestamp(self._last_time))
            current_local = dt_util.as_local(dt_util.utc_from_timestamp(cur_time))
            if is_period_boundary(self._history_type, last_local, current_local):
                await self._history_sensor.update_state(self._state)
                self._state = differ
            elif self._state is None:
                self._state = differ
            else:
                self._state = self._state + differ
        self._last_time = cur_time
        self._last_state = state
        self.async_write_ha_state()
        return {
            "history_state": self._history_sensor.history_state,
            "real_state": self._state,
        }


class HPGSensor(CoordinatorEntity, HPGBaseSensor):
    def __init__(self, coordinator, entry_id, sensor_type, ident, energy_updates, last_reset, energy_offset=0.0):
        super().__init__(coordinator)
        HPGBaseSensor.__init__(self, sensor_type, ident)
        self._unique_id = f"{DOMAIN}.{ident}_{sensor_type}"
        self.entity_id = make_entity_id(ident, sensor_type)
        self._energy_updates = energy_updates
        self._last_reset = dt_util.utc_from_timestamp(last_reset) if last_reset else None
        self._energy_offset = energy_offset
        self._save_lock = asyncio.Lock()
        self._record_file = os.path.join(STORAGE_PATH, f"{entry_id}_state.json")
        self._reset_file = os.path.join(STORAGE_PATH, f"{entry_id}_reset.json")
        if self._sensor_type == SensorDeviceClass.ENERGY:
            coordinator.set_update(self.async_update_state)

    @property
    def state(self):
        value = (self.coordinator.data or {}).get(self._sensor_type)
        if value is None:
            return STATE_UNKNOWN
        precision = PRECISION_MAP.get(self._sensor_type, 2)
        if self._sensor_type == SensorDeviceClass.ENERGY and self._energy_offset:
            # 显示校准：仅影响“总用电量”的显示值，设备读数与周期累计均不变
            value = max(0.0, value + self._energy_offset)
        return round(value, precision)

    @property
    def name(self):
        return HPG_SENSORS[self._sensor_type].name

    @property
    def period_sensors(self) -> dict:
        """{周期: HPGRealSensor}，供服务层操作"""
        return self._energy_updates or {}

    @property
    def energy_offset(self) -> float:
        return self._energy_offset

    async def async_update_state(self, new_data):
        cur_time = dt_util.utcnow().timestamp()
        energy_value = new_data.get(SensorDeviceClass.ENERGY)
        for real_sensor in self.period_sensors.values():
            await real_sensor.update_state(cur_time, energy_value)
        await self._async_save(self._build_record())

    def _build_record(self) -> dict:
        """构造 state.json 内容。

        ``last_state`` / ``last_time`` 统一取内存基线（传感器的 ``_last_state``），
        而不是本次采集到的原始读数：读数为 None 时基线不应被写成 None，
        否则重启后首轮增量会丢。
        """
        record: dict = {
            "schema_version": STATE_SCHEMA_VERSION,
            ENERGY_OFFSET_KEY: self._energy_offset,
        }
        for real_type, real_sensor in self.period_sensors.items():
            record[real_type] = {
                "history_state": real_sensor.history_state,
                "real_state": real_sensor.current_state,
            }
        baseline = next(iter(self.period_sensors.values()), None)
        if baseline is not None:
            record["last_state"] = baseline.last_state
            record["last_time"] = baseline.last_time
        return record

    async def _async_save(self, json_data):
        async with self._save_lock:
            try:
                await self.hass.async_add_executor_job(
                    write_json_atomic, self.hass.config.path(self._record_file), json_data
                )
            except OSError as e:
                _LOGGER.warning("Error saving %s: %s", self._record_file, e)

    async def _async_save_current(self):
        """把当前内存状态落盘（不重算增量，避免重复累加）"""
        await self._async_save(self._build_record())

    async def async_reset_period(self, period: str = "all") -> list[str]:
        """软复位：把指定周期的“当前累计”归零，设备计数与基线不动"""
        targets = list(self.period_sensors) if period == "all" else [period]
        done = []
        for history_type in targets:
            sensor = self.period_sensors.get(history_type)
            if sensor is None:
                continue
            await sensor.reset_current()
            done.append(history_type)
        if done:
            await self._async_save_current()
            _LOGGER.warning("软复位完成（仅清本地累计，设备计数不变）：%s", ", ".join(done))
        return done

    async def async_reset_after_device_reset(self):
        """硬件复位成功后的本地处理：清周期累计、重设基线、清掉校准偏移"""
        for sensor in self.period_sensors.values():
            await sensor.reset_current()
            sensor.reset_baseline(0.0)
        # 设备已从 0 重新计量，原有校准偏移不再有意义
        self._energy_offset = 0.0
        new_data = {**(self.coordinator.data or {}), SensorDeviceClass.ENERGY: 0.0}
        self.coordinator.async_set_updated_data(new_data)
        await self._async_save_current()

    async def async_set_energy(self, value: float) -> float:
        """显示校准：让总用电量显示为 value，返回实际生效的偏移量"""
        raw = (self.coordinator.data or {}).get(SensorDeviceClass.ENERGY)
        if raw is None:
            raise ServiceValidationError("当前没有有效读数，无法校准；请确认设备通信正常后重试")
        self._energy_offset = round(value - raw, 3)
        self.async_write_ha_state()
        await self._async_save_current()
        _LOGGER.warning(
            "显示校准已生效：设备读数 %.3f kWh，显示 %.3f kWh，偏移 %+.3f kWh",
            raw,
            value,
            self._energy_offset,
        )
        return self._energy_offset

    @property
    def extra_state_attributes(self):
        """仅总用电量暴露校准相关指标，便于排查显示与设备读数不一致"""
        if self._sensor_type != SensorDeviceClass.ENERGY:
            return {}
        return {
            "device_energy": (self.coordinator.data or {}).get(SensorDeviceClass.ENERGY),
            "energy_offset": self._energy_offset,
            "last_reset": self._last_reset.isoformat() if self._last_reset else None,
        }

    async def async_reset(self):
        self._last_reset = dt_util.utcnow()
        json_data = {"last_reset": self._last_reset.timestamp()}
        _LOGGER.debug("Energy reset")
        try:
            await self.hass.async_add_executor_job(
                write_json_atomic, self.hass.config.path(self._reset_file), json_data
            )
        except OSError as e:
            _LOGGER.warning("Error saving %s: %s", self._reset_file, e)

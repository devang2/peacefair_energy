from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
)
from homeassistant.const import (
    STATE_UNKNOWN,
    UnitOfElectricPotential,
    UnitOfElectricCurrent,
    UnitOfPower,
    UnitOfEnergy,
    UnitOfFrequency
)
from .const import (
    DOMAIN,
    COORDINATOR,
    ENERGY_SENSOR,
    ENERGY_OFFSET_KEY,
    VERSION,
    STORAGE_PATH,
    sanitize_host,
    make_entity_id,
)
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.helpers.json import save_json
from homeassistant.exceptions import ServiceValidationError
from homeassistant.util import dt as dt_util
from dataclasses import dataclass
import logging
import os
import aiofiles
import json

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
    SensorDeviceClass.VOLTAGE: SensorSpec(
        name="Voltage", unit=UnitOfElectricPotential.VOLT
    ),
    SensorDeviceClass.CURRENT: SensorSpec(
        name="Current", unit=UnitOfElectricCurrent.AMPERE
    ),
    SensorDeviceClass.POWER: SensorSpec(
        name="Power", unit=UnitOfPower.WATT
    ),
    SensorDeviceClass.ENERGY: SensorSpec(
        name="Energy", unit=UnitOfEnergy.KILO_WATT_HOUR, state_class="total_increasing"
    ),
    SensorDeviceClass.POWER_FACTOR: SensorSpec(
        name="Power Factor"
    ),
    SensorDeviceClass.FREQUENCY: SensorSpec(
        name="Power Frequency", unit=UnitOfFrequency.HERTZ, icon="hass:current-ac"
    ),
}

HISTORY_YEAR = "year"
HISTORY_MONTH = "month"
HISTORY_WEEK = "week"
HISTORY_DAY = "day"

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
    # 读取历史记录文件
    try:
        async with aiofiles.open(record_file, mode="r") as fdesc:
            content = await fdesc.read()
            json_data = json.loads(content) if content else {}
    except FileNotFoundError:
        json_data = {}
    except (OSError, json.JSONDecodeError) as e:
        _LOGGER.warning("Error reading %s: %s", record_file, e)
        json_data = {}
    for history_type in HISTORIES:
        state = None
        if history_type in json_data:
            state = json_data[history_type].get("history_state")
        _LOGGER.debug("Load %s history data %s", history_type, state)
        h_sensor = HPGHistorySensor(history_type, SensorDeviceClass.ENERGY, ident, state)
        sensors.append(h_sensor)
        state = None
        last_state = None
        last_time = 0
        if history_type in json_data:
            state = json_data[history_type].get("real_state")
            last_state = json_data.get("last_state")
            last_time = json_data.get("last_time", 0)
        r_sensor = HPGRealSensor(history_type, SensorDeviceClass.ENERGY, ident, h_sensor, state, last_state, last_time)
        sensors.append(r_sensor)
        # 保存实体对象本身：软复位/校准服务需要操作这些实例
        updates[history_type] = r_sensor
    energy_offset = json_data.get(ENERGY_OFFSET_KEY, 0.0) or 0.0
    # 读取reset文件
    try:
        async with aiofiles.open(reset_file, mode="r") as fdesc:
            content = await fdesc.read()
            json_data = json.loads(content) if content else {}
    except FileNotFoundError:
        json_data = {}
    except (OSError, json.JSONDecodeError) as e:
        _LOGGER.warning("Error reading %s: %s", reset_file, e)
        json_data = {}
    last_reset = json_data.get("last_reset", 0)
    for sensor_type in HPG_SENSORS:
        sensor = HPGSensor(
            coordinator, config_entry.entry_id, sensor_type, ident, updates, last_reset, energy_offset
        )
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
            "name": "Peacefair Energy Monitor"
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

    def _is_period_boundary(self, last_local, current_local):
        """判断是否跨越了统计周期边界"""
        if self._history_type == HISTORY_DAY:
            return last_local.day != current_local.day
        if self._history_type == HISTORY_WEEK:
            last_iso = last_local.isocalendar()
            current_iso = current_local.isocalendar()
            return (last_iso[0], last_iso[1]) != (current_iso[0], current_iso[1])
        if self._history_type == HISTORY_MONTH:
            return last_local.month != current_local.month
        if self._history_type == HISTORY_YEAR:
            return last_local.year != current_local.year
        return False

    async def update_state(self, cur_time, state):
        if state is not None and self._last_state is not None:
            last_dt = dt_util.utc_from_timestamp(self._last_time)
            current_dt = dt_util.utc_from_timestamp(cur_time)
            last_local = dt_util.as_local(last_dt)
            current_local = dt_util.as_local(current_dt)
            if state >= self._last_state:
                differ = round(state - self._last_state, 3)
            else:
                # 读数下降：可能是 32 位回绕，也可能是设备计数被复位
                # （0x42 硬件复位或其它主站写入）。二者仅凭单次读数无法区分，
                # 但代价极不对称：
                #   - 把复位误判成回绕 → 会写入几十万 kWh，污染日/周/月/年统计；
                #   - 把回绕误判成复位 → 只丢一个轮询周期的增量（约 0.005 kWh）。
                # 因此统一按“复位”处理：本次增量计 0，以新读数作为基线。
                differ = 0.0
                _LOGGER.warning(
                    "设备电能计数由 %s 降至 %s，按复位处理（本次增量按 0 计）",
                    self._last_state, state,
                )
            if self._is_period_boundary(last_local, current_local):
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
            "real_state": self._state
        }


class HPGSensor(CoordinatorEntity, HPGBaseSensor):
    def __init__(self, coordinator, entry_id, sensor_type, ident, energy_updates, last_reset, energy_offset=0.0):
        super().__init__(coordinator)
        HPGBaseSensor.__init__(self, sensor_type, ident)
        self._unique_id = f"{DOMAIN}.{ident}_{sensor_type}"
        self.entity_id = make_entity_id(ident, sensor_type)
        self._energy_updates = energy_updates
        self._last_reset = dt_util.utc_from_timestamp(last_reset)
        self._energy_offset = energy_offset
        self._record_file = os.path.join(STORAGE_PATH, f"{entry_id}_state.json")
        self._reset_file = os.path.join(STORAGE_PATH, f"{entry_id}_reset.json")
        if self._sensor_type == SensorDeviceClass.ENERGY:
            coordinator.set_update(self.async_update_state)

    @property
    def state(self):
        value = self.coordinator.data.get(self._sensor_type)
        if value is None:
            return STATE_UNKNOWN
        precision = PRECISION_MAP.get(self._sensor_type, 2)
        if self._sensor_type == SensorDeviceClass.ENERGY and self._energy_offset:
            # 显示校准：仅影响“总用电量”的显示值，设备读数与周期累计均不变
            value = value + self._energy_offset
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
        json_data = {
            "last_time": cur_time,
            "last_state": energy_value,
            ENERGY_OFFSET_KEY: self._energy_offset,
        }
        if self._energy_updates is not None:
            for real_type, real_sensor in self._energy_updates.items():
                json_data[real_type] = await real_sensor.update_state(cur_time, energy_value)
            await self._async_save(json_data)

    async def _async_save(self, json_data):
        try:
            await self.hass.async_add_executor_job(
                save_json, self.hass.config.path(self._record_file), json_data
            )
        except OSError as e:
            _LOGGER.warning("Error saving %s: %s", self._record_file, e)

    async def _async_save_current(self):
        """把当前内存状态落盘（不重算增量，避免重复累加）"""
        json_data = {ENERGY_OFFSET_KEY: self._energy_offset}
        for real_type, real_sensor in self.period_sensors.items():
            json_data[real_type] = {
                "history_state": real_sensor.history_state,
                "real_state": real_sensor.current_state,
            }
        last = next(iter(self.period_sensors.values()), None)
        if last is not None:
            json_data["last_state"] = last.last_state
            json_data["last_time"] = last.last_time
        await self._async_save(json_data)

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
        raw = self.coordinator.data.get(SensorDeviceClass.ENERGY)
        if raw is None:
            raise ServiceValidationError(
                "当前没有有效读数，无法校准；请确认设备通信正常后重试"
            )
        self._energy_offset = round(value - raw, 3)
        self.async_write_ha_state()
        await self._async_save_current()
        _LOGGER.warning(
            "显示校准已生效：设备读数 %.3f kWh，显示 %.3f kWh，偏移 %+.3f kWh",
            raw, value, self._energy_offset,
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
        }

    async def async_reset(self):
        self._last_reset = dt_util.now()
        json_data = {"last_reset": self._last_reset.timestamp()}
        _LOGGER.debug("Energy reset")
        try:
            await self.hass.async_add_executor_job(
                save_json, self.hass.config.path(self._reset_file), json_data
            )
        except OSError as e:
            _LOGGER.warning("Error saving %s: %s", self._reset_file, e)

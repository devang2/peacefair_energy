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
    VERSION,
    STORAGE_PATH,
    sanitize_host,
    make_entity_id,
)
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.helpers.json import save_json
from homeassistant.util import dt as dt_util
from dataclasses import dataclass
import logging
import os
import aiofiles
import json

_LOGGER = logging.getLogger(__name__)

# 32 位能量计数器最大值（PZEM-004T 寄存器精度 0.001 kWh）
_MAX_ENERGY = 4294967.295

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
        updates[history_type] = r_sensor.update_state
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
        sensor = HPGSensor(coordinator, config_entry.entry_id, sensor_type, ident, updates, last_reset)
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
                # 计数器回绕：32 位溢出差值
                differ = round(_MAX_ENERGY - self._last_state + state, 3)
                _LOGGER.warning(
                    "Energy counter wrapped from %s to %s, calculated delta: %s kWh",
                    self._last_state, state, differ,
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
    def __init__(self, coordinator, entry_id, sensor_type, ident, energy_updates, last_reset):
        super().__init__(coordinator)
        HPGBaseSensor.__init__(self, sensor_type, ident)
        self._unique_id = f"{DOMAIN}.{ident}_{sensor_type}"
        self.entity_id = make_entity_id(ident, sensor_type)
        self._energy_updates = energy_updates
        self._last_reset = dt_util.utc_from_timestamp(last_reset)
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
        return round(value, precision)

    @property
    def name(self):
        return HPG_SENSORS[self._sensor_type].name

    async def async_update_state(self, new_data):
        cur_time = dt_util.utcnow().timestamp()
        energy_value = new_data.get(SensorDeviceClass.ENERGY)
        json_data = {"last_time": cur_time, "last_state": energy_value}
        if self._energy_updates is not None:
            for real_type in self._energy_updates:
                json_data[real_type] = await self._energy_updates[real_type](cur_time, energy_value)
            try:
                await self.hass.async_add_executor_job(
                    save_json, self.hass.config.path(self._record_file), json_data
                )
            except OSError as e:
                _LOGGER.warning("Error saving %s: %s", self._record_file, e)

    @property
    def extra_state_attributes(self):
        return {}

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

import logging
import os
from contextlib import suppress
from datetime import timedelta

import homeassistant.helpers.config_validation as cv
import voluptuous as vol
from homeassistant.components.sensor import SensorDeviceClass
from homeassistant.const import (
    ATTR_ENTITY_ID,
    CONF_HOST,
    CONF_PORT,
    CONF_PROTOCOL,
    CONF_SCAN_INTERVAL,
    CONF_SLAVE,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator

from .const import (
    CONF_ALLOW_DEVICE_RESET,
    COORDINATOR,
    DEFAULT_ALLOW_DEVICE_RESET,
    DEFAULT_SCAN_INTERVAL,
    DEVICES,
    DOMAIN,
    ENERGY_SENSOR,
    PLATFORMS,
    PROTOCOLS,
    STORAGE_PATH,
    make_entity_id,
    sanitize_host,
)
from .logic import device_key
from .modbus import ModbusHub

SERVICE_RESET_ENERGY = "reset_energy"
SERVICE_RESET_DEVICE = "reset_device_energy_danger"
SERVICE_SET_ENERGY = "set_energy"

ATTR_PERIOD = "period"
ATTR_CONFIRM = "confirm"
ATTR_VALUE = "value"

PERIOD_ALL = "all"
VALID_PERIODS = (PERIOD_ALL, "day", "week", "month", "year")

RESET_ENERGY_SCHEMA = vol.Schema(
    {
        vol.Required(ATTR_ENTITY_ID): cv.entity_id,
        vol.Optional(ATTR_PERIOD, default=PERIOD_ALL): vol.In(VALID_PERIODS),
    }
)

RESET_DEVICE_SCHEMA = vol.Schema(
    {
        vol.Required(ATTR_ENTITY_ID): cv.entity_id,
        vol.Required(ATTR_CONFIRM): cv.boolean,
    }
)

SET_ENERGY_SCHEMA = vol.Schema(
    {
        vol.Required(ATTR_ENTITY_ID): cv.entity_id,
        # 上限取 32 位电能寄存器的满量程（kWh）。注意这只是防呆，不是设备量程：
        # PZEM-004T V3.0 实际计量范围约 9999.99 kWh，校准值超出没有意义但也不阻断
        vol.Required(ATTR_VALUE): vol.All(vol.Coerce(float), vol.Range(min=0, max=4294967)),
    }
)

_LOGGER = logging.getLogger(__name__)


def _find_energy_sensor(hass: HomeAssistant, entity_id: str):
    """按 entity_id 找到总电量传感器实例"""
    energy_sensors = hass.data.get(DOMAIN, {}).get(ENERGY_SENSOR, [])
    return next((sensor for sensor in energy_sensors if sensor.entity_id == entity_id), None)


async def async_setup(hass: HomeAssistant, hass_config: dict):
    """设置集成"""
    hass.data.setdefault(DOMAIN, {})

    async def service_soft_reset(service):
        """软复位：只清本地周期累计，设备计数不动"""
        sensor = _find_energy_sensor(hass, service.data[ATTR_ENTITY_ID])
        if sensor is None:
            raise ServiceValidationError(f"未找到总用电量实体：{service.data[ATTR_ENTITY_ID]}")
        period = service.data.get(ATTR_PERIOD, PERIOD_ALL)
        done = await sensor.async_reset_period(period)
        if not done:
            raise ServiceValidationError(f"没有可复位的周期：{period}")

    async def service_device_reset(service):
        """硬件复位：下发 0x42，设备电能计数清零，不可恢复"""
        sensor = _find_energy_sensor(hass, service.data[ATTR_ENTITY_ID])
        if sensor is None:
            raise ServiceValidationError(f"未找到总用电量实体：{service.data[ATTR_ENTITY_ID]}")
        entry = sensor.coordinator.config_entry
        if not entry.options.get(CONF_ALLOW_DEVICE_RESET, DEFAULT_ALLOW_DEVICE_RESET):
            raise ServiceValidationError(
                "硬件复位未启用：请先在集成选项里打开“允许设备级复位”，该操作会永久清零设备电能计数且无法恢复"
            )
        if service.data.get(ATTR_CONFIRM) is not True:
            raise ServiceValidationError("硬件复位需要显式确认：请在服务数据中传入 confirm: true")

        ok = await sensor.coordinator.async_reset_device_energy()
        if not ok:
            raise ServiceValidationError("设备未响应复位指令，操作已中止，本地数据未做任何修改")
        await sensor.async_reset_after_device_reset()
        await sensor.async_reset()

    async def service_set_energy(service):
        """显示校准：只改“总用电量”的显示值，不改设备读数"""
        sensor = _find_energy_sensor(hass, service.data[ATTR_ENTITY_ID])
        if sensor is None:
            raise ServiceValidationError(f"未找到总用电量实体：{service.data[ATTR_ENTITY_ID]}")
        offset = await sensor.async_set_energy(service.data[ATTR_VALUE])
        _LOGGER.info("显示校准偏移量：%+.3f kWh", offset)

    for service_name, handler, schema in (
        (SERVICE_RESET_ENERGY, service_soft_reset, RESET_ENERGY_SCHEMA),
        (SERVICE_RESET_DEVICE, service_device_reset, RESET_DEVICE_SCHEMA),
        (SERVICE_SET_ENERGY, service_set_energy, SET_ENERGY_SCHEMA),
    ):
        if not hass.services.has_service(DOMAIN, service_name):
            hass.services.async_register(DOMAIN, service_name, handler, schema=schema)

    return True


async def async_setup_entry(hass: HomeAssistant, config_entry):
    """设置配置条目"""
    config = config_entry.data
    protocol = PROTOCOLS[config[CONF_PROTOCOL]]
    host = config[CONF_HOST]
    port = config[CONF_PORT]
    slave = config[CONF_SLAVE]
    scan_interval = config_entry.options.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL)

    devices = hass.data.setdefault(DOMAIN, {}).setdefault(DEVICES, [])
    key = device_key(host, slave)
    if key not in devices:
        # setup 失败重试时不能重复登记，否则删除条目后仍会误报“设备已存在”
        devices.append(key)
    hass.data.setdefault(config_entry.entry_id, {})

    coordinator = PeacefairCoordinator(hass, config_entry, protocol, host, port, slave, scan_interval)
    hass.data[config_entry.entry_id][COORDINATOR] = coordinator
    await coordinator.async_config_entry_first_refresh()

    await hass.config_entries.async_forward_entry_setups(config_entry, PLATFORMS)
    # 选项变更由 OptionsFlowWithReload 自动触发条目重载，
    # 因此不再注册 update listener（两者共存会被 HA 判为错误，
    # 且 listener 里改 update_interval 不会立即重排定时器）。
    return True


def _cleanup_storage_files(record_file, reset_file, storage_path):
    """清理存储文件（同步，需在 executor 中调用）"""
    for path in (record_file, reset_file):
        with suppress(FileNotFoundError):
            os.remove(path)
    with suppress(OSError):
        if not os.listdir(storage_path):
            os.rmdir(storage_path)


async def async_unload_entry(hass: HomeAssistant, config_entry):
    """卸载配置条目"""
    for platform in PLATFORMS:
        await hass.config_entries.async_forward_entry_unload(config_entry, platform)

    # 关闭 Modbus 连接（setup 半途失败时条目数据可能不存在，避免 KeyError）
    entry_data = hass.data.get(config_entry.entry_id, {})
    coordinator = entry_data.get(COORDINATOR)
    if coordinator is not None:
        await hass.async_add_executor_job(coordinator.close)

    domain_data = hass.data.get(DOMAIN, {})
    ident = sanitize_host(config_entry.data[CONF_HOST])
    energy_sensors = domain_data.get(ENERGY_SENSOR, [])
    energy_sensor = next(
        (sensor for sensor in energy_sensors if sensor.entity_id == make_entity_id(ident, SensorDeviceClass.ENERGY)),
        None,
    )
    if energy_sensor is not None:
        energy_sensors.remove(energy_sensor)

    key = device_key(config_entry.data[CONF_HOST], config_entry.data[CONF_SLAVE])
    if key in domain_data.get(DEVICES, []):
        domain_data[DEVICES].remove(key)

    hass.data.pop(config_entry.entry_id, None)

    # 注意：此处不清理 .storage 下的状态文件。
    # 卸载会发生在「重载集成 / 禁用集成 / 修改选项」时，若在这里删除 state.json，
    # 日/周/月/年累计和历史数据会被清空（上游 issue #4、#8、#5 的共同原因）。
    # 真正的清理由 async_remove_entry 在「删除集成条目」时执行。
    return True


async def async_remove_entry(hass: HomeAssistant, config_entry):
    """删除配置条目时才清理存储文件"""
    storage_path = hass.config.path(STORAGE_PATH)
    record_file = hass.config.path(os.path.join(STORAGE_PATH, f"{config_entry.entry_id}_state.json"))
    reset_file = hass.config.path(os.path.join(STORAGE_PATH, f"{config_entry.entry_id}_reset.json"))
    await hass.async_add_executor_job(_cleanup_storage_files, record_file, reset_file, storage_path)


class PeacefairCoordinator(DataUpdateCoordinator):
    """Peacefair 能源监控协调器"""

    def __init__(self, hass, config_entry, protocol, host, port, slave, scan_interval):
        super().__init__(
            hass, _LOGGER, name=DOMAIN, config_entry=config_entry, update_interval=timedelta(seconds=scan_interval)
        )
        self._updates = None
        self._host = host
        self._hub = ModbusHub(protocol, host, port, slave)

    @property
    def host(self):
        return self._host

    @property
    def hub_diagnostics(self) -> dict:
        """Modbus 通信层状态快照"""
        return self._hub.diagnostics()

    def close(self):
        """关闭 Modbus 连接（同步，需在 executor 中调用）"""
        self._hub.close()

    async def async_reset_device_energy(self) -> bool:
        """下发 0x42 硬件复位指令，返回设备是否正常应答"""
        return await self.hass.async_add_executor_job(self._hub.reset_device_energy)

    def set_update(self, update):
        """设置更新回调"""
        self._updates = update

    async def _async_update_data(self):
        """异步更新数据"""
        data = self.data or {}
        data_update = await self.hass.async_add_executor_job(self._hub.info_gather, data)
        if data_update:
            _LOGGER.debug("Got Data %s", data_update)
            if data_update != data and self._updates is not None:
                await self._updates(data_update)
            return data_update
        if data:
            _LOGGER.warning("Data fetch failed, using previous data")
        return data

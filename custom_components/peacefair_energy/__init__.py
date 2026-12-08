import logging
import homeassistant.helpers.config_validation as cv
import voluptuous as vol
import os
from datetime import timedelta
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator
from homeassistant.core import HomeAssistant
from .const import(
    DOMAIN,
    COORDINATOR,
    DEFAULT_SCAN_INTERVAL,
    ENERGY_SENSOR,
    UN_SUBSCRIPT,
    DEVICES,
    PROTOCOLS,
    STORAGE_PATH,
    PLATFORMS,
    sanitize_host,
    make_entity_id,
    is_modbus_success,
)

from homeassistant.const import (
    CONF_PROTOCOL,
    CONF_SCAN_INTERVAL,
    CONF_HOST,
    CONF_PORT,
    CONF_SLAVE,
    ATTR_ENTITY_ID
)

from homeassistant.components.sensor import (
    SensorDeviceClass
)

from .modbus import ModbusHub

SERVICE_RESET_ENERGY = "reset_energy"

RESET_ENERGY_SCHEMA = vol.Schema(
    {
        vol.Required(ATTR_ENTITY_ID): cv.entity_id
    }
)

_LOGGER = logging.getLogger(__name__)


async def update_listener(hass, config_entry):
    """配置更新监听器"""
    scan_interval = config_entry.options.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL)
    coordinator = hass.data[config_entry.entry_id][COORDINATOR]
    coordinator.update_interval = timedelta(seconds=scan_interval)


async def async_setup(hass: HomeAssistant, hass_config: dict):
    """设置集成"""
    hass.data.setdefault(DOMAIN, {})

    async def service_handle(service):
        """服务处理器"""
        entity_id = service.data[ATTR_ENTITY_ID]
        if ENERGY_SENSOR not in hass.data[DOMAIN]:
            _LOGGER.warning("No energy_sensor found in hass.data[DOMAIN], service ignored.")
            return
        energy_sensors = hass.data[DOMAIN][ENERGY_SENSOR]
        energy_sensor = next(
            (sensor for sensor in energy_sensors if sensor.entity_id == entity_id),
            None,
        )
        if energy_sensor is None:
            _LOGGER.warning("Energy sensor with entity_id '%s' not found", entity_id)
            return

        coordinator = energy_sensor.coordinator
        await coordinator.reset_energy()
        await energy_sensor.async_reset()

    if not hass.services.has_service(DOMAIN, SERVICE_RESET_ENERGY):
        hass.services.async_register(
            DOMAIN,
            SERVICE_RESET_ENERGY,
            service_handle,
            schema=RESET_ENERGY_SCHEMA,
        )

    return True


async def async_setup_entry(hass: HomeAssistant, config_entry):
    """设置配置条目"""
    config = config_entry.data
    protocol = PROTOCOLS[config[CONF_PROTOCOL]]
    host = config[CONF_HOST]
    port = config[CONF_PORT]
    slave = config[CONF_SLAVE]
    scan_interval = config_entry.options.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL)
    
    hass.data.setdefault(DOMAIN, {}).setdefault(DEVICES, []).append(host)
    hass.data.setdefault(config_entry.entry_id, {})
    
    coordinator = PeacefairCoordinator(hass, config_entry, protocol, host, port, slave, scan_interval)
    hass.data[config_entry.entry_id][COORDINATOR] = coordinator
    await coordinator.async_config_entry_first_refresh()

    await hass.config_entries.async_forward_entry_setups(config_entry, PLATFORMS)
    hass.data[config_entry.entry_id][UN_SUBSCRIPT] = config_entry.add_update_listener(update_listener)

    return True


def _cleanup_storage_files(record_file, reset_file, storage_path):
    """清理存储文件（同步，需在 executor 中调用）"""
    for path in (record_file, reset_file):
        try:
            os.remove(path)
        except FileNotFoundError:
            pass
    try:
        if not os.listdir(storage_path):
            os.rmdir(storage_path)
    except OSError:
        pass


async def async_unload_entry(hass: HomeAssistant, config_entry):
    """卸载配置条目"""
    for platform in PLATFORMS:
        await hass.config_entries.async_forward_entry_unload(config_entry, platform)

    # 关闭 Modbus 连接
    coordinator = hass.data[config_entry.entry_id].get(COORDINATOR)
    if coordinator is not None:
        await hass.async_add_executor_job(coordinator.close)

    ident = sanitize_host(config_entry.data[CONF_HOST])
    if ENERGY_SENSOR in hass.data[DOMAIN]:
        energy_sensors = hass.data[DOMAIN][ENERGY_SENSOR]
        energy_sensor = next(
            (sensor for sensor in energy_sensors if sensor.entity_id == make_entity_id(ident, SensorDeviceClass.ENERGY)),
            None,
        )
        if energy_sensor is not None and energy_sensor in energy_sensors:
            energy_sensors.remove(energy_sensor)

    host = config_entry.data[CONF_HOST]
    if host in hass.data[DOMAIN].get(DEVICES, []):
        hass.data[DOMAIN][DEVICES].remove(host)

    unsub = hass.data[config_entry.entry_id].get(UN_SUBSCRIPT)
    if unsub is not None:
        unsub()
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
    await hass.async_add_executor_job(
        _cleanup_storage_files, record_file, reset_file, storage_path
    )


class PeacefairCoordinator(DataUpdateCoordinator):
    """Peacefair 能源监控协调器"""

    def __init__(self, hass, config_entry, protocol, host, port, slave, scan_interval):
        super().__init__(
            hass,
            _LOGGER,
            name=DOMAIN,
            config_entry=config_entry,
            update_interval=timedelta(seconds=scan_interval)
        )
        self._updates = None
        self._host = host
        self._hub = ModbusHub(protocol, host, port, slave)

    @property
    def host(self):
        return self._host

    def close(self):
        """关闭 Modbus 连接（同步，需在 executor 中调用）"""
        self._hub.close()

    async def reset_energy(self):
        """重置电能计数"""
        result = await self.hass.async_add_executor_job(self._hub.reset_energy)
        if not is_modbus_success(result):
            _LOGGER.warning("Reset energy Modbus call failed (result: %s), performing local reset", result)
        new_data = {**(self.data or {}), SensorDeviceClass.ENERGY: 0.0}
        self.async_set_updated_data(new_data)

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

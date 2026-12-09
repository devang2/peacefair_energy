import logging

import homeassistant.helpers.config_validation as cv
import voluptuous as vol
from homeassistant import config_entries
from homeassistant.const import (
    CONF_HOST,
    CONF_PORT,
    CONF_PROTOCOL,
    CONF_SCAN_INTERVAL,
    CONF_SLAVE,
)
from homeassistant.core import callback

from .const import (
    CONF_ALLOW_DEVICE_RESET,
    DEFAULT_ALLOW_DEVICE_RESET,
    DEFAULT_PORT,
    DEFAULT_PROTOCOL,
    DEFAULT_SCAN_INTERVAL,
    DEFAULT_SLAVE,
    DEVICES,
    DOMAIN,
    PROTOCOLS,
)
from .logic import device_key

_LOGGER = logging.getLogger(__name__)

STEP_USER_DATA_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_PROTOCOL, default=DEFAULT_PROTOCOL): vol.In(PROTOCOLS.keys()),
        vol.Required(CONF_HOST): vol.All(str, vol.Length(min=1)),
        vol.Required(CONF_PORT, default=DEFAULT_PORT): vol.All(vol.Coerce(int), vol.Range(min=1, max=65535)),
        vol.Required(CONF_SLAVE, default=DEFAULT_SLAVE): vol.All(vol.Coerce(int), vol.Range(min=1, max=247)),
    }
)


class ConfigFlow(config_entries.ConfigFlow, domain=DOMAIN):
    async def async_step_user(self, user_input=None):
        errors = {}
        if user_input is not None:
            key = device_key(user_input[CONF_HOST], user_input[CONF_SLAVE])
            if (
                DOMAIN in self.hass.data
                and DEVICES in self.hass.data[DOMAIN]
                and key in self.hass.data[DOMAIN][DEVICES]
            ):
                errors["base"] = "device_exist"
            else:
                return self.async_create_entry(title=user_input[CONF_HOST], data=user_input)
        return self.async_show_form(
            step_id="user",
            data_schema=STEP_USER_DATA_SCHEMA,
            errors=errors or None,
        )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry=None):
        # HA 2024.11 起 config_entry 由框架注入到 self.config_entry，构造函数不再接收；
        # 2025.12 移除的是旧的 OptionsFlow._config_entry 兼容属性。
        # 此处传参会在打开选项页时报 500 Internal Server Error。
        return OptionsFlowHandler()


class OptionsFlowHandler(config_entries.OptionsFlowWithReload):
    """选项流程。

    继承 ``OptionsFlowWithReload``：保存后由 HA 自动重载配置条目，
    新的采集间隔立即生效（旧做法是在 update listener 里改 ``update_interval``，
    既不会重排定时器，也会与 HA 2026.12 的规则冲突）。
    """

    async def async_step_init(self, user_input=None):

        if user_input is not None:
            return self.async_create_entry(title="", data=user_input)

        scan_interval = self.config_entry.options.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL)
        allow_device_reset = self.config_entry.options.get(CONF_ALLOW_DEVICE_RESET, DEFAULT_ALLOW_DEVICE_RESET)

        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema(
                {
                    vol.Optional(
                        CONF_SCAN_INTERVAL,
                        default=scan_interval,
                    ): vol.All(vol.Coerce(int), vol.Range(min=5, max=3600)),
                    # 硬件复位（0x42）的开关，默认关闭；开启后仍需服务参数 confirm: true
                    vol.Optional(
                        CONF_ALLOW_DEVICE_RESET,
                        default=allow_device_reset,
                    ): cv.boolean,
                }
            ),
        )

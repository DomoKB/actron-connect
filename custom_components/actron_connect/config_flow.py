"""Config flow and options flow for Actron Connect."""

from __future__ import annotations

from typing import Any, Dict

import voluptuous as vol

from homeassistant.config_entries import ConfigEntry, ConfigFlow, ConfigFlowResult, OptionsFlow
from homeassistant.const import CONF_NAME, CONF_PASSWORD, CONF_SCAN_INTERVAL
from homeassistant.core import callback
from homeassistant.helpers import aiohttp_client
from homeassistant.helpers.selector import (
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)

from .api import ActronApi, ActronAuthError, ActronConnectionError, normalize_host, parse_zone_names
from .const import (
    CONF_BASE_URL,
    CONF_CONNECTION_MODE,
    CONF_EMAIL,
    CONF_LOCAL_HOST,
    CONF_NINJA_HOST,
    CONF_ZONE_COUNT,
    CONF_ZONE_NAMES,
    DEFAULT_BASE_URL,
    DEFAULT_LOCAL_SCAN_INTERVAL,
    DEFAULT_NAME,
    DEFAULT_NINJA_HOST,
    DEFAULT_SCAN_INTERVAL,
    DEFAULT_ZONE_COUNT,
    DOMAIN,
    MAX_SCAN_INTERVAL,
    MAX_ZONES,
    MIN_SCAN_INTERVAL,
    MODE_CLOUD,
    MODE_LOCAL,
)


def _format_zone_names(names: Any) -> str:
    return ", ".join(parse_zone_names(names))


class ActronConnectConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for Actron Connect."""

    VERSION = 1

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        """Return the options flow handler."""
        return ActronConnectOptionsFlow()

    async def async_step_user(self, user_input: Dict[str, Any] | None = None) -> ConfigFlowResult:
        """Choose between Local LAN (recommended) and legacy Cloud mode."""
        if user_input is not None:
            mode = user_input[CONF_CONNECTION_MODE]
            if mode == MODE_CLOUD:
                return await self.async_step_cloud()
            return await self.async_step_local()

        schema = vol.Schema(
            {
                vol.Required(CONF_CONNECTION_MODE, default=MODE_LOCAL): SelectSelector(
                    SelectSelectorConfig(
                        options=[MODE_LOCAL, MODE_CLOUD],
                        mode=SelectSelectorMode.LIST,
                        translation_key="connection_mode",
                    )
                ),
            }
        )
        return self.async_show_form(step_id="user", data_schema=schema)

    async def async_step_local(self, user_input: Dict[str, Any] | None = None) -> ConfigFlowResult:
        """Configure direct local LAN HTTP control against the Actron Connect Wi-Fi module."""
        errors: Dict[str, str] = {}
        defaults: Dict[str, Any] = {}
        is_reconfigure = self.source == "reconfigure"
        if is_reconfigure:
            entry = self._get_reconfigure_entry()
            defaults = {**entry.data, **entry.options}

        if user_input is not None:
            host = normalize_host(user_input[CONF_LOCAL_HOST])
            zone_names = parse_zone_names(user_input.get(CONF_ZONE_NAMES))
            zone_count = int(user_input.get(CONF_ZONE_COUNT, DEFAULT_ZONE_COUNT))
            scan_interval = int(user_input.get(CONF_SCAN_INTERVAL, DEFAULT_LOCAL_SCAN_INTERVAL))
            name = (user_input.get(CONF_NAME) or DEFAULT_NAME).strip() or DEFAULT_NAME

            session = aiohttp_client.async_get_clientsession(self.hass)
            api = ActronApi(
                session=session,
                local_host=host,
                zone_names=zone_names,
                zone_count=zone_count,
            )
            try:
                info = await api.test_local_connection()
            except ActronConnectionError:
                errors["base"] = "cannot_connect"
            except Exception:  # noqa: BLE001
                errors["base"] = "unknown"
            else:
                data = {
                    CONF_CONNECTION_MODE: MODE_LOCAL,
                    CONF_NAME: name,
                    CONF_LOCAL_HOST: host,
                    CONF_SCAN_INTERVAL: scan_interval,
                    CONF_ZONE_COUNT: zone_count,
                    CONF_ZONE_NAMES: zone_names,
                }
                unique_id = str(info.get("block_id") or host)
                if is_reconfigure:
                    reconf_entry = self._get_reconfigure_entry()
                    for existing in self._async_current_entries():
                        if existing.entry_id != reconf_entry.entry_id and existing.unique_id == unique_id:
                            return self.async_abort(reason="already_configured")
                    return self.async_update_reload_and_abort(
                        reconf_entry,
                        title=name,
                        data=data,
                        options={},
                    )
                await self.async_set_unique_id(unique_id)
                self._abort_if_unique_id_configured()
                return self.async_create_entry(title=name, data=data)

        schema = vol.Schema(
            {
                vol.Required(
                    CONF_LOCAL_HOST,
                    default=defaults.get(CONF_LOCAL_HOST, ""),
                ): TextSelector(TextSelectorConfig(type=TextSelectorType.TEXT)),
                vol.Optional(
                    CONF_NAME,
                    default=defaults.get(CONF_NAME, DEFAULT_NAME),
                ): TextSelector(TextSelectorConfig(type=TextSelectorType.TEXT)),
                vol.Optional(
                    CONF_SCAN_INTERVAL,
                    default=int(defaults.get(CONF_SCAN_INTERVAL, DEFAULT_LOCAL_SCAN_INTERVAL)),
                ): NumberSelector(
                    NumberSelectorConfig(
                        min=MIN_SCAN_INTERVAL,
                        max=MAX_SCAN_INTERVAL,
                        step=1,
                        mode=NumberSelectorMode.BOX,
                    )
                ),
                vol.Optional(
                    CONF_ZONE_COUNT,
                    default=int(defaults.get(CONF_ZONE_COUNT, DEFAULT_ZONE_COUNT)),
                ): NumberSelector(
                    NumberSelectorConfig(
                        min=1,
                        max=MAX_ZONES,
                        step=1,
                        mode=NumberSelectorMode.SLIDER,
                    )
                ),
                vol.Optional(
                    CONF_ZONE_NAMES,
                    default=_format_zone_names(defaults.get(CONF_ZONE_NAMES)),
                ): TextSelector(TextSelectorConfig(type=TextSelectorType.TEXT)),
            }
        )
        return self.async_show_form(step_id="local", data_schema=schema, errors=errors)

    async def async_step_cloud(self, user_input: Dict[str, Any] | None = None) -> ConfigFlowResult:
        """Configure legacy Actron Connect cloud API credentials."""
        errors: Dict[str, str] = {}
        defaults: Dict[str, Any] = {}
        is_reconfigure = self.source == "reconfigure"
        if is_reconfigure:
            entry = self._get_reconfigure_entry()
            defaults = {**entry.data, **entry.options}

        if user_input is not None:
            email = user_input[CONF_EMAIL].strip()
            password = user_input[CONF_PASSWORD]
            base_url = (user_input.get(CONF_BASE_URL) or DEFAULT_BASE_URL).strip()
            ninja_host = (user_input.get(CONF_NINJA_HOST) or DEFAULT_NINJA_HOST).strip()
            scan_interval = int(user_input.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL))
            name = (user_input.get(CONF_NAME) or DEFAULT_NAME).strip() or DEFAULT_NAME

            session = aiohttp_client.async_get_clientsession(self.hass)
            api = ActronApi(
                session=session,
                base_url=base_url,
                ninja_host=ninja_host,
                email=email,
                password=password,
            )
            try:
                info = await api.test_cloud_connection()
            except ActronAuthError:
                errors["base"] = "invalid_auth"
            except ActronConnectionError:
                errors["base"] = "cannot_connect"
            except Exception:  # noqa: BLE001
                errors["base"] = "unknown"
            else:
                data = {
                    CONF_CONNECTION_MODE: MODE_CLOUD,
                    CONF_NAME: name,
                    CONF_EMAIL: email,
                    CONF_PASSWORD: password,
                    CONF_BASE_URL: base_url,
                    CONF_NINJA_HOST: ninja_host,
                    CONF_SCAN_INTERVAL: scan_interval,
                }
                unique_id = str(info.get("block_id") or email)
                if is_reconfigure:
                    reconf_entry = self._get_reconfigure_entry()
                    for existing in self._async_current_entries():
                        if existing.entry_id != reconf_entry.entry_id and existing.unique_id == unique_id:
                            return self.async_abort(reason="already_configured")
                    return self.async_update_reload_and_abort(
                        reconf_entry,
                        title=name,
                        data=data,
                        options={},
                    )
                await self.async_set_unique_id(unique_id)
                self._abort_if_unique_id_configured()
                return self.async_create_entry(title=name, data=data)

        schema = vol.Schema(
            {
                vol.Required(
                    CONF_EMAIL,
                    default=defaults.get(CONF_EMAIL, ""),
                ): TextSelector(TextSelectorConfig(type=TextSelectorType.EMAIL)),
                vol.Required(CONF_PASSWORD): TextSelector(
                    TextSelectorConfig(type=TextSelectorType.PASSWORD)
                ),
                vol.Optional(
                    CONF_NAME,
                    default=defaults.get(CONF_NAME, DEFAULT_NAME),
                ): TextSelector(TextSelectorConfig(type=TextSelectorType.TEXT)),
                vol.Optional(
                    CONF_SCAN_INTERVAL,
                    default=int(defaults.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL)),
                ): NumberSelector(
                    NumberSelectorConfig(
                        min=MIN_SCAN_INTERVAL,
                        max=MAX_SCAN_INTERVAL,
                        step=1,
                        mode=NumberSelectorMode.BOX,
                    )
                ),
                vol.Optional(
                    CONF_BASE_URL,
                    default=defaults.get(CONF_BASE_URL, DEFAULT_BASE_URL),
                ): TextSelector(TextSelectorConfig(type=TextSelectorType.URL)),
                vol.Optional(
                    CONF_NINJA_HOST,
                    default=defaults.get(CONF_NINJA_HOST, DEFAULT_NINJA_HOST),
                ): TextSelector(TextSelectorConfig(type=TextSelectorType.TEXT)),
            }
        )
        return self.async_show_form(step_id="cloud", data_schema=schema, errors=errors)

    async def async_step_reconfigure(
        self,
        user_input: Dict[str, Any] | None = None,
    ) -> ConfigFlowResult:
        """Allow switching between Local LAN and Cloud or updating host/credentials."""
        entry = self._get_reconfigure_entry()
        current_mode = entry.data.get(
            CONF_CONNECTION_MODE,
            MODE_LOCAL if entry.data.get(CONF_LOCAL_HOST) else MODE_CLOUD,
        )
        if user_input is not None:
            mode = user_input[CONF_CONNECTION_MODE]
            if mode == MODE_CLOUD:
                return await self.async_step_cloud()
            return await self.async_step_local()

        schema = vol.Schema(
            {
                vol.Required(CONF_CONNECTION_MODE, default=current_mode): SelectSelector(
                    SelectSelectorConfig(
                        options=[MODE_LOCAL, MODE_CLOUD],
                        mode=SelectSelectorMode.LIST,
                        translation_key="connection_mode",
                    )
                ),
            }
        )
        return self.async_show_form(step_id="reconfigure", data_schema=schema)


class ActronConnectOptionsFlow(OptionsFlow):
    """Handle options flow for Actron Connect."""

    async def async_step_init(self, user_input: Dict[str, Any] | None = None) -> ConfigFlowResult:
        """Manage polling interval, local host, and zone configuration."""
        merged = {**self.config_entry.data, **self.config_entry.options}
        mode = merged.get(
            CONF_CONNECTION_MODE,
            MODE_LOCAL if merged.get(CONF_LOCAL_HOST) else MODE_CLOUD,
        )
        errors: Dict[str, str] = {}

        if user_input is not None:
            if mode == MODE_LOCAL:
                host = normalize_host(user_input[CONF_LOCAL_HOST])
                zone_names = parse_zone_names(user_input.get(CONF_ZONE_NAMES))
                zone_count = int(user_input.get(CONF_ZONE_COUNT, DEFAULT_ZONE_COUNT))
                scan_interval = int(user_input.get(CONF_SCAN_INTERVAL, DEFAULT_LOCAL_SCAN_INTERVAL))

                session = aiohttp_client.async_get_clientsession(self.hass)
                api = ActronApi(
                    session=session,
                    local_host=host,
                    zone_names=zone_names,
                    zone_count=zone_count,
                )
                try:
                    await api.test_local_connection()
                except ActronConnectionError:
                    errors["base"] = "cannot_connect"
                except Exception:  # noqa: BLE001
                    errors["base"] = "unknown"
                else:
                    return self.async_create_entry(
                        title="",
                        data={
                            CONF_LOCAL_HOST: host,
                            CONF_SCAN_INTERVAL: scan_interval,
                            CONF_ZONE_COUNT: zone_count,
                            CONF_ZONE_NAMES: zone_names,
                        },
                    )
            else:
                return self.async_create_entry(
                    title="",
                    data={
                        CONF_SCAN_INTERVAL: int(
                            user_input.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL)
                        ),
                    },
                )

        if mode == MODE_LOCAL:
            schema = vol.Schema(
                {
                    vol.Required(
                        CONF_LOCAL_HOST,
                        default=merged.get(CONF_LOCAL_HOST, ""),
                    ): TextSelector(TextSelectorConfig(type=TextSelectorType.TEXT)),
                    vol.Optional(
                        CONF_SCAN_INTERVAL,
                        default=int(merged.get(CONF_SCAN_INTERVAL, DEFAULT_LOCAL_SCAN_INTERVAL)),
                    ): NumberSelector(
                        NumberSelectorConfig(
                            min=MIN_SCAN_INTERVAL,
                            max=MAX_SCAN_INTERVAL,
                            step=1,
                            mode=NumberSelectorMode.BOX,
                        )
                    ),
                    vol.Optional(
                        CONF_ZONE_COUNT,
                        default=int(merged.get(CONF_ZONE_COUNT, DEFAULT_ZONE_COUNT)),
                    ): NumberSelector(
                        NumberSelectorConfig(
                            min=1,
                            max=MAX_ZONES,
                            step=1,
                            mode=NumberSelectorMode.SLIDER,
                        )
                    ),
                    vol.Optional(
                        CONF_ZONE_NAMES,
                        default=_format_zone_names(merged.get(CONF_ZONE_NAMES)),
                    ): TextSelector(TextSelectorConfig(type=TextSelectorType.TEXT)),
                }
            )
        else:
            schema = vol.Schema(
                {
                    vol.Optional(
                        CONF_SCAN_INTERVAL,
                        default=int(merged.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL)),
                    ): NumberSelector(
                        NumberSelectorConfig(
                            min=MIN_SCAN_INTERVAL,
                            max=MAX_SCAN_INTERVAL,
                            step=1,
                            mode=NumberSelectorMode.BOX,
                        )
                    ),
                }
            )

        return self.async_show_form(step_id="init", data_schema=schema, errors=errors)

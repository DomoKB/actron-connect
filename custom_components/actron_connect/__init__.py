"""Actron Connect Home Assistant integration."""

from __future__ import annotations

from dataclasses import dataclass
import json
import logging
from typing import Any, Dict, Optional

import voluptuous as vol

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_NAME, CONF_PASSWORD, CONF_SCAN_INTERVAL, Platform
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
import homeassistant.helpers.config_validation as cv
from homeassistant.helpers import aiohttp_client, discovery

from .api import ActronApi, ActronAuthError, ActronConnectionError, parse_zone_names, redact_sensitive
from .const import (
    CONF_ADHOC_HOST,
    CONF_BASE_URL,
    CONF_CONNECTION_MODE,
    CONF_EMAIL,
    CONF_LOCAL_HOST,
    CONF_NINJA_HOST,
    CONF_ZONE_COUNT,
    CONF_ZONE_NAMES,
    DEFAULT_ADHOC_HOST,
    DEFAULT_BASE_URL,
    DEFAULT_LOCAL_SCAN_INTERVAL,
    DEFAULT_NINJA_HOST,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
    MAX_SCAN_INTERVAL,
    MAX_ZONES,
    MIN_SCAN_INTERVAL,
    MODE_LOCAL,
    SERVICE_ADHOC_CONFIGURE_WIFI,
    SERVICE_ADHOC_IDENTIFY,
    SERVICE_ADHOC_SCAN_WIFI,
    SERVICE_CANCEL_TIMER,
    SERVICE_RAW_EMIT,
    SERVICE_REFRESH,
    SERVICE_RENAME_ZONE,
    SERVICE_SET_TIMER,
    SERVICE_SET_ZONE_COUNT,
)
from .coordinator import ActronDataUpdateCoordinator

_LOGGER = logging.getLogger(__name__)

PLATFORMS: list[Platform] = [Platform.CLIMATE, Platform.SWITCH, Platform.SENSOR]


@dataclass
class ActronRuntimeData:
    """Runtime objects stored on a ConfigEntry."""

    api: ActronApi
    coordinator: ActronDataUpdateCoordinator


type ActronConfigEntry = ConfigEntry[ActronRuntimeData]


def _validate_domain_config(conf: Dict[str, Any]) -> Dict[str, Any]:
    """Require either local_host or cloud email+password in YAML configuration."""
    has_local = bool((conf.get(CONF_LOCAL_HOST) or "").strip())
    has_cloud = bool((conf.get(CONF_EMAIL) or "").strip() and (conf.get(CONF_PASSWORD) or "").strip())
    if not has_local and not has_cloud:
        raise vol.Invalid("Actron Connect requires either 'local_host' or both 'email' and 'password'")
    return conf


CONFIG_SCHEMA = vol.Schema(
    {
        DOMAIN: vol.All(
            vol.Schema(
                {
                    vol.Optional(CONF_LOCAL_HOST): cv.string,
                    vol.Optional(CONF_ZONE_NAMES): vol.All(cv.ensure_list, [cv.string]),
                    vol.Optional(CONF_ZONE_COUNT): vol.All(
                        vol.Coerce(int), vol.Range(min=1, max=MAX_ZONES)
                    ),
                    vol.Optional(CONF_EMAIL, default=""): cv.string,
                    vol.Optional(CONF_PASSWORD, default=""): cv.string,
                    vol.Optional(CONF_BASE_URL, default=DEFAULT_BASE_URL): cv.string,
                    vol.Optional(CONF_NINJA_HOST, default=DEFAULT_NINJA_HOST): cv.string,
                    vol.Optional(CONF_SCAN_INTERVAL): vol.All(
                        vol.Coerce(int), vol.Range(min=MIN_SCAN_INTERVAL, max=MAX_SCAN_INTERVAL)
                    ),
                    vol.Optional(CONF_ADHOC_HOST, default=DEFAULT_ADHOC_HOST): cv.string,
                }
            ),
            _validate_domain_config,
        )
    },
    extra=vol.ALLOW_EXTRA,
)


def _domain_store(hass: HomeAssistant) -> Dict[str, Any]:
    store = hass.data.setdefault(DOMAIN, {})
    store.setdefault("entries", {})
    return store


async def async_setup(hass: HomeAssistant, config: Dict[str, Any]) -> bool:
    """Set up Actron Connect from optional YAML configuration."""
    _domain_store(hass)
    await _async_register_services(hass)

    conf = config.get(DOMAIN)
    if conf is None:
        return True

    local_host = conf.get(CONF_LOCAL_HOST)
    zone_names = conf.get(CONF_ZONE_NAMES)
    zone_count = conf.get(CONF_ZONE_COUNT)
    email = conf.get(CONF_EMAIL, "")
    password = conf.get(CONF_PASSWORD, "")
    base_url = conf[CONF_BASE_URL]
    ninja_host = conf[CONF_NINJA_HOST]
    adhoc_host = conf[CONF_ADHOC_HOST]
    default_interval = DEFAULT_LOCAL_SCAN_INTERVAL if local_host else DEFAULT_SCAN_INTERVAL
    scan_interval = conf.get(CONF_SCAN_INTERVAL, default_interval)

    session = aiohttp_client.async_get_clientsession(hass)
    api = ActronApi(
        session=session,
        base_url=base_url,
        ninja_host=ninja_host,
        email=email,
        password=password,
        adhoc_host=adhoc_host,
        local_host=local_host,
        zone_names=zone_names,
        zone_count=zone_count,
    )
    coordinator = ActronDataUpdateCoordinator(hass=hass, api=api, update_interval_seconds=scan_interval)

    store = _domain_store(hass)
    store["yaml"] = ActronRuntimeData(api=api, coordinator=coordinator)
    # Backwards-compatible keys for legacy YAML platform callers
    store["api"] = api
    store["coordinator"] = coordinator
    store["config"] = conf

    await coordinator.async_refresh()

    for platform in PLATFORMS:
        hass.async_create_task(discovery.async_load_platform(hass, str(platform), DOMAIN, {}, config))

    if api.is_local:
        _LOGGER.info(
            "Actron Connect YAML initialized in LOCAL mode (host=%s, scan_interval=%ss, zone_count=%s)",
            api.local_host,
            scan_interval,
            zone_count,
        )
    else:
        _LOGGER.info(
            "Actron Connect YAML initialized in CLOUD mode (base=%s, ninja=%s, scan_interval=%ss)",
            base_url,
            ninja_host,
            scan_interval,
        )
    return True


async def async_setup_entry(hass: HomeAssistant, entry: ActronConfigEntry) -> bool:
    """Set up Actron Connect from a UI ConfigEntry."""
    merged = {**entry.data, **entry.options}
    mode = merged.get(CONF_CONNECTION_MODE, MODE_LOCAL if merged.get(CONF_LOCAL_HOST) else "cloud")
    local_host = merged.get(CONF_LOCAL_HOST) if mode == MODE_LOCAL else None
    zone_names = parse_zone_names(merged.get(CONF_ZONE_NAMES))
    zone_count = merged.get(CONF_ZONE_COUNT)
    email = merged.get(CONF_EMAIL, "")
    password = merged.get(CONF_PASSWORD, "")
    base_url = merged.get(CONF_BASE_URL, DEFAULT_BASE_URL)
    ninja_host = merged.get(CONF_NINJA_HOST, DEFAULT_NINJA_HOST)
    adhoc_host = merged.get(CONF_ADHOC_HOST, DEFAULT_ADHOC_HOST)
    default_interval = DEFAULT_LOCAL_SCAN_INTERVAL if local_host else DEFAULT_SCAN_INTERVAL
    scan_interval = int(merged.get(CONF_SCAN_INTERVAL, default_interval))

    session = aiohttp_client.async_get_clientsession(hass)
    api = ActronApi(
        session=session,
        base_url=base_url,
        ninja_host=ninja_host,
        email=email,
        password=password,
        adhoc_host=adhoc_host,
        local_host=local_host,
        zone_names=zone_names,
        zone_count=zone_count,
    )
    coordinator = ActronDataUpdateCoordinator(hass=hass, api=api, update_interval_seconds=scan_interval)
    await coordinator.async_config_entry_first_refresh()

    runtime = ActronRuntimeData(api=api, coordinator=coordinator)
    entry.runtime_data = runtime
    store = _domain_store(hass)
    store["entries"][entry.entry_id] = runtime

    await _async_register_services(hass)
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_on_unload(entry.add_update_listener(_async_update_listener))

    _LOGGER.info(
        "Actron Connect entry '%s' initialized (%s mode, scan_interval=%ss)",
        entry.title or merged.get(CONF_NAME, DOMAIN),
        "LOCAL" if api.is_local else "CLOUD",
        scan_interval,
    )
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ActronConfigEntry) -> bool:
    """Unload a ConfigEntry."""
    unload_ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unload_ok:
        entry.runtime_data.coordinator.cancel_followup_refresh()
        store = _domain_store(hass)
        store["entries"].pop(entry.entry_id, None)
    return unload_ok


async def _async_update_listener(hass: HomeAssistant, entry: ActronConfigEntry) -> None:
    """Reload entry when options are updated."""
    await hass.config_entries.async_reload(entry.entry_id)


def _get_components(
    hass: HomeAssistant,
    entry_id: Optional[str] = None,
) -> tuple[ActronApi, ActronDataUpdateCoordinator]:
    """Resolve the target API + coordinator for a service call."""
    store = hass.data.get(DOMAIN, {})
    entries: Dict[str, ActronRuntimeData] = store.get("entries", {})

    if entry_id:
        runtime = entries.get(entry_id)
        if runtime is None:
            raise ServiceValidationError(f"Actron Connect config entry '{entry_id}' not found")
        return runtime.api, runtime.coordinator

    if len(entries) > 1:
        raise ServiceValidationError(
            "Multiple Actron Connect units are configured; specify entry_id in the service call."
        )

    if entries:
        runtime = next(iter(entries.values()))
        return runtime.api, runtime.coordinator

    yaml_runtime: Optional[ActronRuntimeData] = store.get("yaml")
    if yaml_runtime is not None:
        return yaml_runtime.api, yaml_runtime.coordinator

    api = store.get("api")
    coordinator = store.get("coordinator")
    if api is None or coordinator is None:
        raise HomeAssistantError("Actron Connect integration is not initialized")
    return api, coordinator


async def _async_register_services(hass: HomeAssistant) -> None:
    if hass.services.has_service(DOMAIN, SERVICE_REFRESH):
        return

    async def _run_api_call(coro) -> Any:
        try:
            return await coro
        except (ActronConnectionError, ActronAuthError) as err:
            raise HomeAssistantError(f"Actron Connect action failed: {err}") from err

    async def handle_refresh(call: ServiceCall) -> None:
        _, coordinator = _get_components(hass, call.data.get("entry_id"))
        await coordinator.async_request_refresh()

    async def handle_set_timer(call: ServiceCall) -> None:
        api, coordinator = _get_components(hass, call.data.get("entry_id"))
        minutes = int(call.data["minutes"])
        await _run_api_call(api.set_timer(minutes))
        await coordinator.async_refresh_after_write()

    async def handle_cancel_timer(call: ServiceCall) -> None:
        api, coordinator = _get_components(hass, call.data.get("entry_id"))
        await _run_api_call(api.cancel_timer())
        await coordinator.async_refresh_after_write()

    async def handle_rename_zone(call: ServiceCall) -> None:
        api, coordinator = _get_components(hass, call.data.get("entry_id"))
        zone_index = int(call.data["zone_index"])
        name = str(call.data["name"])
        await _run_api_call(api.rename_zone(zone_index, name))
        await coordinator.async_request_refresh()

    async def handle_set_zone_count(call: ServiceCall) -> None:
        api, coordinator = _get_components(hass, call.data.get("entry_id"))
        zone_count = int(call.data["zone_count"])
        await _run_api_call(api.set_zone_count(zone_count))
        await coordinator.async_request_refresh()

    async def handle_raw_emit(call: ServiceCall) -> None:
        api, coordinator = _get_components(hass, call.data.get("entry_id"))
        guid = str(call.data["guid"])
        data = call.data["data"]
        if isinstance(data, str):
            try:
                data = json.loads(data)
            except json.JSONDecodeError:
                pass
        await _run_api_call(api.emit_guid(guid, data))
        await coordinator.async_refresh_after_write()

    async def handle_adhoc_identify(call: ServiceCall) -> None:
        api, _ = _get_components(hass, call.data.get("entry_id"))
        host = call.data.get("host")
        result = await _run_api_call(api.adhoc_identify(host=host))
        _LOGGER.info("adhoc_identify result=%s", redact_sensitive(result))

    async def handle_adhoc_scan_wifi(call: ServiceCall) -> None:
        api, _ = _get_components(hass, call.data.get("entry_id"))
        host = call.data.get("host")
        result = await _run_api_call(api.adhoc_scan_wifi(host=host))
        _LOGGER.info("adhoc_scan_wifi result=%s", redact_sensitive(result))

    async def handle_adhoc_configure_wifi(call: ServiceCall) -> None:
        api, _ = _get_components(hass, call.data.get("entry_id"))
        await _run_api_call(
            api.adhoc_configure_wifi(
                ssid=str(call.data["ssid"]),
                passphrase=str(call.data.get("passphrase", "")),
                proxy_ip=str(call.data.get("proxy_ip", "0.0.0.0")),
                proxy_port=int(call.data.get("proxy_port", 8080)),
                host=call.data.get("host"),
            )
        )

    hass.services.async_register(
        DOMAIN,
        SERVICE_REFRESH,
        handle_refresh,
        schema=vol.Schema({vol.Optional("entry_id"): cv.string}),
    )
    hass.services.async_register(
        DOMAIN,
        SERVICE_SET_TIMER,
        handle_set_timer,
        schema=vol.Schema(
            {
                vol.Required("minutes"): vol.Coerce(int),
                vol.Optional("entry_id"): cv.string,
            }
        ),
    )
    hass.services.async_register(
        DOMAIN,
        SERVICE_CANCEL_TIMER,
        handle_cancel_timer,
        schema=vol.Schema({vol.Optional("entry_id"): cv.string}),
    )
    hass.services.async_register(
        DOMAIN,
        SERVICE_RENAME_ZONE,
        handle_rename_zone,
        schema=vol.Schema(
            {
                vol.Required("zone_index"): vol.Coerce(int),
                vol.Required("name"): cv.string,
                vol.Optional("entry_id"): cv.string,
            }
        ),
    )
    hass.services.async_register(
        DOMAIN,
        SERVICE_SET_ZONE_COUNT,
        handle_set_zone_count,
        schema=vol.Schema(
            {
                vol.Required("zone_count"): vol.Coerce(int),
                vol.Optional("entry_id"): cv.string,
            }
        ),
    )
    hass.services.async_register(
        DOMAIN,
        SERVICE_RAW_EMIT,
        handle_raw_emit,
        schema=vol.Schema(
            {
                vol.Required("guid"): cv.string,
                vol.Required("data"): object,
                vol.Optional("entry_id"): cv.string,
            }
        ),
    )
    hass.services.async_register(
        DOMAIN,
        SERVICE_ADHOC_IDENTIFY,
        handle_adhoc_identify,
        schema=vol.Schema({vol.Optional("host"): cv.string, vol.Optional("entry_id"): cv.string}),
    )
    hass.services.async_register(
        DOMAIN,
        SERVICE_ADHOC_SCAN_WIFI,
        handle_adhoc_scan_wifi,
        schema=vol.Schema({vol.Optional("host"): cv.string, vol.Optional("entry_id"): cv.string}),
    )
    hass.services.async_register(
        DOMAIN,
        SERVICE_ADHOC_CONFIGURE_WIFI,
        handle_adhoc_configure_wifi,
        schema=vol.Schema(
            {
                vol.Required("ssid"): cv.string,
                vol.Optional("passphrase", default=""): cv.string,
                vol.Optional("proxy_ip", default="0.0.0.0"): cv.string,
                vol.Optional("proxy_port", default=8080): vol.Coerce(int),
                vol.Optional("host"): cv.string,
                vol.Optional("entry_id"): cv.string,
            }
        ),
    )

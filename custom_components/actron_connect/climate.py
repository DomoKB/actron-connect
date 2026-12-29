"""Climate platform for Actron Connect."""

from __future__ import annotations

from typing import Any, Optional

from homeassistant.components.climate import ClimateEntity
from homeassistant.components.climate.const import (
    ATTR_HVAC_MODE,
    ClimateEntityFeature,
    HVACAction,
    HVACMode,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import ATTR_TEMPERATURE, UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .api import ActronAuthError, ActronConnectionError

from .const import DOMAIN, FAN_TO_INT, HVAC_TO_MODE, INT_TO_FAN, MODE_TO_HVAC
from .coordinator import ActronDataUpdateCoordinator
from .entity import ActronCoordinatorEntity

_HVAC_ENUM_TO_KEY = {
    HVACMode.AUTO: "auto",
    HVACMode.HEAT: "heat",
    HVACMode.COOL: "cool",
    HVACMode.FAN_ONLY: "fan_only",
}


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up climate entity from a UI ConfigEntry."""
    coordinator = entry.runtime_data.coordinator
    async_add_entities([ActronClimateEntity(coordinator, entry)])


async def async_setup_platform(hass, config, async_add_entities, discovery_info=None):
    """Set up climate entity from legacy YAML configuration."""
    data = hass.data.get(DOMAIN)
    if not data or "coordinator" not in data:
        return
    coordinator = data["coordinator"]
    async_add_entities([ActronClimateEntity(coordinator)], True)


class ActronClimateEntity(ActronCoordinatorEntity, ClimateEntity):
    """Main AC climate entity."""

    _attr_name = "Main"
    _attr_temperature_unit = UnitOfTemperature.CELSIUS
    _attr_target_temperature_step = 0.5
    _attr_min_temp = 16
    _attr_max_temp = 30

    _attr_hvac_modes = [
        HVACMode.OFF,
        HVACMode.AUTO,
        HVACMode.HEAT,
        HVACMode.COOL,
        HVACMode.FAN_ONLY,
    ]
    _attr_fan_modes = ["low", "medium", "high"]
    _attr_supported_features = (
        ClimateEntityFeature.TARGET_TEMPERATURE
        | ClimateEntityFeature.FAN_MODE
        | ClimateEntityFeature.TURN_ON
        | ClimateEntityFeature.TURN_OFF
    )

    def __init__(
        self,
        coordinator: ActronDataUpdateCoordinator,
        entry: Optional[ConfigEntry] = None,
    ) -> None:
        super().__init__(coordinator, entry)
        self._attr_unique_id = self._make_unique_id("main_climate")

    @property
    def _settings(self) -> dict[str, Any]:
        return (self.coordinator.data or {}).get("settings", {}) or {}

    @property
    def _state(self) -> dict[str, Any]:
        return (self.coordinator.data or {}).get("state", {}) or {}

    @property
    def current_temperature(self):
        value = self._state.get("roomTemp_oC")
        return float(value) if value is not None else None

    @property
    def target_temperature(self):
        value = self._settings.get("tempTarget")
        return float(value) if value is not None else None

    @property
    def fan_mode(self):
        speed = self._settings.get("fanSpeed")
        if speed is None:
            return None
        try:
            return INT_TO_FAN.get(int(speed), "low")
        except (TypeError, ValueError):
            return "low"

    @property
    def hvac_mode(self):
        am_on = bool(self._settings.get("amOn"))
        if not am_on:
            return HVACMode.OFF

        mode_num = self._settings.get("mode")
        try:
            mode_num = int(mode_num)
        except (TypeError, ValueError):
            mode_num = 0

        mode = MODE_TO_HVAC.get(mode_num, "auto")
        return {
            "auto": HVACMode.AUTO,
            "heat": HVACMode.HEAT,
            "cool": HVACMode.COOL,
            "fan_only": HVACMode.FAN_ONLY,
        }.get(mode, HVACMode.AUTO)

    @property
    def hvac_action(self) -> HVACAction:
        current_mode = self.hvac_mode
        if current_mode == HVACMode.OFF:
            return HVACAction.OFF

        comp = self._state.get("compressorActivity")
        try:
            comp_int = int(comp) if comp is not None else 2
        except (TypeError, ValueError):
            comp_int = 2

        if comp_int == 0:
            return HVACAction.HEATING
        if comp_int == 1:
            return HVACAction.COOLING
        if current_mode == HVACMode.FAN_ONLY:
            return HVACAction.FAN
        return HVACAction.IDLE

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        data = self.coordinator.data or {}
        state = self._state
        user = data.get("user") or {}
        zones = data.get("zones") or []
        zone_count = int(user.get("airconZoneNumber") or len(zones) or 0)
        active_zones = zones[:zone_count] if zone_count > 0 else zones

        attrs: dict[str, Any] = {
            "control_mode": data.get("control_mode", "cloud"),
            "is_in_esp_mode": state.get("isInESP_Mode"),
            "fan_continuous": bool(state.get("fanIsCont")) if state.get("fanIsCont") is not None else None,
            "error_code": state.get("errorCode") or "",
            "zones_open": sum(1 for z in active_zones if z),
            "zones_total": zone_count,
        }
        if self.coordinator.api.is_local:
            attrs["local_host"] = self.coordinator.api.local_host
        return attrs

    async def _async_apply_settings(self, **kwargs: Any) -> None:
        try:
            await self.coordinator.api.set_aircon_settings(**kwargs)
        except (ActronConnectionError, ActronAuthError) as err:
            raise HomeAssistantError(f"Actron Connect command failed: {err}") from err
        await self.coordinator.async_refresh_after_write()

    async def async_set_temperature(self, **kwargs):
        temperature = kwargs.get(ATTR_TEMPERATURE)
        hvac_mode = kwargs.get(ATTR_HVAC_MODE)
        if temperature is None and hvac_mode is None:
            return

        am_on = None
        mode = None
        if hvac_mode is not None:
            if hvac_mode == HVACMode.OFF:
                am_on = False
            else:
                am_on = True
                mode = HVAC_TO_MODE[_HVAC_ENUM_TO_KEY.get(hvac_mode, "auto")]

        await self._async_apply_settings(
            am_on=am_on,
            temp_target=float(temperature) if temperature is not None else None,
            mode=mode,
        )

    async def async_set_fan_mode(self, fan_mode: str):
        fan_speed = FAN_TO_INT.get(fan_mode, 0)
        await self._async_apply_settings(fan_speed=fan_speed)

    async def async_set_hvac_mode(self, hvac_mode: HVACMode):
        if hvac_mode == HVACMode.OFF:
            await self._async_apply_settings(am_on=False)
        else:
            mode_key = _HVAC_ENUM_TO_KEY.get(hvac_mode, "auto")
            await self._async_apply_settings(am_on=True, mode=HVAC_TO_MODE[mode_key])

    async def async_turn_on(self):
        await self._async_apply_settings(am_on=True)

    async def async_turn_off(self):
        await self._async_apply_settings(am_on=False)

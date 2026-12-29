"""Sensor platform for Actron Connect."""

from __future__ import annotations

from typing import Optional

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import DOMAIN
from .coordinator import ActronDataUpdateCoordinator
from .entity import ActronCoordinatorEntity


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up sensor entities from a UI ConfigEntry."""
    coordinator = entry.runtime_data.coordinator
    entities = [
        ActronRoomTemperatureSensor(coordinator, entry),
        ActronCompressorSensor(coordinator, entry),
        ActronTimerMinutesSensor(coordinator, entry),
    ]
    async_add_entities(entities)


async def async_setup_platform(hass, config, async_add_entities, discovery_info=None):
    """Set up sensor entities from legacy YAML configuration."""
    data = hass.data.get(DOMAIN)
    if not data or "coordinator" not in data:
        return
    coordinator = data["coordinator"]
    entities = [
        ActronRoomTemperatureSensor(coordinator),
        ActronCompressorSensor(coordinator),
        ActronTimerMinutesSensor(coordinator),
    ]
    async_add_entities(entities, True)


class ActronBaseSensor(ActronCoordinatorEntity, SensorEntity):
    """Base sensor helper."""

    @property
    def _state_payload(self):
        return (self.coordinator.data or {}).get("state", {}) or {}


class ActronRoomTemperatureSensor(ActronBaseSensor):
    _attr_name = "Room Temperature"
    _attr_device_class = SensorDeviceClass.TEMPERATURE
    _attr_state_class = SensorStateClass.MEASUREMENT
    _attr_native_unit_of_measurement = UnitOfTemperature.CELSIUS

    def __init__(
        self,
        coordinator: ActronDataUpdateCoordinator,
        entry: Optional[ConfigEntry] = None,
    ) -> None:
        super().__init__(coordinator, entry)
        self._attr_unique_id = self._make_unique_id("room_temperature")

    @property
    def native_value(self):
        value = self._state_payload.get("roomTemp_oC")
        if value is None:
            return None
        return float(value)


class ActronCompressorSensor(ActronBaseSensor):
    _attr_name = "Compressor Activity"
    _attr_icon = "mdi:hvac"

    def __init__(
        self,
        coordinator: ActronDataUpdateCoordinator,
        entry: Optional[ConfigEntry] = None,
    ) -> None:
        super().__init__(coordinator, entry)
        self._attr_unique_id = self._make_unique_id("compressor_activity")

    @property
    def native_value(self):
        value = self._state_payload.get("compressorActivity")
        if value is None:
            return None
        try:
            value_int = int(value)
        except (TypeError, ValueError):
            return value
        return {0: "heating", 1: "cooling", 2: "off"}.get(value_int, value_int)


class ActronTimerMinutesSensor(ActronBaseSensor):
    _attr_name = "Timer Minutes"
    _attr_icon = "mdi:timer-outline"
    _attr_native_unit_of_measurement = "min"

    def __init__(
        self,
        coordinator: ActronDataUpdateCoordinator,
        entry: Optional[ConfigEntry] = None,
    ) -> None:
        super().__init__(coordinator, entry)
        self._attr_unique_id = self._make_unique_id("timer_minutes")

    @property
    def native_value(self):
        timer = self._state_payload.get("liveTimer")
        if not isinstance(timer, dict):
            return 0
        return int(timer.get("inMinutes", 0) or 0)

    @property
    def extra_state_attributes(self):
        timer = self._state_payload.get("liveTimer")
        if not isinstance(timer, dict):
            return {"will_turn_on": None}
        return {"will_turn_on": timer.get("willTurnOn")}

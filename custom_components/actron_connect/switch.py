"""Switch platform for Actron Connect zone control."""

from __future__ import annotations

from typing import Any, Optional

from homeassistant.components.switch import SwitchEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import CONF_ZONE_COUNT, DOMAIN, MAX_ZONES
from .coordinator import ActronDataUpdateCoordinator
from .entity import ActronCoordinatorEntity


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up zone switches from a UI ConfigEntry."""
    coordinator = entry.runtime_data.coordinator
    merged = {**entry.data, **entry.options}
    user = (coordinator.data or {}).get("user", {}) or {}
    configured_count = merged.get(CONF_ZONE_COUNT) or user.get("airconZoneNumber")
    try:
        zone_count = int(configured_count) if configured_count else MAX_ZONES
    except (TypeError, ValueError):
        zone_count = MAX_ZONES
    zone_count = max(1, min(MAX_ZONES, zone_count))

    entities = [ActronZoneSwitch(coordinator, idx, entry) for idx in range(zone_count)]
    async_add_entities(entities)


async def async_setup_platform(hass, config, async_add_entities, discovery_info=None):
    """Set up zone switches from legacy YAML configuration."""
    data = hass.data.get(DOMAIN)
    if not data or "coordinator" not in data:
        return
    coordinator = data["coordinator"]
    entities = [ActronZoneSwitch(coordinator, idx) for idx in range(MAX_ZONES)]
    async_add_entities(entities, True)


class ActronZoneSwitch(ActronCoordinatorEntity, SwitchEntity):
    """Zone on/off switch."""

    _attr_icon = "mdi:air-vent"

    def __init__(
        self,
        coordinator: ActronDataUpdateCoordinator,
        zone_index: int,
        entry: Optional[ConfigEntry] = None,
    ) -> None:
        super().__init__(coordinator, entry)
        self._idx = zone_index
        self._attr_unique_id = self._make_unique_id(f"zone_{zone_index + 1}")

    @property
    def _custom_zone_name(self) -> str:
        user = (self.coordinator.data or {}).get("user", {}) or {}
        zone_names = user.get("zones") or []
        if self._idx < len(zone_names) and zone_names[self._idx]:
            return str(zone_names[self._idx]).strip()
        return ""

    @property
    def name(self) -> str:
        custom = self._custom_zone_name
        if custom:
            return f"Zone {self._idx + 1} {custom}"
        return f"Zone {self._idx + 1}"

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        custom = self._custom_zone_name
        return {
            "zone_number": self._idx + 1,
            "zone_name": custom or f"Zone {self._idx + 1}",
        }

    @property
    def available(self) -> bool:
        if not super().available:
            return False
        user = (self.coordinator.data or {}).get("user", {}) or {}
        zone_count = int(user.get("airconZoneNumber") or 0)
        if zone_count <= 0:
            zone_count = MAX_ZONES
        return self._idx < zone_count

    @property
    def is_on(self):
        zones = (self.coordinator.data or {}).get("zones", []) or []
        if self._idx >= len(zones):
            return None
        return bool(zones[self._idx])

    async def async_turn_on(self, **kwargs):
        await self.coordinator.api.set_zone_enabled(self._idx, True)
        await self.coordinator.async_refresh_after_write()

    async def async_turn_off(self, **kwargs):
        await self.coordinator.api.set_zone_enabled(self._idx, False)
        await self.coordinator.async_refresh_after_write()

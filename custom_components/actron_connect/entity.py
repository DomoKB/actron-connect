"""Base entity classes for Actron Connect."""

from __future__ import annotations

from typing import Optional

from homeassistant.config_entries import ConfigEntry
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DEFAULT_NAME, DOMAIN
from .coordinator import ActronDataUpdateCoordinator


class ActronCoordinatorEntity(CoordinatorEntity[ActronDataUpdateCoordinator]):
    """Shared base for entities using the Actron coordinator."""

    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: ActronDataUpdateCoordinator,
        entry: Optional[ConfigEntry] = None,
    ) -> None:
        super().__init__(coordinator)
        self._entry = entry
        if entry is not None:
            data = coordinator.data or {}
            identity = data.get("identity") if isinstance(data.get("identity"), dict) else {}
            user = data.get("user") if isinstance(data.get("user"), dict) else {}
            identifier = entry.unique_id or user.get("airconBlockId") or entry.entry_id
            sw_version = identity.get("Firmware") or identity.get("FirmwareVersion")
            serial_number = identity.get("BlockID") or identity.get("DeviceID") or user.get("airconBlockId")
            config_url = (
                f"http://{coordinator.api.local_host}/6.json"
                if coordinator.api.is_local
                else None
            )
            self._attr_device_info = DeviceInfo(
                identifiers={(DOMAIN, str(identifier))},
                name=entry.title or DEFAULT_NAME,
                manufacturer="ActronAir",
                model="Actron Connect Wi-Fi Module",
                sw_version=str(sw_version) if sw_version else None,
                serial_number=str(serial_number) if serial_number else None,
                configuration_url=config_url,
            )

    def _make_unique_id(self, suffix: str) -> str:
        """Return entry-scoped unique_id for UI entries or legacy ID for YAML setups."""
        if self._entry is not None:
            prefix = self._entry.unique_id or self._entry.entry_id
            return f"{prefix}_{suffix}"
        return f"actron_{suffix}"

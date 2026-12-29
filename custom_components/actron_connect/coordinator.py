"""Data update coordinator for Actron Connect."""

from __future__ import annotations

import asyncio
from datetime import timedelta
import logging
from typing import Any, Dict, Optional

from homeassistant.core import HomeAssistant
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api import ActronApi
from .const import LOCAL_FOLLOWUP_REFRESH_SECONDS

_LOGGER = logging.getLogger(__name__)
MAX_TRANSIENT_FAILURES = 3


class ActronDataUpdateCoordinator(DataUpdateCoordinator[Dict[str, Any]]):
    """Coordinate updates between all entities."""

    def __init__(self, hass: HomeAssistant, api: ActronApi, update_interval_seconds: int) -> None:
        super().__init__(
            hass,
            _LOGGER,
            name="Actron Connect",
            update_interval=timedelta(seconds=update_interval_seconds),
        )
        self.api = api
        self._consecutive_failures = 0
        self._followup_handle: Optional[asyncio.TimerHandle] = None

    async def _async_update_data(self) -> Dict[str, Any]:
        try:
            data = await self.api.get_snapshot()
            if not data:
                raise UpdateFailed("empty snapshot")
            self._consecutive_failures = 0
            return data
        except Exception as err:  # noqa: BLE001
            self._consecutive_failures += 1
            if self.data and self._consecutive_failures < MAX_TRANSIENT_FAILURES:
                _LOGGER.warning(
                    "Transient Actron poll failure (%d/%d), keeping last known state: %s",
                    self._consecutive_failures,
                    MAX_TRANSIENT_FAILURES,
                    err,
                )
                return self.data
            raise UpdateFailed(str(err)) from err

    def _schedule_followup_refresh(self) -> None:
        self._followup_handle = None
        self.hass.async_create_task(self.async_request_refresh())

    def cancel_followup_refresh(self) -> None:
        """Cancel any scheduled post-write follow-up poll."""
        if self._followup_handle is not None:
            self._followup_handle.cancel()
            self._followup_handle = None

    async def async_refresh_after_write(self) -> None:
        """Refresh immediately after a write (bypassing debouncer) and schedule a confirmation poll in local mode."""
        await self.async_refresh()
        if not self.api.is_local:
            return
        self.cancel_followup_refresh()
        self._followup_handle = self.hass.loop.call_later(
            LOCAL_FOLLOWUP_REFRESH_SECONDS,
            self._schedule_followup_refresh,
        )

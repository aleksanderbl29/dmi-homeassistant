"""Base entity shared by the DMI Weather platforms."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN, MANUFACTURER, SETUP_TYPE_ADVANCED, SETUP_TYPE_SEA
from .coordinator import DMIDataUpdateCoordinator

DEVICE_MODELS = {
    SETUP_TYPE_ADVANCED: "Composite Weather Station",
    SETUP_TYPE_SEA: "Sea Level Station",
}
DEFAULT_DEVICE_MODEL = "Weather Station"


class DMIEntity(CoordinatorEntity[DMIDataUpdateCoordinator]):
    """An entity of a DMI config entry's device, backed by its coordinator."""

    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: DMIDataUpdateCoordinator,
        config_entry: ConfigEntry,
        key: str,
    ) -> None:
        """Initialize the entity with a unique id of {entry_id}_{key}."""
        super().__init__(coordinator)
        self._config_entry = config_entry
        self._attr_unique_id = f"{config_entry.entry_id}_{key}"
        model = DEVICE_MODELS.get(coordinator.setup_type, DEFAULT_DEVICE_MODEL)
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, config_entry.entry_id)},
            name=coordinator.station_name,
            manufacturer=MANUFACTURER,
            model=f"{model} {coordinator.station_id}",
            configuration_url="https://www.dmi.dk",
        )

    def _data(self, key: str) -> Any:
        """Return a value from the coordinator data, or None before the first update."""
        return self.coordinator.data.get(key) if self.coordinator.data is not None else None

    @property
    def _observations(self) -> dict[str, Any]:
        """Return the current observations keyed by parameter id."""
        return self._data("observations") or {}

    def _observation(self, key: str) -> dict[str, Any]:
        """Return one observation, or an empty dict when it is missing."""
        return self._observations.get(key) or {}

    @property
    def _last_updated(self) -> datetime | None:
        """Return the time of the last successful update."""
        last_updated = self._data("last_updated")
        return last_updated if isinstance(last_updated, datetime) else None

    def _last_updated_attribute(self) -> dict[str, str]:
        """Return the last_updated state attribute, when known."""
        last_updated = self._last_updated
        return {"last_updated": last_updated.isoformat()} if last_updated else {}

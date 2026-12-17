"""DMI Weather integration for Home Assistant.

This integration provides weather data from the Danish Meteorological Institute (DMI).
"""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .api import DMIApiClient
from .const import CONF_SETUP_TYPE, DOMAIN, SETUP_TYPE_SEA
from .coordinator import DMIDataUpdateCoordinator

PLATFORMS: list[Platform] = [Platform.WEATHER, Platform.SENSOR]


def _entry_platforms(entry: ConfigEntry) -> list[Platform]:
    """Return the platforms of a config entry; sea-level entries have no weather entity."""
    if entry.data.get(CONF_SETUP_TYPE) == SETUP_TYPE_SEA:
        return [Platform.SENSOR]
    return PLATFORMS


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up DMI Weather from a config entry."""
    coordinator = DMIDataUpdateCoordinator(hass, entry, DMIApiClient(async_get_clientsession(hass)))
    await coordinator.async_config_entry_first_refresh()

    hass.data.setdefault(DOMAIN, {})[entry.entry_id] = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, _entry_platforms(entry))
    entry.async_on_unload(entry.add_update_listener(async_reload_entry))
    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a config entry."""
    unload_ok = await hass.config_entries.async_unload_platforms(entry, _entry_platforms(entry))
    if unload_ok:
        hass.data[DOMAIN].pop(entry.entry_id)
    return unload_ok


async def async_reload_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Reload the config entry when options change."""
    await hass.config_entries.async_reload(entry.entry_id)

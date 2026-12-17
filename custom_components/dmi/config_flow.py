"""Config flow for DMI Weather integration."""

from __future__ import annotations

import hashlib
import json
import logging
import math
from collections.abc import Awaitable, Callable, Mapping
from typing import Any

import voluptuous as vol
from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.core import callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import (
    BooleanSelector,
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
)

from .api import CannotConnect, DMIApiClient
from .const import (
    CONF_BACKUP_PARAMETERS,
    CONF_BACKUP_STATION_NAME_SUFFIX,
    CONF_BACKUP_STATIONS,
    CONF_HAS_SEA_OBSERVATIONS,
    CONF_INCLUDE_FORECAST,
    CONF_LATITUDE,
    CONF_LONGITUDE,
    CONF_LOW_ASTRONOMICAL_TIDE,
    CONF_MEAN_LOW_WATER_SPRING,
    CONF_SEA_OBSERVATION_LATITUDE,
    CONF_SEA_OBSERVATION_LONGITUDE,
    CONF_SEA_OBSERVATION_STATION_ID,
    CONF_SEA_OBSERVATION_STATION_NAME,
    CONF_SETUP_TYPE,
    CONF_STATION_ID,
    CONF_STATION_NAME,
    CONF_TIDEWATER_LATITUDE,
    CONF_TIDEWATER_LONGITUDE,
    CONF_TIDEWATER_STATION_ID,
    CONF_TIDEWATER_STATION_NAME,
    CONF_UPDATE_INTERVAL,
    CONF_USE_COORDINATES,
    DEFAULT_STATION_NAME,
    DEFAULT_UPDATE_INTERVAL,
    DOMAIN,
    SEA_SENSOR_TYPES_BY_KEY,
    SENSOR_TYPES_BY_KEY,
    SETUP_TYPE_ADVANCED,
    SETUP_TYPE_NORMAL,
    SETUP_TYPE_SEA,
)

_LOGGER = logging.getLogger(__name__)

CONF_BACKUP_STATION_COUNT = "backup_station_count"
MAX_BACKUP_STATIONS = 3
EARTH_RADIUS_KM = 6371.0


def _distance_km(
    latitude_a: float,
    longitude_a: float,
    latitude_b: float,
    longitude_b: float,
) -> float:
    """Return the great-circle distance between two coordinates."""
    lat_a = math.radians(latitude_a)
    lat_b = math.radians(latitude_b)
    lat_delta = lat_b - lat_a
    lon_delta = math.radians(longitude_b - longitude_a)
    haversine = (
        math.sin(lat_delta / 2) ** 2
        + math.cos(lat_a) * math.cos(lat_b) * math.sin(lon_delta / 2) ** 2
    )
    return EARTH_RADIUS_KM * 2 * math.asin(math.sqrt(haversine))


def _station_id(station: Mapping[str, Any]) -> str:
    """Return a station's id as a string, or an empty string when missing."""
    return str(station.get("stationId") or "")


def _station_label(station: Mapping[str, Any]) -> str:
    """Return a station's name, falling back to its id."""
    return str(station.get("name") or station["stationId"])


def _station_details(
    station: Mapping[str, Any],
    id_key: str,
    name_key: str,
    latitude_key: str,
    longitude_key: str,
) -> dict[str, Any]:
    """Return a station's id, name and position under the given entry keys."""
    return {
        id_key: str(station["stationId"]),
        name_key: _station_label(station),
        latitude_key: station.get("latitude"),
        longitude_key: station.get("longitude"),
    }


def _select(
    options: list[dict[str, str]],
    *,
    multiple: bool = False,
    mode: SelectSelectorMode = SelectSelectorMode.LIST,
) -> SelectSelector:
    """Build a select selector over value/label options."""
    return SelectSelector(SelectSelectorConfig(options=options, multiple=multiple, mode=mode))


def _station_options(stations: list[dict[str, Any]]) -> list[dict[str, str]]:
    """Build selector options for stations, deduplicated and sorted by label."""
    options_by_id: dict[str, dict[str, str]] = {}
    for station in stations:
        station_id = _station_id(station)
        if not station_id:
            continue
        name = station.get("name") or f"Station {station_id}"
        label = f"{name} ({station_id})"
        if station.get(CONF_HAS_SEA_OBSERVATIONS) is False:
            label += " — prediction only"
        options_by_id[station_id] = {"value": station_id, "label": label}
    return sorted(options_by_id.values(), key=lambda option: option["label"])


def _find_station(stations: list[dict[str, Any]], station_id: str) -> dict[str, Any] | None:
    """Return the station with the given id."""
    return next((station for station in stations if _station_id(station) == station_id), None)


def _parameter_name(parameter_id: str) -> str:
    """Return the sensor name of a weather parameter."""
    return str(SENSOR_TYPES_BY_KEY[parameter_id].name or parameter_id)


class DMIConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle a config flow for DMI Weather."""

    VERSION = 1

    def __init__(self) -> None:
        """Initialize the config flow."""
        self._stations: list[dict[str, Any]] = []
        self._sea_stations: list[dict[str, Any]] = []
        self._tidewater_stations: list[dict[str, Any]] = []
        self._sea_primary: dict[str, Any] | None = None
        self._advanced_primary: dict[str, Any] | None = None
        self._advanced_backup_count = 1
        self._advanced_backups: list[dict[str, Any]] = []
        self._advanced_pending_backup: dict[str, Any] | None = None

    @property
    def _backup_placeholder(self) -> dict[str, str]:
        """Return the 1-based number of the backup station being configured."""
        return {"backup_index": str(len(self._advanced_backups) + 1)}

    def _show_error(self, step_id: str, error: str, **placeholders: str) -> ConfigFlowResult:
        """Show a step that cannot continue, with only an error message."""
        return self.async_show_form(
            step_id=step_id,
            data_schema=vol.Schema({}),
            errors={"base": error},
            description_placeholders=placeholders or None,
        )

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Handle the initial step."""
        return self.async_show_menu(
            step_id="user",
            menu_options=["station", "advanced_primary", "sea"],
        )

    # --- Normal and advanced weather setups ---

    async def async_step_station(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle normal station selection step."""
        return await self._async_step_primary_station(
            "station", SETUP_TYPE_NORMAL, user_input, self._async_create_normal_entry
        )

    async def async_step_advanced_primary(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Select the primary station for the advanced flow."""
        return await self._async_step_primary_station(
            "advanced_primary", SETUP_TYPE_ADVANCED, user_input, self._async_start_advanced
        )

    async def _async_step_primary_station(
        self,
        step_id: str,
        setup_type: str,
        user_input: dict[str, Any] | None,
        on_selected: Callable[[dict[str, Any]], Awaitable[ConfigFlowResult]],
    ) -> ConfigFlowResult:
        """Select a primary weather station and whether to use HA's coordinates."""
        errors: dict[str, str] = {}
        if user_input is not None:
            station = _find_station(self._stations, str(user_input.get(CONF_STATION_ID, "")))
            if station is None:
                errors["base"] = "invalid_station"
            else:
                return await on_selected(
                    self._build_primary_entry_data(station, user_input, setup_type)
                )

        if not await self._async_load_stations():
            return self._show_error(step_id, "cannot_connect")

        return self.async_show_form(
            step_id=step_id,
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_STATION_ID): _select(_station_options(self._stations)),
                    vol.Optional(CONF_USE_COORDINATES, default=False): BooleanSelector(),
                }
            ),
            errors=errors,
        )

    def _build_primary_entry_data(
        self,
        station: Mapping[str, Any],
        user_input: Mapping[str, Any],
        setup_type: str,
    ) -> dict[str, Any]:
        """Build the stored entry data for a primary station."""
        use_coordinates = bool(user_input.get(CONF_USE_COORDINATES, False))
        if use_coordinates:
            latitude, longitude = self.hass.config.latitude, self.hass.config.longitude
        else:
            latitude, longitude = station.get("latitude"), station.get("longitude")

        return {
            CONF_SETUP_TYPE: setup_type,
            CONF_STATION_ID: _station_id(station),
            CONF_STATION_NAME: str(station.get("name") or DEFAULT_STATION_NAME),
            CONF_LATITUDE: latitude,
            CONF_LONGITUDE: longitude,
            CONF_USE_COORDINATES: use_coordinates,
        }

    async def _async_create_entry_once(
        self, unique_id: str, title: str, data: dict[str, Any]
    ) -> ConfigFlowResult:
        """Create the entry unless one with the same unique id exists."""
        await self.async_set_unique_id(unique_id)
        self._abort_if_unique_id_configured()
        return self.async_create_entry(title=title, data=data)

    async def _async_create_normal_entry(self, data: dict[str, Any]) -> ConfigFlowResult:
        """Create a normal single-station entry."""
        return await self._async_create_entry_once(
            f"dmi_{data[CONF_STATION_ID]}", data[CONF_STATION_NAME], data
        )

    async def _async_start_advanced(self, primary: dict[str, Any]) -> ConfigFlowResult:
        """Remember the advanced primary station and continue to the backups."""
        self._advanced_primary = primary
        self._advanced_backups = []
        self._advanced_backup_count = 1
        return await self.async_step_advanced_backup_count()

    async def async_step_advanced_backup_count(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Choose how many backup stations to configure."""
        if user_input is not None:
            self._advanced_backup_count = int(user_input[CONF_BACKUP_STATION_COUNT])
            self._advanced_backups = []
            return await self.async_step_advanced_backup_station()

        available_backup_count = len(self._get_available_backup_stations())
        if available_backup_count == 0:
            return self._show_error("advanced_backup_count", "no_backup_parameters")

        count_options = [
            {"value": str(count), "label": str(count)}
            for count in range(1, min(MAX_BACKUP_STATIONS, available_backup_count) + 1)
        ]
        return self.async_show_form(
            step_id="advanced_backup_count",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_BACKUP_STATION_COUNT, default="1"): _select(
                        count_options, mode=SelectSelectorMode.DROPDOWN
                    )
                }
            ),
        )

    async def async_step_advanced_backup_station(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Choose a backup station."""
        errors: dict[str, str] = {}

        if user_input is not None:
            station_id = str(user_input.get(CONF_STATION_ID, ""))
            station = _find_station(self._stations, station_id)
            selected_backup_ids = {
                str(backup[CONF_STATION_ID]) for backup in self._advanced_backups
            }

            if station is None:
                errors["base"] = "invalid_station"
            elif station_id == str(self._advanced_primary[CONF_STATION_ID]):
                errors["base"] = "backup_matches_primary"
            elif station_id in selected_backup_ids:
                errors["base"] = "duplicate_backup_station"
            elif not self._get_backup_parameter_ids(station):
                errors["base"] = "no_backup_parameters"
            else:
                self._advanced_pending_backup = {
                    CONF_STATION_ID: station_id,
                    CONF_STATION_NAME: station.get("name"),
                    CONF_LATITUDE: station.get("latitude"),
                    CONF_LONGITUDE: station.get("longitude"),
                    CONF_BACKUP_STATION_NAME_SUFFIX: bool(
                        user_input.get(CONF_BACKUP_STATION_NAME_SUFFIX, False)
                    ),
                }
                return await self.async_step_advanced_backup_parameters()

        backup_station_options = _station_options(self._get_available_backup_stations())
        if not backup_station_options:
            if self._advanced_backups:
                return await self.async_step_advanced_no_more_backups()
            return self._show_error(
                "advanced_backup_station", "no_backup_parameters", **self._backup_placeholder
            )

        return self.async_show_form(
            step_id="advanced_backup_station",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_STATION_ID): _select(backup_station_options),
                    vol.Optional(CONF_BACKUP_STATION_NAME_SUFFIX, default=True): BooleanSelector(),
                }
            ),
            errors=errors,
            description_placeholders=self._backup_placeholder,
        )

    async def async_step_advanced_backup_parameters(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Choose which backup parameters to import from the pending backup station."""
        errors: dict[str, str] = {}

        if self._advanced_pending_backup is None:
            return await self.async_step_advanced_backup_station()

        pending_station = _find_station(
            self._stations, str(self._advanced_pending_backup[CONF_STATION_ID])
        )
        if pending_station is None:
            self._advanced_pending_backup = None
            return await self.async_step_advanced_backup_station()

        available_parameters = self._get_backup_parameter_ids(pending_station)

        if user_input is not None:
            selected = {
                str(parameter_id) for parameter_id in user_input.get(CONF_BACKUP_PARAMETERS, [])
            }
            selected_parameters = [
                parameter_id for parameter_id in available_parameters if parameter_id in selected
            ]
            if not selected_parameters:
                errors["base"] = "no_backup_parameters"
            else:
                self._advanced_backups.append(
                    {**self._advanced_pending_backup, CONF_BACKUP_PARAMETERS: selected_parameters}
                )
                self._advanced_pending_backup = None
                if len(self._advanced_backups) >= self._advanced_backup_count:
                    return await self._async_create_advanced_entry()
                if not self._get_available_backup_stations():
                    return await self.async_step_advanced_no_more_backups()
                return await self.async_step_advanced_backup_station()

        parameter_options = [
            {"value": parameter_id, "label": _parameter_name(parameter_id)}
            for parameter_id in available_parameters
        ]
        return self.async_show_form(
            step_id="advanced_backup_parameters",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_BACKUP_PARAMETERS, default=available_parameters): (
                        _select(parameter_options, multiple=True)
                    ),
                }
            ),
            errors=errors,
            description_placeholders={
                **self._backup_placeholder,
                "backup_station_name": str(
                    self._advanced_pending_backup.get(CONF_STATION_NAME) or ""
                ),
            },
        )

    async def async_step_advanced_no_more_backups(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Finish advanced setup when no remaining station can add new data."""
        if user_input is not None:
            return await self._async_create_advanced_entry()
        return self.async_show_form(step_id="advanced_no_more_backups", data_schema=vol.Schema({}))

    async def _async_create_advanced_entry(self) -> ConfigFlowResult:
        """Create an advanced composite entry.

        The unique id hashes the station selection, so the same primary station
        can be combined with different backups.
        """
        if self._advanced_primary is None:
            return await self.async_step_user()

        entry_data = {**self._advanced_primary, CONF_BACKUP_STATIONS: self._advanced_backups}
        hash_payload = {
            CONF_STATION_ID: entry_data[CONF_STATION_ID],
            CONF_USE_COORDINATES: entry_data[CONF_USE_COORDINATES],
            CONF_BACKUP_STATIONS: [
                {
                    CONF_STATION_ID: backup[CONF_STATION_ID],
                    CONF_BACKUP_PARAMETERS: sorted(backup[CONF_BACKUP_PARAMETERS]),
                    CONF_BACKUP_STATION_NAME_SUFFIX: backup[CONF_BACKUP_STATION_NAME_SUFFIX],
                }
                for backup in self._advanced_backups
            ],
        }
        hash_digest = hashlib.sha1(
            json.dumps(hash_payload, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest()[:12]

        return await self._async_create_entry_once(
            f"dmi_advanced_{entry_data[CONF_STATION_ID]}_{hash_digest}",
            f"{entry_data[CONF_STATION_NAME]} + backups",
            entry_data,
        )

    def _get_available_backup_stations(self) -> list[dict[str, Any]]:
        """Return backup stations that can add at least one new supported parameter."""
        if self._advanced_primary is None:
            return []

        unavailable_ids = {
            str(self._advanced_primary[CONF_STATION_ID]),
            *(str(backup[CONF_STATION_ID]) for backup in self._advanced_backups),
        }
        return [
            station
            for station in self._stations
            if _station_id(station)
            and _station_id(station) not in unavailable_ids
            and self._get_backup_parameter_ids(station)
        ]

    def _get_backup_parameter_ids(self, backup_station: Mapping[str, Any]) -> list[str]:
        """Return supported backup parameters not already owned by the composite entry."""
        primary_station = _find_station(
            self._stations, str(self._advanced_primary[CONF_STATION_ID])
        )
        unavailable_parameters = {
            *primary_station.get("parameterId", []),
            *(
                parameter_id
                for backup in self._advanced_backups
                for parameter_id in backup.get(CONF_BACKUP_PARAMETERS, [])
            ),
        }
        return sorted(
            (
                parameter_id
                for parameter_id in backup_station.get("parameterId", [])
                if parameter_id in SENSOR_TYPES_BY_KEY
                and parameter_id not in unavailable_parameters
            ),
            key=_parameter_name,
        )

    # --- Sea-level setup ---

    async def async_step_sea(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Handle tide-gauge station selection."""
        errors: dict[str, str] = {}

        if user_input is not None:
            station = _find_station(self._sea_stations, str(user_input.get(CONF_STATION_ID, "")))
            if station is None:
                errors["base"] = "invalid_station"
            else:
                self._sea_primary = {
                    CONF_SETUP_TYPE: SETUP_TYPE_SEA,
                    CONF_STATION_ID: _station_id(station),
                    CONF_STATION_NAME: str(station.get("name") or "DMI Sea Level"),
                    CONF_LATITUDE: station.get("latitude"),
                    CONF_LONGITUDE: station.get("longitude"),
                    CONF_HAS_SEA_OBSERVATIONS: station.get(CONF_HAS_SEA_OBSERVATIONS, True),
                    CONF_USE_COORDINATES: False,
                }
                if self._sea_primary[CONF_HAS_SEA_OBSERVATIONS]:
                    return await self.async_step_tidewater_station()
                return await self.async_step_sea_observation_station()

        if not await self._async_load_sea_stations():
            return self._show_error("sea", "cannot_connect")

        return self.async_show_form(
            step_id="sea",
            data_schema=vol.Schema(
                {vol.Required(CONF_STATION_ID): _select(_station_options(self._sea_stations))}
            ),
            errors=errors,
        )

    async def async_step_sea_observation_station(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Confirm the nearest observation source for a prediction-only station."""
        if self._sea_primary is None:
            return await self.async_step_sea()
        if not self._sea_observation_stations():
            return self._show_error("sea_observation_station", "no_observation_station")
        return self._show_nearest_station_menu(
            "sea_observation_station",
            "observation_station",
            self._sea_observation_stations(),
            ["sea_observation_accept", "sea_observation_change"],
        )

    async def async_step_sea_observation_accept(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Use the nearest observation-capable sea station."""
        if self._sea_primary is None:
            return await self.async_step_sea()
        if not self._sea_observation_stations():
            return await self.async_step_sea_observation_station()
        self._store_sea_observation_station(self._nearest(self._sea_observation_stations()))
        return await self.async_step_tidewater_station()

    async def async_step_sea_observation_change(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Allow selection of a different observation-capable sea station."""
        if self._sea_primary is None:
            return await self.async_step_sea()

        observation_stations = self._sea_observation_stations()
        if not observation_stations:
            return await self.async_step_sea_observation_station()

        errors: dict[str, str] = {}
        if user_input is not None:
            station = _find_station(
                observation_stations, str(user_input.get(CONF_SEA_OBSERVATION_STATION_ID, ""))
            )
            if station is None:
                errors["base"] = "invalid_station"
            else:
                self._store_sea_observation_station(station)
                return await self.async_step_tidewater_station()

        return self._show_nearest_station_form(
            "sea_observation_change", CONF_SEA_OBSERVATION_STATION_ID, observation_stations, errors
        )

    async def async_step_tidewater_station(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Confirm the automatically matched astronomical prediction station."""
        if self._sea_primary is None:
            return await self.async_step_sea()
        if not await self._async_load_tidewater_stations():
            return self._show_error("tidewater_station", "cannot_connect")
        return self._show_nearest_station_menu(
            "tidewater_station",
            "prediction_station",
            self._tidewater_stations,
            ["tidewater_accept", "tidewater_change"],
        )

    async def async_step_tidewater_accept(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Use the automatically matched astronomical prediction station."""
        if self._sea_primary is None:
            return await self.async_step_sea()
        if not await self._async_load_tidewater_stations():
            return self._show_error("tidewater_accept", "cannot_connect")
        return await self._async_create_sea_entry(self._nearest(self._tidewater_stations))

    async def async_step_tidewater_change(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Allow explicit selection of a different prediction station."""
        if self._sea_primary is None:
            return await self.async_step_sea()
        if not await self._async_load_tidewater_stations():
            return self._show_error("tidewater_change", "cannot_connect")

        errors: dict[str, str] = {}
        if user_input is not None:
            prediction_station = _find_station(
                self._tidewater_stations, str(user_input.get(CONF_TIDEWATER_STATION_ID, ""))
            )
            if prediction_station is None:
                errors["base"] = "invalid_station"
            else:
                return await self._async_create_sea_entry(prediction_station)

        return self._show_nearest_station_form(
            "tidewater_change", CONF_TIDEWATER_STATION_ID, self._tidewater_stations, errors
        )

    async def _async_create_sea_entry(
        self,
        prediction_station: Mapping[str, Any],
    ) -> ConfigFlowResult:
        """Create a sea entry with observation and prediction station data."""
        if self._sea_primary is None:
            return await self.async_step_sea()

        data = {
            **self._sea_primary,
            **_station_details(
                prediction_station,
                CONF_TIDEWATER_STATION_ID,
                CONF_TIDEWATER_STATION_NAME,
                CONF_TIDEWATER_LATITUDE,
                CONF_TIDEWATER_LONGITUDE,
            ),
            CONF_LOW_ASTRONOMICAL_TIDE: prediction_station.get("lowAstronomicalTide"),
            CONF_MEAN_LOW_WATER_SPRING: prediction_station.get("meanLowWaterSpring"),
        }
        return await self._async_create_entry_once(
            f"dmi_sea_{self._sea_primary[CONF_STATION_ID]}",
            str(self._sea_primary[CONF_STATION_NAME]),
            data,
        )

    def _sea_observation_stations(self) -> list[dict[str, Any]]:
        """Return sea stations capable of supplying observations."""
        return [
            station
            for station in self._sea_stations
            if station.get(CONF_HAS_SEA_OBSERVATIONS) is True
        ]

    def _store_sea_observation_station(self, station: Mapping[str, Any]) -> None:
        """Store the selected observation source in the pending sea entry."""
        if self._sea_primary is None:
            return
        self._sea_primary.update(
            _station_details(
                station,
                CONF_SEA_OBSERVATION_STATION_ID,
                CONF_SEA_OBSERVATION_STATION_NAME,
                CONF_SEA_OBSERVATION_LATITUDE,
                CONF_SEA_OBSERVATION_LONGITUDE,
            )
        )

    def _distance_from_sea_station(self, station: Mapping[str, Any]) -> float:
        """Return a station's distance from the selected sea station, or infinity."""
        if self._sea_primary is None:
            return math.inf
        try:
            return _distance_km(
                float(self._sea_primary[CONF_LATITUDE]),
                float(self._sea_primary[CONF_LONGITUDE]),
                float(station["latitude"]),
                float(station["longitude"]),
            )
        except (KeyError, TypeError, ValueError):
            return math.inf

    def _nearest(self, stations: list[dict[str, Any]]) -> dict[str, Any]:
        """Return the station closest to the selected sea station."""
        return min(stations, key=self._distance_from_sea_station)

    def _show_nearest_station_menu(
        self,
        step_id: str,
        placeholder_prefix: str,
        stations: list[dict[str, Any]],
        menu_options: list[str],
    ) -> ConfigFlowResult:
        """Offer to accept the nearest station or choose another one."""
        nearest = self._nearest(stations)
        return self.async_show_menu(
            step_id=step_id,
            menu_options=menu_options,
            description_placeholders={
                f"{placeholder_prefix}_name": _station_label(nearest),
                f"{placeholder_prefix}_id": str(nearest["stationId"]),
                "distance": f"{self._distance_from_sea_station(nearest):.1f}",
            },
        )

    def _show_nearest_station_form(
        self,
        step_id: str,
        field: str,
        stations: list[dict[str, Any]],
        errors: dict[str, str],
    ) -> ConfigFlowResult:
        """Show stations ordered by distance, preselecting the nearest."""
        options: list[dict[str, str]] = []
        for station in sorted(
            stations,
            key=lambda item: (self._distance_from_sea_station(item), str(item.get("name") or "")),
        ):
            station_id = str(station["stationId"])
            distance = self._distance_from_sea_station(station)
            distance_label = f" — {distance:.1f} km" if math.isfinite(distance) else ""
            options.append(
                {
                    "value": station_id,
                    "label": f"{_station_label(station)} ({station_id}){distance_label}",
                }
            )

        return self.async_show_form(
            step_id=step_id,
            data_schema=vol.Schema(
                {
                    vol.Required(field, default=str(self._nearest(stations)["stationId"])): (
                        _select(options)
                    )
                }
            ),
            errors=errors,
        )

    # --- Station catalogs ---

    async def _async_fetch_catalog(
        self,
        fetch: Callable[[DMIApiClient], Awaitable[list[dict[str, Any]]]],
        api_name: str,
        description: str,
    ) -> list[dict[str, Any]] | None:
        """Fetch a station catalog from a DMI API, logging and returning None on failure."""
        try:
            return await fetch(DMIApiClient(async_get_clientsession(self.hass)))
        except CannotConnect as err:
            _LOGGER.error("Cannot connect to %s: %s", api_name, err)
        except Exception as err:  # pragma: no cover - defensive path
            _LOGGER.exception("Unexpected error fetching %s: %s", description, err)
        return None

    async def _async_load_stations(self) -> bool:
        """Load the weather station catalog once."""
        if not self._stations:
            stations = await self._async_fetch_catalog(
                lambda api: api.get_stations(active_only=True), "DMI API", "stations"
            )
            if stations is not None:
                _LOGGER.debug("Fetched %d stations from DMI API", len(stations))
            self._stations = stations or []
        return bool(self._stations)

    async def _async_load_tidewater_stations(self) -> bool:
        """Load the astronomical prediction station catalog once."""
        if not self._tidewater_stations:
            stations = await self._async_fetch_catalog(
                lambda api: api.get_tidewater_stations(),
                "DMI tidewater API",
                "prediction stations",
            )
            if stations is not None:
                _LOGGER.debug("Fetched %d astronomical prediction stations", len(stations))
            self._tidewater_stations = stations or []
        return bool(self._tidewater_stations)

    async def _async_load_sea_stations(self) -> bool:
        """Load observation gauges and prediction-only sea-level stations.

        Either catalog alone is enough to continue, so a failure of one is only logged.
        """
        if self._sea_stations:
            return True

        gauges = await self._async_fetch_catalog(
            lambda api: api.get_sea_stations(active_only=True),
            "DMI oceanObs API",
            "tide-gauge stations",
        )
        observation_stations = [
            station
            for station in gauges or []
            if station.get("validTo") is None
            and any(
                parameter_id in SEA_SENSOR_TYPES_BY_KEY
                for parameter_id in station.get("parameterId", [])
            )
        ]
        if gauges is not None:
            _LOGGER.debug("Fetched %d supported tide-gauge stations", len(observation_stations))
        await self._async_load_tidewater_stations()

        stations_by_id = {
            _station_id(station): {**station, CONF_HAS_SEA_OBSERVATIONS: True}
            for station in observation_stations
            if _station_id(station)
        }
        for station in self._tidewater_stations:
            station_id = _station_id(station)
            if station_id and station_id not in stations_by_id:
                stations_by_id[station_id] = {
                    **station,
                    "parameterId": [],
                    CONF_HAS_SEA_OBSERVATIONS: False,
                }

        self._sea_stations = list(stations_by_id.values())
        _LOGGER.debug(
            "Offering %d sea-level stations (%d prediction-only)",
            len(self._sea_stations),
            sum(station[CONF_HAS_SEA_OBSERVATIONS] is False for station in self._sea_stations),
        )
        return bool(self._sea_stations)

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        """Get the options flow for this handler."""
        return DMIOptionsFlowHandler()


class DMIOptionsFlowHandler(OptionsFlow):
    """Handle options flow for DMI Weather."""

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        """Manage the options."""
        if user_input is not None:
            return self.async_create_entry(title="", data=user_input)

        options = self.config_entry.options
        schema: dict[vol.Marker, Any] = {
            vol.Optional(
                CONF_UPDATE_INTERVAL,
                default=options.get(CONF_UPDATE_INTERVAL, DEFAULT_UPDATE_INTERVAL // 60),
            ): NumberSelector(
                NumberSelectorConfig(
                    min=10,
                    max=60,
                    step=1,
                    mode=NumberSelectorMode.SLIDER,
                    unit_of_measurement="minutes",
                )
            )
        }
        # Sea-level entries have no weather forecast.
        if self.config_entry.data.get(CONF_SETUP_TYPE) != SETUP_TYPE_SEA:
            schema[
                vol.Optional(
                    CONF_INCLUDE_FORECAST, default=options.get(CONF_INCLUDE_FORECAST, True)
                )
            ] = BooleanSelector()

        return self.async_show_form(step_id="init", data_schema=vol.Schema(schema))

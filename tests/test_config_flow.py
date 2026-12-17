"""Tests for the DMI config flow."""

from __future__ import annotations

from collections.abc import Generator
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from homeassistant import config_entries
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType

from custom_components.dmi.api import CannotConnect
from custom_components.dmi.config_flow import DMIConfigFlow
from custom_components.dmi.const import (
    CONF_BACKUP_PARAMETERS,
    CONF_BACKUP_STATION_NAME_SUFFIX,
    CONF_BACKUP_STATIONS,
    CONF_HAS_SEA_OBSERVATIONS,
    CONF_INCLUDE_FORECAST,
    CONF_SEA_OBSERVATION_STATION_ID,
    CONF_SEA_OBSERVATION_STATION_NAME,
    CONF_SETUP_TYPE,
    CONF_STATION_ID,
    CONF_TIDEWATER_STATION_ID,
    CONF_UPDATE_INTERVAL,
    CONF_USE_COORDINATES,
    DOMAIN,
)
from tests.ha_test_compat import MockConfigEntry


@pytest.fixture
def mock_stations() -> list[dict[str, Any]]:
    """Return mock station list matching the parsed API response."""
    return [
        {
            "stationId": "06180",
            "name": "Københavns Lufthavn",
            "latitude": 55.614,
            "longitude": 12.6455,
            "type": "Synop",
            "parameterId": ["temp_dry", "humidity", "wind_speed", "pressure_at_sea"],
        },
        {
            "stationId": "06070",
            "name": "Aarhus Lufthavn",
            "latitude": 56.3031,
            "longitude": 10.6195,
            "type": "Synop",
            "parameterId": ["temp_dry", "humidity"],
        },
    ]


def _station(
    station_id: str,
    name: str,
    latitude: float,
    longitude: float,
    parameter_ids: list[str],
) -> dict[str, Any]:
    """Return a parsed weather station as the API client returns it."""
    return {
        "stationId": station_id,
        "name": name,
        "latitude": latitude,
        "longitude": longitude,
        "parameterId": parameter_ids,
    }


@pytest.fixture
def flow_api() -> Generator[MagicMock]:
    """Patch the API client used by the config flow."""
    api = MagicMock()
    with patch("custom_components.dmi.config_flow.DMIApiClient", return_value=api):
        yield api


async def _start_flow(hass: HomeAssistant, menu_option: str) -> dict[str, Any]:
    """Start a user flow and choose a setup type from the menu."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    return await _choose(hass, result, menu_option)


async def _start_advanced_flow(hass: HomeAssistant) -> dict[str, Any]:
    """Start the advanced flow with Landbohojskolen (06186) as primary station."""
    result = await _start_flow(hass, "advanced_primary")
    return await _configure(hass, result, {CONF_STATION_ID: "06186", CONF_USE_COORDINATES: False})


async def _choose(hass: HomeAssistant, result: dict[str, Any], menu_option: str) -> dict[str, Any]:
    """Choose an option from the menu shown by the current step."""
    assert result["type"] == FlowResultType.MENU
    return await _configure(hass, result, {"next_step_id": menu_option})


async def _configure(
    hass: HomeAssistant, result: dict[str, Any], user_input: dict[str, Any]
) -> dict[str, Any]:
    """Submit user input to the current flow step."""
    return await hass.config_entries.flow.async_configure(result["flow_id"], user_input)


def _select_all_backup_parameters(result: dict[str, Any]) -> dict[str, list[str]]:
    """Select every available backup parameter in the current form."""
    options = _selector_options(result, CONF_BACKUP_PARAMETERS)
    return {CONF_BACKUP_PARAMETERS: [option["value"] for option in options]}


def _selector_options(result: dict[str, Any], field_name: str) -> list[dict[str, str]]:
    """Return selector options for a schema field."""
    parameter_field = next(
        field for field in result["data_schema"].schema if field.schema == field_name
    )
    selector = result["data_schema"].schema[parameter_field]
    return list(selector.config["options"])


def _field_default(result: dict[str, Any], field_name: str) -> Any:
    """Return a schema field default."""
    field = next(field for field in result["data_schema"].schema if field.schema == field_name)
    return field.default()


def _select_backup_parameters(parameter_ids: list[str]) -> dict[str, list[str]]:
    """Return a backup parameter selection payload."""
    return {CONF_BACKUP_PARAMETERS: parameter_ids}


class TestDMIConfigFlow:
    """Test cases for DMIConfigFlow."""

    async def test_user_flow_shows_setup_menu(
        self,
        hass: HomeAssistant,
    ) -> None:
        """Test user step shows a menu with normal and advanced setup."""
        result = await hass.config_entries.flow.async_init(
            DOMAIN, context={"source": config_entries.SOURCE_USER}
        )

        assert result["type"] == FlowResultType.MENU
        assert set(result["menu_options"]) == {"station", "advanced_primary", "sea"}

    async def test_sea_flow_creates_tide_gauge_entry(
        self,
        hass: HomeAssistant,
        flow_api: MagicMock,
    ) -> None:
        """Test the sea setup path creates a distinct tide-gauge entry."""
        sea_stations = [
            {
                "stationId": "30017",
                "name": "Korsør",
                "latitude": 55.33,
                "longitude": 11.14,
                "type": "Tide-gauge-primary",
                "parameterId": ["sea_reg", "sealev_dvr", "sealev_ln", "tw"],
            },
            {
                "stationId": "unsupported",
                "name": "Unsupported",
                "parameterId": ["unknown"],
            },
            {
                "stationId": "ended",
                "name": "Ended Gauge",
                "parameterId": ["sealev_dvr"],
                "validTo": "2021-01-06T00:00:00Z",
            },
        ]
        flow_api.get_sea_stations = AsyncMock(return_value=sea_stations)
        flow_api.get_tidewater_stations = AsyncMock(
            return_value=[
                {
                    "stationId": "29395",
                    "name": "Korsør Fiskerihavn",
                    "latitude": 55.3323,
                    "longitude": 11.1309,
                    "lowAstronomicalTide": -22.7,
                    "meanLowWaterSpring": -14.5,
                },
                {
                    "stationId": "29393",
                    "name": "Korsør",
                    "latitude": 55.3306,
                    "longitude": 11.1422,
                    "lowAstronomicalTide": -23.8,
                    "meanLowWaterSpring": -15.0,
                },
            ]
        )

        result = await _start_flow(hass, "sea")
        options = _selector_options(result, CONF_STATION_ID)
        assert [option["value"] for option in options] == [
            "29393",
            "30017",
            "29395",
        ]
        result = await _configure(
            hass,
            result,
            {CONF_STATION_ID: "30017"},
        )
        assert result["step_id"] == "tidewater_station"
        assert result["type"] == FlowResultType.MENU
        assert set(result["menu_options"]) == {
            "tidewater_accept",
            "tidewater_change",
        }
        assert result["description_placeholders"] == {
            "prediction_station_name": "Korsør",
            "prediction_station_id": "29393",
            "distance": "0.2",
        }
        result = await _choose(hass, result, "tidewater_accept")

        assert result["type"] == FlowResultType.CREATE_ENTRY
        assert result["title"] == "Korsør"
        assert result["data"][CONF_SETUP_TYPE] == "sea"
        assert result["data"][CONF_STATION_ID] == "30017"
        assert result["data"][CONF_HAS_SEA_OBSERVATIONS] is True
        assert result["data"][CONF_TIDEWATER_STATION_ID] == "29393"
        assert result["data"]["tidewater_station_name"] == "Korsør"
        assert result["data"]["low_astronomical_tide"] == -23.8
        assert result["data"][CONF_USE_COORDINATES] is False

    async def test_sea_flow_creates_prediction_only_entry(
        self,
        hass: HomeAssistant,
        flow_api: MagicMock,
    ) -> None:
        """Test tide prediction locations without observations remain selectable."""
        kyndbyvaerket = {
            "stationId": "30121",
            "name": "Kyndbyværket Havn",
            "latitude": 55.8117,
            "longitude": 11.8773,
            "lowAstronomicalTide": -16.8,
            "meanLowWaterSpring": -9.8,
        }
        observation_station = _station(
            "30119", "Jægerspris Kignæs Havn", 55.8505, 11.9507, ["sea_reg"]
        )
        flow_api.get_sea_stations = AsyncMock(return_value=[observation_station])
        flow_api.get_tidewater_stations = AsyncMock(return_value=[kyndbyvaerket])

        result = await _start_flow(hass, "sea")
        options = _selector_options(result, CONF_STATION_ID)
        assert next(option for option in options if option["value"] == "30121") == {
            "value": "30121",
            "label": "Kyndbyværket Havn (30121) — prediction only",
        }

        result = await _configure(hass, result, {CONF_STATION_ID: "30121"})
        assert result["step_id"] == "sea_observation_station"
        assert result["description_placeholders"] == {
            "observation_station_name": "Jægerspris Kignæs Havn",
            "observation_station_id": "30119",
            "distance": "6.3",
        }
        result = await _choose(hass, result, "sea_observation_accept")
        assert result["step_id"] == "tidewater_station"
        assert result["description_placeholders"] == {
            "prediction_station_name": "Kyndbyværket Havn",
            "prediction_station_id": "30121",
            "distance": "0.0",
        }
        result = await _choose(hass, result, "tidewater_accept")

        assert result["type"] == FlowResultType.CREATE_ENTRY
        assert result["title"] == "Kyndbyværket Havn"
        assert result["data"][CONF_STATION_ID] == "30121"
        assert result["data"][CONF_TIDEWATER_STATION_ID] == "30121"
        assert result["data"][CONF_HAS_SEA_OBSERVATIONS] is False
        assert result["data"][CONF_SEA_OBSERVATION_STATION_ID] == "30119"
        assert result["data"][CONF_SEA_OBSERVATION_STATION_NAME] == "Jægerspris Kignæs Havn"
        assert result["data"]["latitude"] == 55.8117
        flow_api.get_sea_stations.assert_awaited_once_with(active_only=True)
        flow_api.get_tidewater_stations.assert_awaited_once()

    async def test_prediction_only_flow_allows_observation_source_change(
        self,
        hass: HomeAssistant,
        flow_api: MagicMock,
    ) -> None:
        """Test a different live-observation source can be selected explicitly."""
        observation_stations = [
            _station("30119", "Jægerspris Kignæs Havn", 55.8505, 11.9507, ["sea_reg"]),
            _station("30106", "Frederiksværk Havn", 55.9667, 12.0167, ["sea_reg"]),
        ]
        prediction_station = {
            "stationId": "30121",
            "name": "Kyndbyværket Havn",
            "latitude": 55.8117,
            "longitude": 11.8773,
        }
        flow_api.get_sea_stations = AsyncMock(return_value=observation_stations)
        flow_api.get_tidewater_stations = AsyncMock(return_value=[prediction_station])

        result = await _start_flow(hass, "sea")
        result = await _configure(hass, result, {CONF_STATION_ID: "30121"})
        result = await _choose(hass, result, "sea_observation_change")

        assert result["step_id"] == "sea_observation_change"
        source_options = _selector_options(result, CONF_SEA_OBSERVATION_STATION_ID)
        assert [option["value"] for option in source_options] == ["30119", "30106"]
        assert _field_default(result, CONF_SEA_OBSERVATION_STATION_ID) == "30119"
        result = await _configure(
            hass,
            result,
            {CONF_SEA_OBSERVATION_STATION_ID: "30106"},
        )
        assert result["step_id"] == "tidewater_station"
        result = await _choose(hass, result, "tidewater_accept")

        assert result["type"] == FlowResultType.CREATE_ENTRY
        assert result["data"][CONF_SEA_OBSERVATION_STATION_ID] == "30106"
        assert result["data"][CONF_SEA_OBSERVATION_STATION_NAME] == "Frederiksværk Havn"

    async def test_sea_flow_only_shows_station_selector_after_change_request(
        self,
        hass: HomeAssistant,
        flow_api: MagicMock,
    ) -> None:
        """Test alternate tide station selection is hidden behind an explicit action."""
        flow_api.get_sea_stations = AsyncMock(
            return_value=[_station("30017", "Korsør", 55.33, 11.14, ["sealev_dvr"])]
        )
        flow_api.get_tidewater_stations = AsyncMock(
            return_value=[
                {
                    "stationId": "29393",
                    "name": "Korsør",
                    "latitude": 55.3306,
                    "longitude": 11.1422,
                },
                {
                    "stationId": "29395",
                    "name": "Korsør Fiskerihavn",
                    "latitude": 55.3323,
                    "longitude": 11.1309,
                },
            ]
        )

        result = await _start_flow(hass, "sea")
        result = await _configure(hass, result, {CONF_STATION_ID: "30017"})
        result = await _choose(hass, result, "tidewater_change")

        assert result["type"] == FlowResultType.FORM
        assert result["step_id"] == "tidewater_change"
        prediction_options = _selector_options(result, CONF_TIDEWATER_STATION_ID)
        assert [option["value"] for option in prediction_options] == [
            "29393",
            "29395",
        ]
        assert _field_default(result, CONF_TIDEWATER_STATION_ID) == "29393"
        result = await _configure(
            hass,
            result,
            {CONF_TIDEWATER_STATION_ID: "29395"},
        )

        assert result["type"] == FlowResultType.CREATE_ENTRY
        assert result["data"][CONF_TIDEWATER_STATION_ID] == "29395"
        assert result["data"]["tidewater_station_name"] == "Korsør Fiskerihavn"

    async def test_sea_flow_rejects_invalid_station_selection(
        self,
    ) -> None:
        """Test a stale or invalid tide-gauge selection is rejected."""
        flow = DMIConfigFlow()
        flow._sea_stations = [
            {
                "stationId": "30017",
                "name": "Korsør",
                "parameterId": ["sealev_dvr"],
            }
        ]

        result = await flow.async_step_sea({CONF_STATION_ID: "missing"})

        assert result["type"] == FlowResultType.FORM
        assert result["step_id"] == "sea"
        assert result["errors"]["base"] == "invalid_station"

    async def test_normal_flow_creates_entry(
        self,
        hass: HomeAssistant,
        flow_api: MagicMock,
        mock_stations: list[dict[str, Any]],
    ) -> None:
        """Test the normal setup path still creates a config entry."""
        flow_api.get_stations = AsyncMock(return_value=mock_stations)

        result = await _start_flow(hass, "station")
        result = await _configure(
            hass,
            result,
            {
                CONF_STATION_ID: "06180",
                CONF_USE_COORDINATES: False,
            },
        )

        assert result["type"] == FlowResultType.CREATE_ENTRY
        assert result["title"] == "Københavns Lufthavn"
        assert result["data"][CONF_SETUP_TYPE] == "normal"
        assert result["data"][CONF_STATION_ID] == "06180"

    async def test_advanced_flow_creates_composite_entry(
        self,
        hass: HomeAssistant,
        flow_api: MagicMock,
    ) -> None:
        """Test the advanced flow creates a composite entry."""
        advanced_stations = [
            _station("06186", "Landbohojskolen", 55.68, 12.53, ["temp_dry", "humidity"]),
            _station(
                "06187",
                "Kobenhavns Toldbod",
                55.69,
                12.60,
                ["radia_glob", "sun_last1h_glob", "temp_dry"],
            ),
        ]
        flow_api.get_stations = AsyncMock(return_value=advanced_stations)

        result = await _start_flow(hass, "advanced_primary")
        result = await _configure(
            hass,
            result,
            {
                CONF_STATION_ID: "06186",
                CONF_USE_COORDINATES: False,
            },
        )
        result = await _configure(
            hass,
            result,
            {"backup_station_count": "1"},
        )
        backup_options = _selector_options(result, CONF_STATION_ID)
        assert {option["value"] for option in backup_options} == {"06187"}
        suffix_field = next(
            field
            for field in result["data_schema"].schema
            if field.schema == CONF_BACKUP_STATION_NAME_SUFFIX
        )
        assert suffix_field.default() is True

        result = await _configure(
            hass,
            result,
            {
                CONF_STATION_ID: "06187",
                CONF_BACKUP_STATION_NAME_SUFFIX: True,
            },
        )
        assert _field_default(result, CONF_BACKUP_PARAMETERS) == [
            "radia_glob",
            "sun_last1h_glob",
        ]
        result = await _configure(
            hass,
            result,
            {},
        )

        assert result["type"] == FlowResultType.CREATE_ENTRY
        assert result["data"][CONF_SETUP_TYPE] == "advanced"
        assert result["data"][CONF_STATION_ID] == "06186"
        assert result["data"][CONF_BACKUP_STATIONS][0][CONF_STATION_ID] == "06187"
        assert result["data"][CONF_BACKUP_STATIONS][0][CONF_BACKUP_PARAMETERS] == [
            "radia_glob",
            "sun_last1h_glob",
        ]
        assert result["data"][CONF_BACKUP_STATIONS][0][CONF_BACKUP_STATION_NAME_SUFFIX] is True
        assert result["result"].unique_id == "dmi_advanced_06186_5c40fa7de507"

    async def test_advanced_flow_stores_selected_backup_parameter_subset(
        self,
        hass: HomeAssistant,
        flow_api: MagicMock,
    ) -> None:
        """Test advanced flow stores exactly the backup parameters the user selects."""
        stations = [
            _station("06186", "Landbohojskolen", 55.68, 12.53, ["temp_dry"]),
            _station(
                "06187",
                "Kobenhavns Toldbod",
                55.69,
                12.60,
                ["radia_glob", "sun_last1h_glob", "temp_dry"],
            ),
        ]
        flow_api.get_stations = AsyncMock(return_value=stations)

        result = await _start_advanced_flow(hass)
        result = await _configure(hass, result, {"backup_station_count": "1"})
        result = await _configure(
            hass,
            result,
            {CONF_STATION_ID: "06187", CONF_BACKUP_STATION_NAME_SUFFIX: False},
        )
        result = await _configure(
            hass,
            result,
            _select_backup_parameters(["radia_glob"]),
        )

        assert result["type"] == FlowResultType.CREATE_ENTRY
        assert result["data"][CONF_BACKUP_STATIONS][0][CONF_BACKUP_PARAMETERS] == ["radia_glob"]

    async def test_advanced_flow_filters_backup_station_options_to_new_parameters(
        self,
        hass: HomeAssistant,
        flow_api: MagicMock,
    ) -> None:
        """Test backup station options only include stations with new parameters."""
        stations = [
            _station("06186", "Landbohojskolen", 55.68, 12.53, ["temp_dry", "humidity"]),
            _station("06070", "Duplicate Parameters", 56.30, 10.61, ["temp_dry"]),
            _station("06187", "Solar Backup", 55.69, 12.60, ["radia_glob"]),
            _station("06188", "Sun Backup", 55.70, 12.61, ["sun_last1h_glob", "temp_dry"]),
        ]
        flow_api.get_stations = AsyncMock(return_value=stations)

        result = await _start_advanced_flow(hass)
        result = await _configure(hass, result, {"backup_station_count": "1"})

        backup_options = _selector_options(result, CONF_STATION_ID)
        assert {option["value"] for option in backup_options} == {"06187", "06188"}

    async def test_advanced_backup_count_is_capped_by_useful_station_count(
        self,
        hass: HomeAssistant,
        flow_api: MagicMock,
    ) -> None:
        """Test backup count only offers useful backup station counts."""
        stations = [
            _station("06186", "Landbohojskolen", 55.68, 12.53, ["temp_dry"]),
            _station("06187", "Kobenhavns Toldbod", 55.69, 12.60, ["radia_glob"]),
            _station("06070", "Aarhus Lufthavn", 56.30, 10.61, ["temp_dry"]),
        ]
        flow_api.get_stations = AsyncMock(return_value=stations)

        result = await _start_advanced_flow(hass)

        count_options = _selector_options(result, "backup_station_count")
        assert [option["value"] for option in count_options] == ["1"]

    async def test_advanced_flow_rejects_empty_backup_parameter_selection(
        self,
        hass: HomeAssistant,
        flow_api: MagicMock,
    ) -> None:
        """Test advanced flow rejects an empty backup parameter selection."""
        stations = [
            _station("06186", "Landbohojskolen", 55.68, 12.53, ["temp_dry"]),
            _station(
                "06187", "Kobenhavns Toldbod", 55.69, 12.60, ["radia_glob", "sun_last1h_glob"]
            ),
        ]
        flow_api.get_stations = AsyncMock(return_value=stations)

        result = await _start_advanced_flow(hass)
        result = await _configure(hass, result, {"backup_station_count": "1"})
        result = await _configure(
            hass,
            result,
            {CONF_STATION_ID: "06187", CONF_BACKUP_STATION_NAME_SUFFIX: False},
        )
        result = await _configure(
            hass,
            result,
            {CONF_BACKUP_PARAMETERS: []},
        )

        assert result["type"] == FlowResultType.FORM
        assert result["errors"]["base"] == "no_backup_parameters"

    async def test_advanced_flow_rejects_duplicate_or_primary_backup_station(
        self,
        hass: HomeAssistant,
        flow_api: MagicMock,
    ) -> None:
        """Test backup station validation."""
        stations = [
            _station("06186", "Landbohojskolen", 55.68, 12.53, ["temp_dry", "humidity"]),
            _station(
                "06187", "Kobenhavns Toldbod", 55.69, 12.60, ["radia_glob", "sun_last1h_glob"]
            ),
            _station("06070", "Aarhus Lufthavn", 56.30, 10.61, ["pressure_at_sea"]),
        ]
        flow_api.get_stations = AsyncMock(return_value=stations)

        result = await _start_advanced_flow(hass)
        result = await _configure(hass, result, {"backup_station_count": "2"})
        backup_options = _selector_options(result, CONF_STATION_ID)
        assert {option["value"] for option in backup_options} == {"06070", "06187"}

        flow = hass.config_entries.flow._progress[result["flow_id"]]
        result = await flow.async_step_advanced_backup_station(
            {CONF_STATION_ID: "06186", CONF_BACKUP_STATION_NAME_SUFFIX: False}
        )
        assert result["errors"]["base"] == "backup_matches_primary"

        result = await _configure(
            hass,
            result,
            {CONF_STATION_ID: "06187", CONF_BACKUP_STATION_NAME_SUFFIX: False},
        )
        result = await _configure(
            hass,
            result,
            _select_all_backup_parameters(result),
        )
        result = await flow.async_step_advanced_backup_station(
            {CONF_STATION_ID: "06187", CONF_BACKUP_STATION_NAME_SUFFIX: False}
        )

        assert result["errors"]["base"] == "duplicate_backup_station"

    async def test_advanced_flow_rejects_backup_without_missing_parameters(
        self,
        hass: HomeAssistant,
        flow_api: MagicMock,
    ) -> None:
        """Test flow stops early when no backup stations add new parameters."""
        stations = [
            _station("06186", "Landbohojskolen", 55.68, 12.53, ["temp_dry"]),
            _station("06187", "Kobenhavns Toldbod", 55.69, 12.60, ["temp_dry"]),
        ]
        flow_api.get_stations = AsyncMock(return_value=stations)

        result = await _start_advanced_flow(hass)

        assert result["errors"]["base"] == "no_backup_parameters"

    async def test_advanced_flow_excludes_parameters_claimed_by_previous_backups(
        self,
        hass: HomeAssistant,
        flow_api: MagicMock,
    ) -> None:
        """Test later backup stations only own still-unclaimed parameters."""
        stations = [
            _station("06186", "Landbohojskolen", 55.68, 12.53, ["temp_dry"]),
            _station(
                "06187", "Kobenhavns Toldbod", 55.69, 12.60, ["radia_glob", "sun_last1h_glob"]
            ),
            _station("06070", "Aarhus Lufthavn", 56.30, 10.61, ["radia_glob", "pressure_at_sea"]),
        ]
        flow_api.get_stations = AsyncMock(return_value=stations)

        result = await _start_advanced_flow(hass)
        result = await _configure(hass, result, {"backup_station_count": "2"})
        result = await _configure(
            hass,
            result,
            {CONF_STATION_ID: "06187", CONF_BACKUP_STATION_NAME_SUFFIX: False},
        )
        result = await _configure(
            hass,
            result,
            _select_all_backup_parameters(result),
        )
        result = await _configure(
            hass,
            result,
            {CONF_STATION_ID: "06070", CONF_BACKUP_STATION_NAME_SUFFIX: False},
        )
        result = await _configure(
            hass,
            result,
            _select_all_backup_parameters(result),
        )

        assert result["type"] == FlowResultType.CREATE_ENTRY
        backups = result["data"][CONF_BACKUP_STATIONS]
        assert backups[0][CONF_BACKUP_PARAMETERS] == ["radia_glob", "sun_last1h_glob"]
        assert backups[1][CONF_BACKUP_PARAMETERS] == ["pressure_at_sea"]

    async def test_advanced_flow_rejects_backup_with_only_claimed_parameters(
        self,
        hass: HomeAssistant,
        flow_api: MagicMock,
    ) -> None:
        """Test flow finishes when earlier backups claim all parameters."""
        stations = [
            _station("06186", "Landbohojskolen", 55.68, 12.53, ["temp_dry"]),
            _station("06187", "Kobenhavns Toldbod", 55.69, 12.60, ["radia_glob"]),
            _station("06070", "Aarhus Lufthavn", 56.30, 10.61, ["radia_glob", "temp_dry"]),
        ]
        flow_api.get_stations = AsyncMock(return_value=stations)

        result = await _start_advanced_flow(hass)
        result = await _configure(hass, result, {"backup_station_count": "2"})
        result = await _configure(
            hass,
            result,
            {CONF_STATION_ID: "06187", CONF_BACKUP_STATION_NAME_SUFFIX: False},
        )
        result = await _configure(
            hass,
            result,
            _select_all_backup_parameters(result),
        )
        assert result["type"] == FlowResultType.FORM
        assert result["step_id"] == "advanced_no_more_backups"

        result = await _configure(hass, result, {})

        assert result["type"] == FlowResultType.CREATE_ENTRY
        backups = result["data"][CONF_BACKUP_STATIONS]
        assert len(backups) == 1
        assert backups[0][CONF_BACKUP_PARAMETERS] == ["radia_glob"]

    async def test_normal_flow_duplicate_entry(
        self,
        hass: HomeAssistant,
        flow_api: MagicMock,
        mock_config_entry: MockConfigEntry,
        mock_stations: list[dict[str, Any]],
    ) -> None:
        """Test duplicate normal entry is prevented."""
        mock_config_entry.add_to_hass(hass)

        flow_api.get_stations = AsyncMock(return_value=mock_stations)

        result = await _start_flow(hass, "station")
        result = await _configure(
            hass,
            result,
            {CONF_STATION_ID: "06180", CONF_USE_COORDINATES: False},
        )

        assert result["type"] == FlowResultType.ABORT
        assert result["reason"] == "already_configured"

    async def test_flow_connection_error(
        self,
        hass: HomeAssistant,
        flow_api: MagicMock,
    ) -> None:
        """Test connection error shows form with error."""
        flow_api.get_stations = AsyncMock(side_effect=CannotConnect("Failed"))

        result = await _start_flow(hass, "station")

        assert result["type"] == FlowResultType.FORM
        assert result["errors"]["base"] == "cannot_connect"


class TestDMIOptionsFlow:
    """Test cases for DMI options flow."""

    async def test_options_flow_updates_options(
        self,
        hass: HomeAssistant,
        mock_config_entry: MockConfigEntry,
    ) -> None:
        """Test submitting options updates the entry."""
        mock_config_entry.add_to_hass(hass)

        result = await hass.config_entries.options.async_init(mock_config_entry.entry_id)
        result = await hass.config_entries.options.async_configure(
            result["flow_id"],
            {
                CONF_UPDATE_INTERVAL: 20,
                CONF_INCLUDE_FORECAST: False,
            },
        )

        assert result["type"] == FlowResultType.CREATE_ENTRY
        assert result["data"][CONF_UPDATE_INTERVAL] == 20
        assert result["data"][CONF_INCLUDE_FORECAST] is False

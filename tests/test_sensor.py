"""Tests for the DMI sensor entities."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from homeassistant.components.sensor import SensorDeviceClass, SensorStateClass
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity import EntityCategory

from custom_components.dmi import sensor as sensor_platform
from custom_components.dmi.const import (
    CONF_BACKUP_STATION_NAME_SUFFIX,
    CONF_BACKUP_STATIONS,
    CONF_LOW_ASTRONOMICAL_TIDE,
    CONF_MEAN_LOW_WATER_SPRING,
    CONF_SETUP_TYPE,
    CONF_SOURCE_STATION_ID,
    CONF_SOURCE_STATION_NAME,
    CONF_SOURCE_TYPE,
    CONF_STATION_ID,
    CONF_STATION_NAME,
    CONF_TIDEWATER_STATION_ID,
    CONF_TIDEWATER_STATION_NAME,
    DKSS_FORECAST_SENSOR,
    DOMAIN,
    LAST_FETCH_SENSOR,
    SEA_SENSOR_TYPES,
    SENSOR_TYPES,
    SETUP_TYPE_SEA,
    TIDEWATER_SENSOR_TYPES,
)
from custom_components.dmi.sensor import (
    DMIDKSSForecastSensor,
    DMILastFetchSensor,
    DMISensor,
    DMITidewaterSensor,
)
from tests.ha_test_compat import MockConfigEntry
from tests.helpers import make_coordinator

LAST_UPDATED = datetime(2024, 1, 15, 12, 0, 0, tzinfo=UTC)
SEA_LAST_UPDATED = datetime(2026, 7, 25, 9, 35, tzinfo=UTC)

SEA_ENTRY_DATA = {
    CONF_SETUP_TYPE: SETUP_TYPE_SEA,
    CONF_STATION_ID: "30017",
    CONF_STATION_NAME: "Korsør",
}
TIDEWATER_ENTRY_DATA = {
    CONF_TIDEWATER_STATION_ID: "29393",
    CONF_TIDEWATER_STATION_NAME: "Korsør",
    CONF_LOW_ASTRONOMICAL_TIDE: -23.8,
    CONF_MEAN_LOW_WATER_SPRING: -15.0,
}
TIDE_PREDICTIONS = [
    {
        "value": value,
        "prediction_time": prediction_time,
        "prediction_type": prediction_type,
        "created": created,
        "station_id": "29393",
    }
    for value, prediction_time, prediction_type, created in (
        (12.1, "2026-07-25T09:40:00Z", "10minutes", "2026-03-23T10:18:26Z"),
        (16.2, "2026-07-25T09:47:00Z", "maximum", "2026-03-23T09:30:10Z"),
        (-14.1, "2026-07-25T16:07:00Z", "minimum", "2026-03-23T09:30:10Z"),
    )
]
DKSS_FORECAST = {
    "collection_id": "dkss_idw",
    "model_latitude": 55.329,
    "model_longitude": 11.146,
    "forecast": [
        {"datetime": "2026-07-25T10:00:00Z", "value": 12.3},
        {"datetime": "2026-07-25T11:00:00Z", "value": 18.4},
        {"datetime": "2026-07-25T12:00:00Z", "value": 8.2},
    ],
}
BACKUP_RADIATION_DATA = {
    "observations": {
        "radia_glob": {
            "value": 240.0,
            "observed": "2024-01-15T12:00:00Z",
            "source_station_id": "06187",
            "source_station_name": "Kobenhavns Toldbod",
            "source_type": "backup",
        }
    },
    "last_updated": LAST_UPDATED,
}


def _description(descriptions, key: str):
    """Return the description with the given key."""
    return next(description for description in descriptions if description.key == key)


def _sea_entry(**data: Any) -> MockConfigEntry:
    """Return a sea-level config entry for Korsør."""
    return MockConfigEntry(domain=DOMAIN, title="Korsør", data={**SEA_ENTRY_DATA, **data})


class TestDMISensor:
    """Test cases for DMISensor entity."""

    @pytest.fixture
    def temp_sensor(
        self,
        mock_config_entry: MockConfigEntry,
        mock_coordinator_data: dict[str, Any],
    ) -> DMISensor:
        """Create a temperature sensor instance."""
        return DMISensor(
            make_coordinator(mock_config_entry, mock_coordinator_data),
            mock_config_entry,
            _description(SENSOR_TYPES, "temp_dry"),
        )

    def test_sensor_unique_id(
        self,
        temp_sensor: DMISensor,
        mock_config_entry: MockConfigEntry,
    ) -> None:
        """Test sensor unique ID format."""
        assert temp_sensor.unique_id == f"{mock_config_entry.entry_id}_temp_dry"

    def test_sensor_device_info(
        self,
        temp_sensor: DMISensor,
        mock_config_entry: MockConfigEntry,
    ) -> None:
        """Test sensor device info."""
        assert temp_sensor.device_info == DeviceInfo(
            identifiers={(DOMAIN, mock_config_entry.entry_id)},
            name="Københavns Lufthavn",
            manufacturer="Danish Meteorological Institute",
            model="Weather Station 06180",
            configuration_url="https://www.dmi.dk",
        )

    def test_native_value_temperature(self, temp_sensor: DMISensor) -> None:
        """Test temperature sensor value."""
        assert temp_sensor.native_value == 15.5

    def test_extra_state_attributes_include_source(self, temp_sensor: DMISensor) -> None:
        """Test source attributes are exposed."""
        assert temp_sensor.extra_state_attributes == {
            "observation_time": "2024-01-15T12:00:00Z",
            "source_station_id": "06180",
            "source_station_name": "Kobenhavns Lufthavn",
            "source_type": "primary",
            "last_updated": LAST_UPDATED.isoformat(),
        }

    def test_sensor_without_data_is_empty(self, mock_config_entry: MockConfigEntry) -> None:
        """Test a sensor before the first coordinator update."""
        sensor = DMISensor(
            make_coordinator(mock_config_entry),
            mock_config_entry,
            _description(SENSOR_TYPES, "temp_dry"),
        )

        assert sensor.native_value is None
        assert sensor.extra_state_attributes == {}
        assert sensor.name == "Temperature"

    def test_backup_sourced_attributes(self, advanced_config_entry: MockConfigEntry) -> None:
        """Test backup-sourced sensors expose backup source metadata."""
        sensor = DMISensor(
            make_coordinator(advanced_config_entry, BACKUP_RADIATION_DATA),
            advanced_config_entry,
            _description(SENSOR_TYPES, "radia_glob"),
        )

        assert sensor.native_value == 240.0
        assert sensor.name == "Solar Radiation"
        assert sensor.extra_state_attributes["source_type"] == "backup"
        assert sensor.device_info == DeviceInfo(
            identifiers={(DOMAIN, advanced_config_entry.entry_id)},
            name="Landbohojskolen",
            manufacturer="Danish Meteorological Institute",
            model="Composite Weather Station 06186",
            configuration_url="https://www.dmi.dk",
        )

    def test_backup_sourced_name_suffix(
        self,
        advanced_config_entry_data: dict[str, Any],
    ) -> None:
        """Test backup-sourced sensors can include the backup station name."""
        backup = {**advanced_config_entry_data[CONF_BACKUP_STATIONS][0]}
        backup[CONF_BACKUP_STATION_NAME_SUFFIX] = True
        entry = MockConfigEntry(
            domain=DOMAIN,
            data={**advanced_config_entry_data, CONF_BACKUP_STATIONS: [backup]},
        )
        sensor = DMISensor(
            make_coordinator(entry, BACKUP_RADIATION_DATA),
            entry,
            _description(SENSOR_TYPES, "radia_glob"),
        )

        assert sensor.name == "Solar Radiation - Kobenhavns Toldbod"

    def test_prediction_only_sea_sensor_exposes_observation_source(self) -> None:
        """Test inverse-matched sea readings identify their observation station."""
        entry = MockConfigEntry(
            domain=DOMAIN,
            title="Kyndbyværket Havn",
            data={
                CONF_SETUP_TYPE: SETUP_TYPE_SEA,
                CONF_STATION_ID: "30121",
                CONF_STATION_NAME: "Kyndbyværket Havn",
            },
        )
        data = {
            "observations": {
                "sea_reg": {
                    "value": 18.0,
                    CONF_SOURCE_STATION_ID: "30119",
                    CONF_SOURCE_STATION_NAME: "Jægerspris Kignæs Havn",
                    CONF_SOURCE_TYPE: "backup",
                }
            },
            "last_updated": datetime(2026, 8, 2, 9, 35, tzinfo=UTC),
        }
        sensor = DMISensor(
            make_coordinator(entry, data), entry, _description(SEA_SENSOR_TYPES, "sea_reg")
        )

        attrs = sensor.extra_state_attributes

        assert sensor.native_value == 18.0
        assert attrs[CONF_SOURCE_STATION_ID] == "30119"
        assert attrs[CONF_SOURCE_STATION_NAME] == "Jægerspris Kignæs Havn"
        assert attrs[CONF_SOURCE_TYPE] == "backup"
        assert sensor.device_info == DeviceInfo(
            identifiers={(DOMAIN, entry.entry_id)},
            name="Kyndbyværket Havn",
            manufacturer="Danish Meteorological Institute",
            model="Sea Level Station 30121",
            configuration_url="https://www.dmi.dk",
        )


class TestSensorSetup:
    """Test which observation sensors the platform creates, and in what order."""

    async def test_sensor_creation_order(
        self,
        hass: HomeAssistant,
        mock_config_entry: MockConfigEntry,
    ) -> None:
        """Setup follows the catalog order; later arrivals are added alphabetically."""
        observation = {"value": 1.0, "observed": "2024-01-15T12:00:00Z"}
        coordinator = make_coordinator(
            mock_config_entry,
            {"observations": {"cloud_cover": observation, "temp_dry": observation}},
        )
        hass.data[DOMAIN] = {mock_config_entry.entry_id: coordinator}
        add_entities = MagicMock()

        await sensor_platform.async_setup_entry(hass, mock_config_entry, add_entities)
        initial = [entity.entity_description.key for entity in add_entities.call_args.args[0]]
        update_listener = coordinator.async_add_listener.call_args.args[0]
        coordinator.data = {
            "observations": {
                **coordinator.data["observations"],
                "temp_dry": observation,
                "visibility": observation,
                "radia_glob": observation,
                "unsupported": observation,
            }
        }
        update_listener()
        update_listener()

        assert initial == ["last_fetch", "forecast_status", "temp_dry", "cloud_cover"]
        assert add_entities.call_count == 2
        assert [entity.entity_description.key for entity in add_entities.call_args.args[0]] == [
            "radia_glob",
            "visibility",
        ]

    async def test_later_sensor_discovery_ignores_non_string_keys(
        self,
        hass: HomeAssistant,
        mock_config_entry: MockConfigEntry,
    ) -> None:
        """An unsupported numeric parameter id does not block adding new sensors."""
        observation = {"value": 1.0, "observed": "2024-01-15T12:00:00Z"}
        coordinator = make_coordinator(
            mock_config_entry,
            {"observations": {101: observation, "temp_dry": observation}},
        )
        hass.data[DOMAIN] = {mock_config_entry.entry_id: coordinator}
        add_entities = MagicMock()

        await sensor_platform.async_setup_entry(hass, mock_config_entry, add_entities)
        update_listener = coordinator.async_add_listener.call_args.args[0]
        coordinator.data = {
            "observations": {**coordinator.data["observations"], "humidity": observation}
        }
        update_listener()

        assert [entity.entity_description.key for entity in add_entities.call_args.args[0]] == [
            "humidity"
        ]

    async def test_later_sensor_discovery_with_new_non_string_key(
        self,
        hass: HomeAssistant,
        mock_config_entry: MockConfigEntry,
    ) -> None:
        """A numeric parameter id arriving with a new reading does not block it."""
        observation = {"value": 1.0, "observed": "2024-01-15T12:00:00Z"}
        coordinator = make_coordinator(
            mock_config_entry, {"observations": {"temp_dry": observation}}
        )
        hass.data[DOMAIN] = {mock_config_entry.entry_id: coordinator}
        add_entities = MagicMock()

        await sensor_platform.async_setup_entry(hass, mock_config_entry, add_entities)
        update_listener = coordinator.async_add_listener.call_args.args[0]
        coordinator.data = {
            "observations": {
                **coordinator.data["observations"],
                101: observation,
                "humidity": observation,
            }
        }
        update_listener()

        assert [entity.entity_description.key for entity in add_entities.call_args.args[0]] == [
            "humidity"
        ]


class TestDMILastFetchSensor:
    """Test cases for the last-fetch diagnostic sensor."""

    def test_last_fetch_sensor_native_value(
        self,
        mock_config_entry: MockConfigEntry,
        mock_coordinator_data: dict[str, Any],
    ) -> None:
        """Test last fetch sensor uses coordinator last_updated."""
        sensor = DMILastFetchSensor(
            make_coordinator(mock_config_entry, mock_coordinator_data), mock_config_entry
        )

        assert sensor.native_value == LAST_UPDATED
        assert sensor.unique_id == f"{mock_config_entry.entry_id}_last_fetch"
        assert sensor.entity_description == LAST_FETCH_SENSOR
        assert sensor.entity_description.device_class == SensorDeviceClass.TIMESTAMP
        assert sensor.entity_description.entity_category == EntityCategory.DIAGNOSTIC


class TestDMITidewaterSensor:
    """Test astronomical tide prediction sensor behavior."""

    def test_predicted_level_exposes_series_and_extremes(self) -> None:
        """Test the main prediction sensor includes the rolling forecast."""
        entry = _sea_entry(**TIDEWATER_ENTRY_DATA)
        data = {"tidewater_forecast": TIDE_PREDICTIONS, "last_updated": SEA_LAST_UPDATED}
        sensor = DMITidewaterSensor(
            make_coordinator(entry, data),
            entry,
            _description(TIDEWATER_SENSOR_TYPES, "predicted_sea_level"),
        )

        assert sensor.native_value == 12.1
        assert sensor.extra_state_attributes == {
            CONF_TIDEWATER_STATION_ID: "29393",
            CONF_TIDEWATER_STATION_NAME: "Korsør",
            "prediction_time": "2026-07-25T09:40:00Z",
            "prediction_created_time": "2026-03-23T10:18:26Z",
            CONF_LOW_ASTRONOMICAL_TIDE: -23.8,
            CONF_MEAN_LOW_WATER_SPRING: -15.0,
            "forecast": [{"datetime": "2026-07-25T09:40:00Z", "value": 12.1}],
            "next_high_tide": {"datetime": "2026-07-25T09:47:00Z", "value": 16.2},
            "next_low_tide": {"datetime": "2026-07-25T16:07:00Z", "value": -14.1},
            "last_updated": SEA_LAST_UPDATED.isoformat(),
        }

    def test_high_tide_sensor_shows_first_maximum(self) -> None:
        """Test the extreme-tide sensors expose only their own prediction."""
        entry = _sea_entry(**TIDEWATER_ENTRY_DATA)
        sensor = DMITidewaterSensor(
            make_coordinator(entry, {"tidewater_forecast": TIDE_PREDICTIONS}),
            entry,
            _description(TIDEWATER_SENSOR_TYPES, "next_high_tide"),
        )

        assert sensor.native_value == 16.2
        assert sensor.extra_state_attributes["prediction_time"] == "2026-07-25T09:47:00Z"
        assert "forecast" not in sensor.extra_state_attributes

    def test_tide_sensor_handles_unavailable_coordinator(self) -> None:
        """Test tide prediction sensors are unavailable before coordinator data."""
        entry = _sea_entry()
        sensor = DMITidewaterSensor(
            make_coordinator(entry),
            entry,
            _description(TIDEWATER_SENSOR_TYPES, "predicted_sea_level"),
        )

        assert sensor.native_value is None
        assert sensor.extra_state_attributes == {"forecast": []}


class TestDMIDKSSForecastSensor:
    """Test the weather-driven sea-level forecast sensor."""

    def test_dkss_sensor_exposes_hourly_range_and_extremes(self) -> None:
        """Test DKSS state and forecast metadata."""
        entry = _sea_entry()
        data = {"dkss_forecast": DKSS_FORECAST, "last_updated": SEA_LAST_UPDATED}
        sensor = DMIDKSSForecastSensor(make_coordinator(entry, data), entry)

        assert sensor.entity_description == DKSS_FORECAST_SENSOR
        assert sensor.native_value == 12.3
        assert sensor.extra_state_attributes == {
            "forecast_type": "weather-driven storm-surge model",
            "reference": "deviation from mean sea level",
            "model_collection": "dkss_idw",
            "model_latitude": 55.329,
            "model_longitude": 11.146,
            "forecast": DKSS_FORECAST["forecast"],
            "forecast_high": {"datetime": "2026-07-25T11:00:00Z", "value": 18.4},
            "forecast_low": {"datetime": "2026-07-25T12:00:00Z", "value": 8.2},
            "forecast_time": "2026-07-25T10:00:00Z",
            "last_updated": SEA_LAST_UPDATED.isoformat(),
        }

    def test_dkss_sensor_handles_unavailable_coordinator(self) -> None:
        """Test DKSS sensor gracefully handles unavailable forecast data."""
        entry = _sea_entry()
        sensor = DMIDKSSForecastSensor(make_coordinator(entry), entry)

        assert sensor.native_value is None
        assert sensor.extra_state_attributes == {
            "forecast_type": "weather-driven storm-surge model",
            "reference": "deviation from mean sea level",
            "forecast": [],
        }


class TestSensorTypes:
    """Test cases for SENSOR_TYPES definitions."""

    def test_sensor_catalog_contains_expanded_parameters(self) -> None:
        """Test the expanded sensor catalog includes advanced parameters."""
        keys = {sensor.key for sensor in SENSOR_TYPES}

        assert "temp_dry" in keys
        assert "pressure" in keys
        assert "radia_glob_past1h" in keys
        assert "sun_last1h_glob" in keys
        assert "weather" in keys
        assert len(SENSOR_TYPES) > 20

    def test_temperature_sensor_definition(self) -> None:
        """Test temperature sensor definition."""
        temp = next(s for s in SENSOR_TYPES if s.key == "temp_dry")
        assert temp.name == "Temperature"
        assert temp.native_unit_of_measurement == "°C"
        assert temp.device_class == SensorDeviceClass.TEMPERATURE
        assert temp.state_class == SensorStateClass.MEASUREMENT

    def test_weather_sensor_definition(self) -> None:
        """Test weather sensor definition."""
        weather = next(s for s in SENSOR_TYPES if s.key == "weather")
        assert weather.name == "Weather"
        assert weather.state_class is None

    def test_sea_sensor_catalog_contains_all_ocean_parameters(self) -> None:
        """Test every documented ocean observation has a sensor definition."""
        assert {sensor.key for sensor in SEA_SENSOR_TYPES} == {
            "sealev_dvr",
            "sealev_ln",
            "sea_reg",
            "tw",
        }
        sea_level = next(s for s in SEA_SENSOR_TYPES if s.key == "sealev_dvr")
        water_temperature = next(s for s in SEA_SENSOR_TYPES if s.key == "tw")
        assert sea_level.native_unit_of_measurement == "cm"
        assert sea_level.device_class == SensorDeviceClass.DISTANCE
        assert water_temperature.native_unit_of_measurement == "°C"
        assert water_temperature.device_class == SensorDeviceClass.TEMPERATURE
        assert {sensor.key for sensor in TIDEWATER_SENSOR_TYPES} == {
            "predicted_sea_level",
            "next_high_tide",
            "next_low_tide",
        }


class TestDMISensorIntegration:
    """Integration tests for DMI sensor entities."""

    async def test_sensor_entities_created(
        self,
        hass: HomeAssistant,
        mock_config_entry: MockConfigEntry,
        mock_dmi_api: MagicMock,
    ) -> None:
        """Test sensor entities are created based on available parameters."""
        mock_config_entry.add_to_hass(hass)

        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

        assert hass.states.get("sensor.kobenhavns_lufthavn_temperature") is not None
        assert hass.states.get("sensor.kobenhavns_lufthavn_humidity") is not None

    async def test_advanced_entry_creates_enriched_sensor(
        self,
        hass: HomeAssistant,
        advanced_config_entry: MockConfigEntry,
        mock_dmi_api: MagicMock,
    ) -> None:
        """Test advanced entry exposes backup-only parameters."""
        advanced_config_entry.add_to_hass(hass)

        await hass.config_entries.async_setup(advanced_config_entry.entry_id)
        await hass.async_block_till_done()

        state = hass.states.get("sensor.landbohojskolen_solar_radiation")
        assert state is not None
        assert state.attributes["source_station_id"] == "06187"

    async def test_dynamic_sensor_registration_on_coordinator_update(
        self,
        hass: HomeAssistant,
        mock_config_entry: MockConfigEntry,
        mock_dmi_api: MagicMock,
    ) -> None:
        """Test new parameters appear as sensors after a later coordinator refresh."""
        observation_payloads: dict[str, dict[str, Any]] = {
            "06180": {
                "temp_dry": {"value": 15.5, "observed": "2024-01-15T12:00:00Z"},
            },
        }

        async def get_observations(station_id: str) -> dict[str, Any]:
            return observation_payloads[station_id]

        mock_dmi_api.get_observations = AsyncMock(side_effect=get_observations)
        mock_config_entry.add_to_hass(hass)

        await hass.config_entries.async_setup(mock_config_entry.entry_id)
        await hass.async_block_till_done()

        coordinator = hass.data[DOMAIN][mock_config_entry.entry_id]
        coordinator.api.get_observations = AsyncMock(side_effect=get_observations)

        assert hass.states.get("sensor.kobenhavns_lufthavn_temperature") is not None
        assert hass.states.get("sensor.kobenhavns_lufthavn_solar_radiation") is None

        observation_payloads["06180"]["radia_glob"] = {
            "value": 240.0,
            "observed": "2024-01-15T12:05:00Z",
        }
        await coordinator.async_refresh()
        await hass.async_block_till_done()

        assert "radia_glob" in coordinator.data["observations"]
        entity_registry = er.async_get(hass)
        entity_id = entity_registry.async_get_entity_id(
            "sensor",
            DOMAIN,
            f"{mock_config_entry.entry_id}_radia_glob",
        )
        assert entity_id is not None
        assert hass.states.get(entity_id) is not None

    async def test_sea_entry_creates_all_available_ocean_sensors(
        self,
        hass: HomeAssistant,
        mock_dmi_api: MagicMock,
    ) -> None:
        """Test sea entries create sensors only for available ocean parameters."""
        entry = MockConfigEntry(
            domain=DOMAIN,
            title="Korsør",
            data={
                **SEA_ENTRY_DATA,
                **TIDEWATER_ENTRY_DATA,
                "latitude": 55.33,
                "longitude": 11.14,
                "use_coordinates": False,
            },
            options={"update_interval": 10, "include_forecast": True},
            unique_id="dmi_sea_30017",
        )
        mock_dmi_api.get_sea_observations = AsyncMock(
            return_value={
                "sealev_dvr": {
                    "value": 26.0,
                    "observed": "2026-07-24T15:40:00Z",
                    "created": "2026-07-24T15:41:44Z",
                    "qc_status": "auto",
                },
                "tw": {
                    "value": 18.2,
                    "observed": "2026-07-24T15:40:00Z",
                    "qc_status": "auto",
                },
            }
        )
        mock_dmi_api.get_tidewater_forecast = AsyncMock(return_value=TIDE_PREDICTIONS)
        mock_dmi_api.get_dkss_forecast = AsyncMock(return_value=DKSS_FORECAST)
        entry.add_to_hass(hass)

        with patch(
            "custom_components.dmi.coordinator.dt_util.utcnow",
            return_value=SEA_LAST_UPDATED,
        ):
            await hass.config_entries.async_setup(entry.entry_id)
            await hass.async_block_till_done()

        sea_level = hass.states.get("sensor.korsor_sea_level_dvr90")
        water_temperature = hass.states.get("sensor.korsor_water_temperature")
        predicted_level = hass.states.get("sensor.korsor_predicted_sea_level")
        next_high = hass.states.get("sensor.korsor_next_high_tide")
        next_low = hass.states.get("sensor.korsor_next_low_tide")
        dkss = hass.states.get("sensor.korsor_dkss_forecast_sea_level")
        assert sea_level is not None
        assert sea_level.state == "26.0"
        assert sea_level.attributes["quality_control_status"] == "auto"
        assert sea_level.attributes["created_time"] == "2026-07-24T15:41:44Z"
        assert water_temperature is not None
        assert predicted_level is not None
        assert predicted_level.state == "12.1"
        assert predicted_level.attributes["next_high_tide"]["value"] == 16.2
        assert next_high is not None
        assert next_high.state == "16.2"
        assert next_high.attributes["prediction_time"] == "2026-07-25T09:47:00Z"
        assert next_low is not None
        assert next_low.state == "-14.1"
        assert dkss is not None
        assert dkss.state == "12.3"
        assert dkss.attributes["model_collection"] == "dkss_idw"
        assert dkss.attributes["forecast_high"]["value"] == 18.4
        assert hass.states.get("weather.korsor") is None
        mock_dmi_api.get_observations.assert_not_called()
        mock_dmi_api.get_forecast.assert_not_called()

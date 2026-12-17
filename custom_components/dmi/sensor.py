"""Sensor platform for DMI Weather integration."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity import EntityCategory
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import (
    CONF_BACKUP_STATION_NAME_SUFFIX,
    CONF_BACKUP_STATIONS,
    CONF_LOW_ASTRONOMICAL_TIDE,
    CONF_MEAN_LOW_WATER_SPRING,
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
    SEA_SENSOR_TYPES_BY_KEY,
    SENSOR_TYPES_BY_KEY,
    SETUP_TYPE_ADVANCED,
    SETUP_TYPE_SEA,
    SOURCE_TYPE_BACKUP,
    TIDEWATER_PREDICTION_TYPES,
    TIDEWATER_SENSOR_TYPES,
)
from .coordinator import DMIDataUpdateCoordinator
from .entity import DMIEntity

FORECAST_STATUS_SENSOR = SensorEntityDescription(
    key="forecast_status",
    translation_key="forecast_status",
    device_class=SensorDeviceClass.ENUM,
    options=["fetching", "retry_scheduled", "available", "no_data"],
    entity_category=EntityCategory.DIAGNOSTIC,
    icon="mdi:weather-clock",
)

# Observation metadata exposed as state attributes: (observation key, attribute).
OBSERVATION_ATTRIBUTES = (
    ("observed", "observation_time"),
    ("created", "created_time"),
    ("qc_status", "quality_control_status"),
)
SOURCE_ATTRIBUTES = (CONF_SOURCE_STATION_ID, CONF_SOURCE_STATION_NAME, CONF_SOURCE_TYPE)


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up DMI Weather sensor entities from config entry."""
    coordinator: DMIDataUpdateCoordinator = hass.data[DOMAIN][config_entry.entry_id]
    is_sea = coordinator.setup_type == SETUP_TYPE_SEA
    descriptions = SEA_SENSOR_TYPES_BY_KEY if is_sea else SENSOR_TYPES_BY_KEY
    coordinator.known_sensor_keys = set()

    def new_observation_sensors() -> list[DMISensor]:
        """Create sensors for supported observations that have no entity yet."""
        observations = (coordinator.data or {}).get("observations", {})
        new_keys = [
            key
            for key in descriptions
            if key in observations and key not in coordinator.known_sensor_keys
        ]
        coordinator.known_sensor_keys.update(new_keys)
        return [DMISensor(coordinator, config_entry, descriptions[key]) for key in new_keys]

    entities: list[DMIBaseSensor] = [DMILastFetchSensor(coordinator, config_entry)]
    if coordinator.weather_forecast_enabled:
        entities.append(DMIForecastStatusSensor(coordinator, config_entry))
    entities.extend(new_observation_sensors())
    if is_sea and coordinator.tidewater_station_id:
        entities.extend(
            DMITidewaterSensor(coordinator, config_entry, description)
            for description in TIDEWATER_SENSOR_TYPES
        )
    if is_sea and coordinator.latitude is not None and coordinator.longitude is not None:
        entities.append(DMIDKSSForecastSensor(coordinator, config_entry))
    async_add_entities(entities, True)

    @callback
    def _async_add_new_observation_sensors() -> None:
        """Add sensors for parameters a station starts reporting after setup."""
        if new_entities := new_observation_sensors():
            async_add_entities(new_entities, True)

    config_entry.async_on_unload(coordinator.async_add_listener(_async_add_new_observation_sensors))


def _without_none(attributes: dict[str, Any]) -> dict[str, Any]:
    """Drop attributes that have no value."""
    return {key: value for key, value in attributes.items() if value is not None}


def _timed_value(item: dict[str, Any] | None, time_key: str = "datetime") -> dict[str, Any] | None:
    """Return a compact {datetime, value} summary of a forecast item."""
    if item is None:
        return None
    return {"datetime": item.get(time_key), "value": item.get("value")}


class DMIBaseSensor(DMIEntity, SensorEntity):
    """A DMI sensor whose unique id comes from its entity description key."""

    def __init__(
        self,
        coordinator: DMIDataUpdateCoordinator,
        config_entry: ConfigEntry,
        entity_description: SensorEntityDescription | None = None,
    ) -> None:
        """Initialize the sensor, optionally overriding the class description."""
        if entity_description is not None:
            self.entity_description = entity_description
        super().__init__(coordinator, config_entry, self.entity_description.key)


class DMISensor(DMIBaseSensor):
    """A sensor for one observed DMI parameter."""

    @property
    def _param_data(self) -> dict[str, Any]:
        """Return this sensor's observation."""
        return self._observation(self.entity_description.key)

    @property
    def name(self) -> str | None:
        """Return the sensor name, including backup station suffix when configured."""
        base_name = self.entity_description.name
        if not isinstance(base_name, str):
            return None

        param_data = self._param_data
        if (
            self.coordinator.setup_type != SETUP_TYPE_ADVANCED
            or param_data.get(CONF_SOURCE_TYPE) != SOURCE_TYPE_BACKUP
        ):
            return base_name

        source_station_id = str(param_data.get(CONF_SOURCE_STATION_ID) or "")
        backup = next(
            (
                backup_station
                for backup_station in self._config_entry.data.get(CONF_BACKUP_STATIONS, [])
                if str(backup_station.get(CONF_STATION_ID) or "") == source_station_id
            ),
            None,
        )
        if not backup or not backup.get(CONF_BACKUP_STATION_NAME_SUFFIX, False):
            return base_name

        source_station_name = str(
            backup.get(CONF_STATION_NAME)
            or param_data.get(CONF_SOURCE_STATION_NAME)
            or source_station_id
        )
        return f"{base_name} - {source_station_name}"

    @property
    def native_value(self) -> Any:
        """Return the observed value."""
        return self._param_data.get("value")

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return observation timing, quality and source station attributes."""
        param_data = self._param_data
        attributes = {
            attribute: param_data[key]
            for key, attribute in OBSERVATION_ATTRIBUTES
            if param_data.get(key)
        }
        attributes.update(
            (key, param_data[key]) for key in SOURCE_ATTRIBUTES if param_data.get(key) is not None
        )
        return {**attributes, **self._last_updated_attribute()}


class DMITidewaterSensor(DMIBaseSensor):
    """An astronomical tide prediction sensor."""

    @property
    def _predictions(self) -> list[dict[str, Any]]:
        """Return the current prediction series."""
        return self._data("tidewater_forecast") or []

    def _first_prediction(self, prediction_type: str) -> dict[str, Any] | None:
        """Return the first prediction of a given DMI type."""
        return next(
            (
                prediction
                for prediction in self._predictions
                if prediction.get("prediction_type") == prediction_type
            ),
            None,
        )

    @property
    def _current_prediction(self) -> dict[str, Any] | None:
        """Return the prediction represented by this entity."""
        return self._first_prediction(TIDEWATER_PREDICTION_TYPES[self.entity_description.key])

    @property
    def native_value(self) -> Any:
        """Return the predicted sea level."""
        prediction = self._current_prediction
        return prediction.get("value") if prediction else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return forecast series, timing, and prediction-station metadata."""
        entry_data = self._config_entry.data
        attributes: dict[str, Any] = {
            CONF_TIDEWATER_STATION_ID: entry_data.get(CONF_TIDEWATER_STATION_ID),
            CONF_TIDEWATER_STATION_NAME: entry_data.get(CONF_TIDEWATER_STATION_NAME),
        }
        if prediction := self._current_prediction:
            attributes["prediction_time"] = prediction.get("prediction_time")
            attributes["prediction_created_time"] = prediction.get("created")
        attributes[CONF_LOW_ASTRONOMICAL_TIDE] = entry_data.get(CONF_LOW_ASTRONOMICAL_TIDE)
        attributes[CONF_MEAN_LOW_WATER_SPRING] = entry_data.get(CONF_MEAN_LOW_WATER_SPRING)

        if self.entity_description.key == "predicted_sea_level":
            attributes["forecast"] = [
                _timed_value(item, "prediction_time")
                for item in self._predictions
                if item.get("prediction_type") == TIDEWATER_PREDICTION_TYPES["predicted_sea_level"]
            ]
            for key in ("next_high_tide", "next_low_tide"):
                attributes[key] = _timed_value(
                    self._first_prediction(TIDEWATER_PREDICTION_TYPES[key]), "prediction_time"
                )

        return _without_none({**attributes, **self._last_updated_attribute()})


class DMIDKSSForecastSensor(DMIBaseSensor):
    """A weather-driven DKSS sea-level forecast."""

    entity_description = DKSS_FORECAST_SENSOR

    @property
    def _forecast_data(self) -> dict[str, Any]:
        """Return normalized DKSS forecast data."""
        return self._data("dkss_forecast") or {}

    @property
    def _forecast(self) -> list[dict[str, Any]]:
        """Return the hourly DKSS series."""
        return self._forecast_data.get("forecast") or []

    @property
    def native_value(self) -> Any:
        """Return the next available DKSS sea-level forecast."""
        return self._forecast[0].get("value") if self._forecast else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the model location, range, and full hourly forecast."""
        forecast = self._forecast
        valued = [item for item in forecast if item.get("value") is not None]
        attributes: dict[str, Any] = {
            "forecast_type": "weather-driven storm-surge model",
            "reference": "deviation from mean sea level",
            "model_collection": self._forecast_data.get("collection_id"),
            "model_latitude": self._forecast_data.get("model_latitude"),
            "model_longitude": self._forecast_data.get("model_longitude"),
            "forecast": forecast,
            "forecast_high": _timed_value(
                max(valued, key=lambda item: item["value"], default=None)
            ),
            "forecast_low": _timed_value(min(valued, key=lambda item: item["value"], default=None)),
            "forecast_time": forecast[0].get("datetime") if forecast else None,
        }
        return _without_none({**attributes, **self._last_updated_attribute()})


class DMIForecastStatusSensor(DMIBaseSensor):
    """Show forecast progress and the scheduled retry independently of observations."""

    entity_description = FORECAST_STATUS_SENSOR

    @property
    def native_value(self) -> str:
        """Return the forecast fetch state."""
        return self.coordinator.weather_forecast_status

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Return the next retry time for display in dashboards and entity details."""
        retry_at = self.coordinator.weather_forecast_retry_at
        return {"retry_at": retry_at.isoformat() if retry_at else None}


class DMILastFetchSensor(DMIBaseSensor):
    """Diagnostic sensor for the last successful fetch timestamp."""

    entity_description = LAST_FETCH_SENSOR

    @property
    def native_value(self) -> datetime | None:
        """Return the timestamp of the last successful fetch."""
        return self._last_updated

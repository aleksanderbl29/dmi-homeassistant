"""Weather platform for DMI Weather integration."""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Any

from astral import Observer
from astral.sun import elevation
from homeassistant.components.weather import (
    ATTR_CONDITION_CLOUDY,
    Forecast,
    WeatherEntity,
    WeatherEntityFeature,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    UnitOfLength,
    UnitOfPrecipitationDepth,
    UnitOfPressure,
    UnitOfSpeed,
    UnitOfTemperature,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import sun
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.util import dt as dt_util

from .conditions import (
    condition_from_cloud_cover,
    condition_from_weather_code,
    forecast_condition,
)
from .const import (
    ATTRIBUTION,
    CONF_LATITUDE,
    CONF_LONGITUDE,
    CONF_USE_COORDINATES,
    DOMAIN,
)
from .coordinator import DMIDataUpdateCoordinator
from .entity import DMIEntity

_LOGGER = logging.getLogger(__name__)

# Hourly forecast entry keys mapped to Home Assistant forecast keys.
FORECAST_FIELDS = {
    "temperature": "native_temperature",
    "wind_speed": "native_wind_speed",
    "wind_dir": "wind_bearing",
    "humidity": "humidity",
    "precipitation": "native_precipitation",
}


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up DMI Weather weather entity from config entry."""
    coordinator: DMIDataUpdateCoordinator = hass.data[DOMAIN][config_entry.entry_id]

    async_add_entities([DMIWeather(coordinator, config_entry)], True)


class DMIWeather(DMIEntity, WeatherEntity):
    """Representation of DMI Weather."""

    _attr_name = None
    _attr_native_temperature_unit = UnitOfTemperature.CELSIUS
    _attr_native_pressure_unit = UnitOfPressure.HPA
    _attr_native_wind_speed_unit = UnitOfSpeed.METERS_PER_SECOND
    _attr_native_visibility_unit = UnitOfLength.KILOMETERS
    _attr_native_precipitation_unit = UnitOfPrecipitationDepth.MILLIMETERS
    _attr_attribution = ATTRIBUTION

    def __init__(
        self,
        coordinator: DMIDataUpdateCoordinator,
        config_entry: ConfigEntry,
    ) -> None:
        """Initialize the weather entity."""
        super().__init__(coordinator, config_entry, "weather")
        self._supports_forecast = coordinator.weather_forecast_enabled
        self._attr_supported_features = (
            WeatherEntityFeature.FORECAST_HOURLY if self._supports_forecast else 0
        )
        if not self._supports_forecast:
            _LOGGER.debug(
                "Disabling hourly forecast support for station %s (include_forecast=%s, coords=%s,%s)",
                coordinator.station_id,
                coordinator.include_forecast,
                coordinator.latitude,
                coordinator.longitude,
            )

    @callback
    def _handle_coordinator_update(self) -> None:
        """Publish refreshed forecasts to Home Assistant's weather subscribers."""
        super()._handle_coordinator_update()
        if self._supports_forecast:
            self._config_entry.async_create_task(
                self.hass, self.async_update_listeners(("hourly",))
            )

    def _get_observation_value(self, key: str) -> Any:
        """Get a specific observation value."""
        return self._observation(key).get("value")

    def _is_daytime(
        self,
        latitude: float | None,
        longitude: float | None,
        when: str | datetime | None = None,
    ) -> bool:
        """Calculate daylight at the data location, falling back to HA coordinates."""
        point = dt_util.parse_datetime(when) if isinstance(when, str) else when
        if latitude is not None and longitude is not None:
            return elevation(Observer(latitude, longitude), point or dt_util.utcnow()) > 0
        if self.hass is None:
            return True
        return sun.is_up(self.hass, point)

    def _forecast_condition(self, entry: dict[str, Any]) -> str | None:
        """Return a Home Assistant condition for a forecast entry."""
        return forecast_condition(
            entry,
            is_daytime=self._is_daytime(
                self.coordinator.latitude, self.coordinator.longitude, entry.get("datetime")
            ),
        )

    @property
    def condition(self) -> str | None:
        """Return the current condition."""
        code_condition = condition_from_weather_code(self._get_observation_value("weather"))
        if code_condition is not None:
            return code_condition

        # The weather code is missing or only says "no significant weather":
        # describe the sky from the observed cloud cover.
        cloud_observation = self._observation("cloud_cover")
        latitude = cloud_observation.get(CONF_LATITUDE)
        longitude = cloud_observation.get(CONF_LONGITUDE)
        entry_data = self._config_entry.data
        if (latitude is None or longitude is None) and not entry_data.get(
            CONF_USE_COORDINATES, False
        ):
            latitude = entry_data.get(CONF_LATITUDE)
            longitude = entry_data.get(CONF_LONGITUDE)
        cloud_condition = condition_from_cloud_cover(
            self._get_observation_value("cloud_cover"),
            is_daytime=self._is_daytime(latitude, longitude),
        )
        if cloud_condition is not None:
            return cloud_condition

        return ATTR_CONDITION_CLOUDY

    @property
    def native_temperature(self) -> float | None:
        """Return the temperature."""
        return self._get_observation_value("temp_dry")

    @property
    def humidity(self) -> float | None:
        """Return the humidity."""
        return self._get_observation_value("humidity")

    @property
    def native_pressure(self) -> float | None:
        """Return the pressure."""
        return self._get_observation_value("pressure_at_sea")

    @property
    def native_wind_speed(self) -> float | None:
        """Return the wind speed."""
        return self._get_observation_value("wind_speed")

    @property
    def wind_bearing(self) -> float | None:
        """Return the wind bearing."""
        return self._get_observation_value("wind_dir")

    @property
    def native_visibility(self) -> float | None:
        """Return the visibility in kilometers."""
        visibility_m = self._get_observation_value("visibility")
        if visibility_m is not None:
            try:
                # Convert from meters to kilometers
                return float(visibility_m) / 1000
            except (ValueError, TypeError):
                pass
        return None

    async def async_forecast_hourly(self) -> list[Forecast] | None:
        """Return the hourly forecast."""
        if not self._supports_forecast:
            _LOGGER.debug(
                "Hourly forecast requested but not supported for station %s",
                self.coordinator.station_id,
            )
            return None

        hourly = (self._data("forecast") or {}).get("hourly")
        if not hourly:
            return None

        forecasts: list[Forecast] = []
        for entry in hourly:
            forecast = Forecast(datetime=entry.get("datetime"))
            for source, target in FORECAST_FIELDS.items():
                if source in entry:
                    forecast[target] = entry[source]
            if (condition := self._forecast_condition(entry)) is not None:
                forecast["condition"] = condition
            forecasts.append(forecast)

        return forecasts

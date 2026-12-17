"""Constants for the DMI Weather integration."""

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.helpers.entity import EntityCategory

DOMAIN = "dmi"
ATTRIBUTION = "Data provided by DMI Open Data"

# API URLs
BASE_URL = "https://opendataapi.dmi.dk"
METOBS_URL = f"{BASE_URL}/v2/metObs"
OCEANOBS_URL = f"{BASE_URL}/v2/oceanObs"
FORECAST_URL = f"{BASE_URL}/v1/forecastedr"

# Update interval in seconds (10 minutes)
DEFAULT_UPDATE_INTERVAL = 600
DEFAULT_STATION_NAME = "DMI Weather"
MANUFACTURER = "Danish Meteorological Institute"

# Config keys
CONF_STATION_ID = "station_id"
CONF_STATION_NAME = "station_name"
CONF_USE_COORDINATES = "use_coordinates"
CONF_LATITUDE = "latitude"
CONF_LONGITUDE = "longitude"
CONF_UPDATE_INTERVAL = "update_interval"
CONF_INCLUDE_FORECAST = "include_forecast"
CONF_SETUP_TYPE = "setup_type"
CONF_BACKUP_STATIONS = "backup_stations"
CONF_BACKUP_PARAMETERS = "parameters"
CONF_BACKUP_ALLOW_OVERRIDE = "allow_override"  # legacy, ignored since v1.2
CONF_BACKUP_STATION_NAME_SUFFIX = "backup_station_name_suffix"
CONF_SOURCE_STATION_ID = "source_station_id"
CONF_SOURCE_STATION_NAME = "source_station_name"
CONF_SOURCE_TYPE = "source_type"
CONF_TIDEWATER_STATION_ID = "tidewater_station_id"
CONF_TIDEWATER_STATION_NAME = "tidewater_station_name"
CONF_TIDEWATER_LATITUDE = "tidewater_latitude"
CONF_TIDEWATER_LONGITUDE = "tidewater_longitude"
CONF_LOW_ASTRONOMICAL_TIDE = "low_astronomical_tide"
CONF_MEAN_LOW_WATER_SPRING = "mean_low_water_spring"
CONF_HAS_SEA_OBSERVATIONS = "has_sea_observations"
CONF_SEA_OBSERVATION_STATION_ID = "sea_observation_station_id"
CONF_SEA_OBSERVATION_STATION_NAME = "sea_observation_station_name"
CONF_SEA_OBSERVATION_LATITUDE = "sea_observation_latitude"
CONF_SEA_OBSERVATION_LONGITUDE = "sea_observation_longitude"

SETUP_TYPE_NORMAL = "normal"
SETUP_TYPE_ADVANCED = "advanced"
SETUP_TYPE_SEA = "sea"
SOURCE_TYPE_PRIMARY = "primary"
SOURCE_TYPE_BACKUP = "backup"


def _sensor(
    key: str,
    name: str,
    *,
    native_unit_of_measurement: str | None = None,
    device_class: SensorDeviceClass | None = None,
    state_class: SensorStateClass | None = SensorStateClass.MEASUREMENT,
    icon: str | None = None,
) -> SensorEntityDescription:
    """Build a sensor entity description."""
    return SensorEntityDescription(
        key=key,
        name=name,
        native_unit_of_measurement=native_unit_of_measurement,
        device_class=device_class,
        state_class=state_class,
        icon=icon,
    )


def _sensors(
    names: dict[str, str],
    unit: str,
    device_class: SensorDeviceClass | None = None,
    icon: str | None = None,
) -> tuple[SensorEntityDescription, ...]:
    """Build measurement descriptions that share a unit, device class and icon."""
    return tuple(
        _sensor(
            key,
            name,
            native_unit_of_measurement=unit,
            device_class=device_class,
            icon=icon,
        )
        for key, name in names.items()
    )


def _by_key(
    descriptions: tuple[SensorEntityDescription, ...],
) -> dict[str, SensorEntityDescription]:
    """Index descriptions by their key."""
    return {description.key: description for description in descriptions}


SENSOR_TYPES: tuple[SensorEntityDescription, ...] = (
    *_sensors(
        {
            "temp_dry": "Temperature",
            "temp_dew": "Dew Point",
            "temp_mean_past1h": "Mean Temperature Last Hour",
            "temp_max_past1h": "Maximum Temperature Last Hour",
            "temp_min_past1h": "Minimum Temperature Last Hour",
            "temp_max_past12h": "Temperature Max Last 12 Hours",
            "temp_min_past12h": "Temperature Min Last 12 Hours",
            "temp_grass": "Grass Temperature",
            "temp_grass_mean_past1h": "Mean Grass Temperature Last Hour",
            "temp_grass_max_past1h": "Maximum Grass Temperature Last Hour",
            "temp_grass_min_past1h": "Minimum Grass Temperature Last Hour",
        },
        "°C",
        SensorDeviceClass.TEMPERATURE,
    ),
    *_sensors(
        {"humidity": "Humidity", "humidity_past1h": "Humidity Last Hour"},
        "%",
        SensorDeviceClass.HUMIDITY,
    ),
    *_sensors(
        {"pressure": "Pressure", "pressure_at_sea": "Sea Level Pressure"},
        "hPa",
        SensorDeviceClass.ATMOSPHERIC_PRESSURE,
    ),
    *_sensors(
        {
            "wind_speed": "Wind Speed",
            "wind_speed_past1h": "Wind Speed Last Hour",
            "wind_max": "Wind Gust",
            "wind_min": "Minimum Wind Speed",
            "wind_min_past1h": "Minimum Wind Speed Last Hour",
            "wind_max_per10min_past1h": "Maximum 10-Minute Wind Speed Last Hour",
            "wind_gust_always_past1h": "Wind Gust Last Hour",
        },
        "m/s",
        SensorDeviceClass.WIND_SPEED,
    ),
    *_sensors(
        {"wind_dir": "Wind Direction", "wind_dir_past1h": "Wind Direction Last Hour"},
        "°",
        icon="mdi:compass-outline",
    ),
    *_sensors(
        {
            "precip_past1min": "Precipitation Last Minute",
            "precip_past10min": "Precipitation Last 10 Minutes",
            "precip_past1h": "Precipitation Last Hour",
        },
        "mm",
        SensorDeviceClass.PRECIPITATION,
    ),
    *_sensors(
        {
            "precip_dur_past10min": "Precipitation Duration Last 10 Minutes",
            "precip_dur_past1h": "Precipitation Duration Last Hour",
        },
        "min",
    ),
    *_sensors(
        {"visibility": "Visibility", "visib_mean_last10min": "Mean Visibility Last 10 Minutes"},
        "m",
        SensorDeviceClass.DISTANCE,
    ),
    *_sensors({"cloud_cover": "Cloud Cover"}, "%", icon="mdi:cloud"),
    *_sensors(
        {"cloud_height": "Cloud Height"},
        "m",
        SensorDeviceClass.DISTANCE,
        icon="mdi:cloud-outline",
    ),
    _sensor("weather", "Weather", icon="mdi:weather-partly-cloudy", state_class=None),
    *_sensors({"radia_glob": "Solar Radiation"}, "W/m²", SensorDeviceClass.IRRADIANCE),
    *_sensors(
        {"radia_glob_past1h": "Solar Radiation Last Hour"},
        "Wh/m²",
        icon="mdi:weather-sunny",
    ),
    *_sensors(
        {
            "sun_last10min_glob": "Sunshine Last 10 Minutes",
            "sun_last1h_glob": "Sunshine Last Hour",
        },
        "min",
        icon="mdi:white-balance-sunny",
    ),
)
SENSOR_TYPES_BY_KEY = _by_key(SENSOR_TYPES)

SEA_SENSOR_TYPES: tuple[SensorEntityDescription, ...] = (
    *_sensors(
        {
            "sealev_dvr": "Sea Level DVR90",
            "sealev_ln": "Sea Level Local Reference",
            "sea_reg": "Sea Level Registration",
        },
        "cm",
        SensorDeviceClass.DISTANCE,
        icon="mdi:waves-arrow-up",
    ),
    *_sensors(
        {"tw": "Water Temperature"},
        "°C",
        SensorDeviceClass.TEMPERATURE,
        icon="mdi:thermometer-water",
    ),
)
SEA_SENSOR_TYPES_BY_KEY = _by_key(SEA_SENSOR_TYPES)

# Each tide sensor shows the first prediction of one DMI prediction type.
TIDEWATER_PREDICTION_TYPES = {
    "predicted_sea_level": "10minutes",
    "next_high_tide": "maximum",
    "next_low_tide": "minimum",
}
TIDEWATER_SENSOR_TYPES: tuple[SensorEntityDescription, ...] = tuple(
    _sensor(
        key,
        name,
        native_unit_of_measurement="cm",
        device_class=SensorDeviceClass.DISTANCE,
        icon=icon,
    )
    for key, name, icon in (
        ("predicted_sea_level", "Predicted Sea Level", "mdi:waves-arrow-right"),
        ("next_high_tide", "Next High Tide", "mdi:waves-arrow-up"),
        ("next_low_tide", "Next Low Tide", "mdi:waves-arrow-down"),
    )
)

DKSS_FORECAST_SENSOR = _sensor(
    "dkss_forecast_sea_level",
    "DKSS Forecast Sea Level",
    native_unit_of_measurement="cm",
    device_class=SensorDeviceClass.DISTANCE,
    icon="mdi:waves-arrow-right",
)

LAST_FETCH_SENSOR = SensorEntityDescription(
    key="last_fetch",
    name="Last Successful Update",
    device_class=SensorDeviceClass.TIMESTAMP,
    entity_category=EntityCategory.DIAGNOSTIC,
    icon="mdi:clock-check-outline",
)

FORECAST_STATUS_SENSOR = SensorEntityDescription(
    key="forecast_status",
    translation_key="forecast_status",
    device_class=SensorDeviceClass.ENUM,
    options=["fetching", "retry_scheduled", "available", "no_data"],
    entity_category=EntityCategory.DIAGNOSTIC,
    icon="mdi:weather-clock",
)

"""Shared helpers for DMI Weather tests."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any
from unittest.mock import AsyncMock, MagicMock

from homeassistant.config_entries import ConfigEntry

from custom_components.dmi.api import DMIApiClient
from custom_components.dmi.const import (
    CONF_INCLUDE_FORECAST,
    CONF_LATITUDE,
    CONF_LONGITUDE,
    CONF_SETUP_TYPE,
    CONF_STATION_ID,
    CONF_STATION_NAME,
    CONF_TIDEWATER_STATION_ID,
    DEFAULT_STATION_NAME,
    SETUP_TYPE_NORMAL,
    SETUP_TYPE_SEA,
)
from custom_components.dmi.coordinator import DMIDataUpdateCoordinator


def make_coordinator(
    entry: ConfigEntry,
    data: dict[str, Any] | None = None,
    **attributes: Any,
) -> MagicMock:
    """Return a coordinator mock whose configuration matches the config entry.

    Keyword arguments override individual coordinator attributes.
    """
    coordinator = MagicMock(spec=DMIDataUpdateCoordinator)
    coordinator.data = data
    coordinator.station_id = str(entry.data.get(CONF_STATION_ID) or "")
    coordinator.station_name = str(entry.data.get(CONF_STATION_NAME) or DEFAULT_STATION_NAME)
    coordinator.setup_type = str(entry.data.get(CONF_SETUP_TYPE) or SETUP_TYPE_NORMAL)
    coordinator.tidewater_station_id = str(entry.data.get(CONF_TIDEWATER_STATION_ID) or "")
    coordinator.latitude = entry.data.get(CONF_LATITUDE)
    coordinator.longitude = entry.data.get(CONF_LONGITUDE)
    coordinator.include_forecast = coordinator.setup_type != SETUP_TYPE_SEA and entry.options.get(
        CONF_INCLUDE_FORECAST, True
    )
    for name, value in attributes.items():
        setattr(coordinator, name, value)
    if "weather_forecast_enabled" not in attributes:
        coordinator.weather_forecast_enabled = bool(
            coordinator.include_forecast
            and coordinator.latitude is not None
            and coordinator.longitude is not None
        )
    return coordinator


def mock_response(
    api_client: DMIApiClient,
    json_data: Any = None,
    *,
    status: int = 200,
    text: str = "",
    headers: Mapping[str, str] | None = None,
    raise_for_status: Exception | None = None,
    pages: list[Any] | None = None,
) -> MagicMock:
    """Make the client's session answer every GET with one response.

    With pages, successive GETs return successive JSON bodies instead.
    Returns the mocked session.get so tests can inspect the requests.
    """
    response = AsyncMock()
    response.status = status
    response.json = (
        AsyncMock(side_effect=pages) if pages is not None else AsyncMock(return_value=json_data)
    )
    response.text = AsyncMock(return_value=text)
    response.headers = dict(headers or {})
    response.raise_for_status = MagicMock(side_effect=raise_for_status)

    context = AsyncMock()
    context.__aenter__.return_value = response
    api_client._session.get = MagicMock(return_value=context)
    return api_client._session.get


def mock_request_error(api_client: DMIApiClient, error: BaseException) -> MagicMock:
    """Make the client's session fail every GET with an error."""
    context = AsyncMock()
    context.__aenter__.side_effect = error
    api_client._session.get = MagicMock(return_value=context)
    return api_client._session.get

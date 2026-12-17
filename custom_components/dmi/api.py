"""DMI API Client for fetching weather data."""

from __future__ import annotations

import json
import logging
import math
from collections.abc import AsyncIterator, Iterator, Mapping
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from email.utils import parsedate_to_datetime
from typing import Any, NoReturn

import aiohttp

from .const import FORECAST_URL, METOBS_URL, OCEANOBS_URL

_LOGGER = logging.getLogger(__name__)
AUTH_PARAM_NAMES = frozenset({"api-key", "apikey", "token"})
PAGE_SIZE = 1000
OBSERVATION_PAGE_SIZE = 100
REQUEST_TIMEOUT_SECONDS = 30
KELVIN_OFFSET = 273.15

# Hourly HARMONIE forecast fields, keyed by the name used in forecast entries.
FORECAST_PARAMETERS = {
    "temperature": "temperature-2m",
    "wind_speed": "wind-speed-10m",
    "wind_dir": "wind-dir-10m",
    "humidity": "relative-humidity-2m",
    "precipitation": "total-precipitation",
    "cloud_cover": "fraction-of-cloud-cover",
}

# DKSS storm-surge models, most detailed first, as (collection, west, east, south, north).
DKSS_FALLBACK_COLLECTION = "dkss_nsbs"
DKSS_MODEL_AREAS = (
    ("dkss_if", 11.6, 12.1, 55.6, 56.0),
    ("dkss_lb", 9.5, 10.1, 55.2, 55.7),
    ("dkss_lf", 8.2, 10.3, 56.5, 57.1),
    ("dkss_ws", 6.2, 10.5, 53.2, 55.7),
    ("dkss_idw", 9.3, 14.8, 53.6, 57.6),
    (DKSS_FALLBACK_COLLECTION, 4.1, 30.3, 48.0, 65.9),
)


class CannotConnect(Exception):
    """Error to indicate we cannot connect."""


class UpstreamError(CannotConnect):
    """Error to indicate the upstream API returned a non-rate-limit failure."""


class RequestTimeout(CannotConnect):
    """Error to indicate an API request timed out."""


class RateLimitExceeded(Exception):
    """Error to indicate rate limit exceeded."""

    def __init__(self, message: str, *, retry_at: datetime | None = None) -> None:
        """Preserve the server's earliest permitted retry time, when supplied."""
        super().__init__(message)
        self.retry_at = retry_at


def _retry_after_deadline(headers: Mapping[str, str] | None) -> datetime | None:
    """Parse Retry-After seconds or an HTTP date at the response boundary."""
    if not isinstance(headers, Mapping):
        return None
    value = headers.get("Retry-After")
    if not isinstance(value, str):
        return None
    value = value.strip()
    now = datetime.now(UTC)
    try:
        if value.isascii() and value.isdecimal():
            return now + timedelta(seconds=int(value))
        deadline = parsedate_to_datetime(value)
        if deadline.tzinfo is not None and deadline >= now:
            return deadline.astimezone(UTC)
    except (ValueError, TypeError, OverflowError):
        pass
    return None


def _truncate_error_text(text: str, limit: int = 200) -> str:
    """Return a compact error payload snippet for logs and exceptions."""
    compact = " ".join(str(text).split())
    if len(compact) <= limit:
        return compact
    return f"{compact[: limit - 3]}..."


def _ensure_no_auth_params(params: Mapping[str, Any] | None) -> None:
    """Reject authenticated query params on the open-data client."""
    forbidden_params = AUTH_PARAM_NAMES & set(params or ())
    if forbidden_params:
        raise CannotConnect(
            "Authenticated DMI query parameters are not supported on the open-data client: "
            + ", ".join(sorted(forbidden_params))
        )


def _unique_parameter_ids(parameter_ids: Any) -> list[str]:
    """Return parameter ids as strings, deduplicated in their original order."""
    if parameter_ids is None:
        return []
    if not isinstance(parameter_ids, list):
        parameter_ids = [parameter_ids]
    return list(dict.fromkeys(str(value) for value in parameter_ids if value is not None))


def _station_sort_key(props: Mapping[str, Any]) -> tuple[int, str, str]:
    """Build a sort key that prefers the current station record."""
    return (
        1 if props.get("validTo") is None else 0,
        str(props.get("validFrom") or ""),
        str(props.get("updated") or props.get("created") or ""),
    )


def _feature_coordinates(feature: Mapping[str, Any]) -> list[Any]:
    """Return a GeoJSON feature's [longitude, latitude] coordinates."""
    return feature.get("geometry", {}).get("coordinates", [None, None])


def _position(coordinates: list[Any]) -> dict[str, Any]:
    """Return longitude and latitude from GeoJSON coordinates, or None when missing."""
    return {
        "longitude": coordinates[0] if len(coordinates) > 0 else None,
        "latitude": coordinates[1] if len(coordinates) > 1 else None,
    }


def _rfc3339(value: datetime) -> str:
    """Format a datetime for DMI's inclusive datetime-range filter."""
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")


def _datetime_range(start: datetime, end: datetime) -> str:
    """Format an inclusive DMI datetime-range filter."""
    return f"{_rfc3339(start)}/{_rfc3339(end)}"


def _position_params(
    latitude: float,
    longitude: float,
    parameter_names: str,
    **filters: str,
) -> dict[str, str]:
    """Build a Forecast EDR position query for one coordinate.

    https://www.dmi.dk/friedata/dokumentation/forecast-data-edr-api
    """
    return {
        "coords": f"POINT({longitude} {latitude})",
        "crs": "crs84",
        "parameter-name": parameter_names,
        **filters,
        "f": "CoverageJSON",
    }


def _value_at(values: list[Any], index: int) -> Any:
    """Return a series value, or None when the series is too short."""
    return values[index] if index < len(values) else None


def _cloud_cover_percent(value: Any) -> float:
    """Return cloud cover as a percentage, accepting a 0-1 fraction."""
    cover = float(value)
    return cover * 100 if 0 <= cover <= 1 else cover


class DMIApiClient:
    """Client for interacting with DMI Open Data API."""

    def __init__(self, session: aiohttp.ClientSession) -> None:
        """Initialize the API client with an aiohttp session."""
        self._session = session

    async def _request(self, url: str, params: dict[str, Any] | None = None) -> dict:
        """Make an API request and return its JSON body.

        Raises:
            RateLimitExceeded: If DMI returns HTTP 429.
            UpstreamError: If DMI returns another error status or invalid JSON.
            RequestTimeout: If the request exceeds the timeout.
            CannotConnect: If the connection fails.
        """
        _ensure_no_auth_params(params)
        _LOGGER.debug("Making request to %s with params %s", url, params)
        # asyncio.CancelledError is deliberately never caught: cancellation is how
        # Home Assistant stops in-flight work during reload and shutdown.
        try:
            async with self._session.get(
                url,
                params=params,
                timeout=aiohttp.ClientTimeout(total=REQUEST_TIMEOUT_SECONDS),
            ) as response:
                if response.status >= 400:
                    await self._raise_for_error_status(response, url, params)
                response.raise_for_status()
                data = await response.json()
                content_length = (
                    response.headers.get("Content-Length")
                    if isinstance(response.headers, Mapping)
                    else None
                )
                if content_length is not None:
                    _LOGGER.debug("Received response with Content-Length %s", content_length)
                return data
        except (aiohttp.ContentTypeError, json.JSONDecodeError) as err:
            _LOGGER.error("Invalid JSON response from DMI API: %s", err)
            raise UpstreamError(f"Invalid JSON response from DMI API: {err}") from err
        except aiohttp.ClientResponseError as err:
            if err.status == 429:
                raise RateLimitExceeded(
                    "DMI API rate limit exceeded",
                    retry_at=_retry_after_deadline(err.headers),
                ) from err
            _LOGGER.error("DMI API response error (HTTP %s): %s", err.status, err)
            raise UpstreamError(f"HTTP {err.status} error from DMI API: {err}") from err
        except aiohttp.ClientError as err:
            _LOGGER.error("API connection error: %s", err)
            raise CannotConnect(f"Connection error: {err}") from err
        except TimeoutError as err:
            message = f"DMI API request exceeded the {REQUEST_TIMEOUT_SECONDS}-second timeout"
            _LOGGER.error(message)
            raise RequestTimeout(message) from err

    @staticmethod
    async def _raise_for_error_status(
        response: aiohttp.ClientResponse,
        url: str,
        params: dict[str, Any] | None,
    ) -> NoReturn:
        """Raise the integration error matching an HTTP error response."""
        detail = _truncate_error_text(await response.text())
        if response.status == 429:
            raise RateLimitExceeded(
                "DMI API returned HTTP 429"
                + (f": {detail}" if detail else " (too many requests or server busy)"),
                retry_at=_retry_after_deadline(response.headers),
            )
        _LOGGER.error(
            "DMI API returned HTTP %s for %s with params %s: %s",
            response.status,
            url,
            params,
            detail or "<empty body>",
        )
        raise UpstreamError(
            f"HTTP {response.status} error from DMI API" + (f": {detail}" if detail else "")
        )

    async def _paged_features(
        self,
        url: str,
        params: Mapping[str, Any] | None = None,
    ) -> AsyncIterator[dict[str, Any]]:
        """Yield every feature of a limit/offset paginated collection.

        https://www.dmi.dk/friedata/dokumentation/meteorological-observation-api
        """
        offset = 0
        while True:
            data = await self._request(
                url, {"limit": PAGE_SIZE, "offset": offset, **(params or {})}
            )
            features = data.get("features", [])
            for feature in features:
                yield feature
            if len(features) < PAGE_SIZE:
                return
            offset += PAGE_SIZE

    async def _get_stations(self, api_url: str, *, active_only: bool) -> list[dict[str, Any]]:
        """Fetch a station catalog, merging duplicate records per station id.

        The newest record supplies the station details; parameter ids are combined
        from every record of the station.
        """
        stations: dict[str, dict[str, Any]] = {}
        sort_keys: dict[str, tuple[int, str, str]] = {}
        params = {"status": "Active"} if active_only else None

        async for feature in self._paged_features(f"{api_url}/collections/station/items", params):
            props = feature.get("properties", {})
            # Read geometry before skipping id-less features, so malformed ones still fail.
            coordinates = _feature_coordinates(feature)
            station_id = props.get("stationId")
            if not station_id:
                continue

            key = str(station_id)
            sort_key = _station_sort_key(props)
            station = {
                "stationId": station_id,
                "name": props.get("name"),
                **_position(coordinates),
                "type": props.get("type"),
                "parameterId": _unique_parameter_ids(props.get("parameterId")),
                "validTo": props.get("validTo"),
            }

            existing = stations.get(key)
            if existing is not None:
                merged_ids = _unique_parameter_ids(existing["parameterId"] + station["parameterId"])
                if sort_key < sort_keys[key]:
                    existing["parameterId"] = merged_ids
                    continue
                station["parameterId"] = merged_ids

            stations[key] = station
            sort_keys[key] = sort_key

        return list(stations.values())

    async def get_stations(self, active_only: bool = True) -> list[dict[str, Any]]:
        """Fetch the meteorological station catalog."""
        return await self._get_stations(METOBS_URL, active_only=active_only)

    async def get_sea_stations(self, active_only: bool = True) -> list[dict[str, Any]]:
        """Fetch the list of oceanographic tide-gauge stations.

        oceanObs uses the same OGC station schema as metObs:
        https://www.dmi.dk/friedata/dokumentation/apis/oceanographic-observation-and-tidewater-api
        """
        return await self._get_stations(OCEANOBS_URL, active_only=active_only)

    async def get_tidewater_stations(self) -> list[dict[str, Any]]:
        """Fetch DMI's separate catalog of astronomical prediction stations."""
        stations: list[dict[str, Any]] = []
        async for feature in self._paged_features(
            f"{OCEANOBS_URL}/collections/tidewaterstation/items"
        ):
            props = feature.get("properties", {})
            coordinates = _feature_coordinates(feature)
            station_id = props.get("stationId")
            if not station_id:
                continue
            stations.append(
                {
                    "stationId": str(station_id),
                    "name": props.get("name"),
                    "country": props.get("country"),
                    **_position(coordinates),
                    "lowAstronomicalTide": props.get("lowAstronomicalTide"),
                    "meanLowWaterSpring": props.get("meanLowWaterSpring"),
                }
            )
        return stations

    @staticmethod
    def _parse_observations(data: dict[str, Any]) -> dict[str, Any]:
        """Return the newest reading for every parameter in a response."""
        observations: dict[str, Any] = {}
        for feature in data.get("features", []):
            props = feature.get("properties", {})
            param_id = props.get("parameterId")
            observed = props.get("observed")
            if not param_id or (
                param_id in observations
                and str(observed or "") <= str(observations[param_id].get("observed") or "")
            ):
                continue

            observation = {"value": props.get("value"), "observed": observed}
            geometry = feature.get("geometry") or {}
            coordinates = geometry.get("coordinates") or []
            if geometry.get("type") == "Point" and len(coordinates) >= 2:
                observation["longitude"] = coordinates[0]
                observation["latitude"] = coordinates[1]
            if props.get("created") is not None:
                observation["created"] = props["created"]
            if props.get("qcStatus") is not None:
                observation["qc_status"] = props["qcStatus"]
            observations[param_id] = observation

        return observations

    async def _get_latest_observations(
        self,
        api_url: str,
        station_id: str,
        **extra_params: str,
    ) -> dict[str, Any]:
        """Fetch one bounded page of observations and keep the newest per parameter.

        Observations are never paginated: the endpoints expose large historical
        result sets and Home Assistant's first refresh must stay bounded.
        """
        params = {
            "stationId": station_id,
            "limit": OBSERVATION_PAGE_SIZE,
            "offset": 0,
            **extra_params,
        }
        data = await self._request(f"{api_url}/collections/observation/items", params)
        return self._parse_observations(data)

    async def get_observations(self, station_id: str) -> dict[str, Any]:
        """Fetch the latest weather observations, keyed by parameter id."""
        # Do not add sortorder here; the live metObs API returns "Unknown sortorder".
        return await self._get_latest_observations(METOBS_URL, station_id)

    async def get_sea_observations(self, station_id: str) -> dict[str, Any]:
        """Fetch the latest sea-level and water-temperature observations."""
        # oceanObs supports sorting, so a descending page finds every currently
        # reported parameter in one bounded request.
        return await self._get_latest_observations(
            OCEANOBS_URL, station_id, sortorder="observed,DESC"
        )

    async def get_tidewater_forecast(
        self,
        station_id: str,
        start: datetime,
        end: datetime,
    ) -> list[dict[str, Any]]:
        """Fetch astronomical tide predictions for a prediction station."""
        params = {
            "stationId": station_id,
            "datetime": _datetime_range(start, end),
            # A 24-hour response contains about 144 ten-minute predictions
            # plus minima and maxima, so this remains a bounded request.
            "limit": 500,
            "offset": 0,
        }
        data = await self._request(f"{OCEANOBS_URL}/collections/tidewater/items", params)

        predictions: list[dict[str, Any]] = []
        for feature in data.get("features", []):
            props = feature.get("properties", {})
            if props.get("predictionTime") is None or props.get("predictionType") is None:
                continue
            predictions.append(
                {
                    "value": props.get("value"),
                    "prediction_time": props["predictionTime"],
                    "prediction_type": props["predictionType"],
                    "created": props.get("created"),
                    "station_id": str(props.get("stationId") or station_id),
                }
            )
        return sorted(predictions, key=lambda prediction: prediction["prediction_time"])

    @staticmethod
    def _dkss_collection_for_position(latitude: float, longitude: float) -> str:
        """Choose DMI's most detailed DKSS model covering a position."""
        for collection_id, west, east, south, north in DKSS_MODEL_AREAS:
            if west <= longitude <= east and south <= latitude <= north:
                return collection_id
        return DKSS_FALLBACK_COLLECTION

    @staticmethod
    def _axis_values(axis: dict[str, Any]) -> list[float]:
        """Expand a CoverageJSON numeric axis into explicit values."""
        if isinstance(axis.get("values"), list):
            return [float(value) for value in axis["values"]]
        count = int(axis.get("num") or 0)
        if count <= 0:
            return []
        start = float(axis["start"])
        if count == 1:
            return [start]
        step = (float(axis["stop"]) - start) / (count - 1)
        return [start + step * index for index in range(count)]

    @classmethod
    def _parse_dkss_coverage(
        cls,
        data: dict[str, Any],
        *,
        latitude: float,
        longitude: float,
        collection_id: str,
    ) -> dict[str, Any] | None:
        """Extract the forecast of the closest wet grid cell from a DKSS coverage.

        Values are laid out time-major: index = time * cells + y * width + x.
        """
        axes = data.get("domain", {}).get("axes", {})
        time_values = axes.get("t", {}).get("values", [])
        x_values = cls._axis_values(axes.get("x", {}))
        y_values = cls._axis_values(axes.get("y", {}))
        values = data.get("ranges", {}).get("sea-mean-deviation", {}).get("values", [])
        if not time_values or not x_values or not y_values or not values:
            return None

        cell_count = len(x_values) * len(y_values)

        def cell_series(cell_index: int) -> Iterator[tuple[Any, Any]]:
            """Yield the (time, value) pairs of a cell that have a value."""
            for time_index, forecast_time in enumerate(time_values):
                value = _value_at(values, time_index * cell_count + cell_index)
                if value is not None:
                    yield forecast_time, value

        longitude_scale = math.cos(math.radians(latitude))
        wet_cells = [
            (
                (model_latitude - latitude) ** 2
                + ((model_longitude - longitude) * longitude_scale) ** 2,
                y_index,
                x_index,
            )
            for y_index, model_latitude in enumerate(y_values)
            for x_index, model_longitude in enumerate(x_values)
            # A cell is wet (sea, not land) when it has any value; stop at the first.
            if any(cell_series(y_index * len(x_values) + x_index))
        ]
        if not wet_cells:
            return None

        _, y_index, x_index = min(wet_cells)
        return {
            "collection_id": collection_id,
            "model_latitude": y_values[y_index],
            "model_longitude": x_values[x_index],
            # DKSS sea-mean-deviation is metres; sea sensors use centimetres.
            "forecast": [
                {"datetime": forecast_time, "value": round(float(value) * 100, 2)}
                for forecast_time, value in cell_series(y_index * len(x_values) + x_index)
            ],
        }

    async def get_dkss_forecast(
        self,
        latitude: float,
        longitude: float,
        start: datetime,
        end: datetime,
    ) -> dict[str, Any] | None:
        """Fetch the DKSS sea-level forecast nearest a tide gauge.

        Falls back to the broad North Sea/Baltic model when the detailed model
        has no wet cell near the position.
        """
        collection_ids = dict.fromkeys(
            (self._dkss_collection_for_position(latitude, longitude), DKSS_FALLBACK_COLLECTION)
        )
        params = _position_params(
            latitude,
            longitude,
            "sea-mean-deviation",
            datetime=_datetime_range(start, end),
        )
        for collection_id in collection_ids:
            data = await self._request(
                f"{FORECAST_URL}/collections/{collection_id}/position", params
            )
            parsed = self._parse_dkss_coverage(
                data,
                latitude=latitude,
                longitude=longitude,
                collection_id=collection_id,
            )
            if parsed is not None:
                return parsed
        return None

    async def get_forecast(self, latitude: float, longitude: float) -> dict[str, Any]:
        """Fetch the hourly HARMONIE forecast for a coordinate."""
        data = await self._request(
            f"{FORECAST_URL}/collections/harmonie_dini_sf/position",
            _position_params(latitude, longitude, ",".join(FORECAST_PARAMETERS.values())),
        )

        ranges = data.get("ranges", {})
        time_values = data.get("domain", {}).get("axes", {}).get("t", {}).get("values", [])
        series = {
            field: ranges.get(parameter, {}).get("values", [])
            for field, parameter in FORECAST_PARAMETERS.items()
        }
        previous_precipitation: Decimal | None = None

        def hourly_precipitation(value: Any) -> float:
            """Convert DMI's cumulative precipitation into the amount for this hour.

            Decimal subtraction keeps 0.3 - 0.2 at 0.1 without a fixed precision.
            """
            nonlocal previous_precipitation
            current = Decimal(str(value))
            previous = previous_precipitation
            previous_precipitation = current
            return float(current if previous is None else max(current - previous, 0))

        conversions = {
            "temperature": lambda kelvin: kelvin - KELVIN_OFFSET,
            "precipitation": hourly_precipitation,
            "cloud_cover": _cloud_cover_percent,
        }

        # Values are read per forecast hour, so samples beyond the time axis are ignored.
        hourly: list[dict[str, Any]] = []
        for index, time_value in enumerate(time_values):
            entry: dict[str, Any] = {"datetime": time_value}
            for field, values in series.items():
                if index < len(values) and values[index] is not None:
                    entry[field] = conversions.get(field, lambda raw: raw)(values[index])
            hourly.append(entry)

        return {"hourly": hourly}

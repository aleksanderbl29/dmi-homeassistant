"""Data update coordinator for DMI Weather integration."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.event import async_track_point_in_utc_time
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .api import (
    CannotConnect,
    DMIApiClient,
    RateLimitExceeded,
    RequestTimeout,
    UpstreamError,
)
from .const import (
    CONF_BACKUP_PARAMETERS,
    CONF_BACKUP_STATIONS,
    CONF_HAS_SEA_OBSERVATIONS,
    CONF_INCLUDE_FORECAST,
    CONF_LATITUDE,
    CONF_LONGITUDE,
    CONF_SEA_OBSERVATION_STATION_ID,
    CONF_SEA_OBSERVATION_STATION_NAME,
    CONF_SETUP_TYPE,
    CONF_SOURCE_STATION_ID,
    CONF_SOURCE_STATION_NAME,
    CONF_SOURCE_TYPE,
    CONF_STATION_ID,
    CONF_STATION_NAME,
    CONF_TIDEWATER_STATION_ID,
    CONF_UPDATE_INTERVAL,
    DEFAULT_STATION_NAME,
    DEFAULT_UPDATE_INTERVAL,
    DOMAIN,
    SETUP_TYPE_ADVANCED,
    SETUP_TYPE_NORMAL,
    SETUP_TYPE_SEA,
    SOURCE_TYPE_BACKUP,
    SOURCE_TYPE_PRIMARY,
)

_LOGGER = logging.getLogger(__name__)

# Fixed cooldown applied after a 429, independent of HA's own retry backoff.
RATE_LIMIT_COOLDOWN = timedelta(minutes=1)
MAX_RATE_LIMIT_COOLDOWN = timedelta(hours=1)

# Keep this outside the config-entry coordinator map so it survives failed
# setup attempts and is shared by every DMI entry in the Home Assistant
# instance. DMI applies fair-use limits across requests, not per coordinator.
RATE_LIMIT_STATE_KEY = f"{DOMAIN}_api_state"

# Minimum spacing between consecutive outbound requests in one update cycle,
# so requests are never burst back-to-back at DMI.
REQUEST_STAGGER_SECONDS = 2
UPDATE_TIMEOUT_SECONDS = 60
TIDEWATER_FORECAST_HOURS = 24
DKSS_FORECAST_HOURS = 120
TIDEWATER_FORECAST_REFRESH_INTERVAL = timedelta(hours=6)
DKSS_FORECAST_REFRESH_INTERVAL = timedelta(hours=3)
WEATHER_FORECAST_REFRESH_INTERVAL = timedelta(hours=3)
WEATHER_FORECAST_RETRY_INTERVAL = timedelta(minutes=1)
MAX_UNAVAILABLE_FORECAST_RETRY_INTERVAL = timedelta(minutes=5)

# Every failure a DMI request can raise. CannotConnect also covers
# UpstreamError and RequestTimeout.
REQUEST_ERRORS = (CannotConnect, RateLimitExceeded, TimeoutError)

# How a failed observation refresh is logged and reported, as
# (error type, warning when cached data is served, UpdateFailed prefix).
# The first matching type wins, so subclasses must precede CannotConnect, and
# together the types must cover every error _cached_data_or_raise is given.
_REFRESH_FAILURES: tuple[tuple[type[Exception], str, str], ...] = (
    (
        UpstreamError,
        "DMI upstream API failure while refreshing %s; continuing to serve cached data: %s",
        "Upstream API error",
    ),
    (
        RequestTimeout,
        "DMI request timeout while refreshing %s; continuing to serve cached data: %s",
        "Timeout fetching data",
    ),
    (
        CannotConnect,
        "Failed to refresh DMI data for %s due to a connection error; "
        "continuing to serve cached data: %s",
        "Connection error",
    ),
    (
        TimeoutError,
        "Timed out refreshing DMI data for %s; continuing to serve cached data: %s",
        "Timeout fetching data",
    ),
)


def _optional_float(value: Any) -> float | None:
    """Return a stored coordinate as a float, keeping None."""
    return float(value) if value is not None else None


def _exponential_backoff(base: timedelta, attempts: int, cap: timedelta) -> timedelta:
    """Return base doubled for every attempt after the first, capped at cap."""
    return base * min(2 ** (attempts - 1), cap // base)


def _not_before(deadline: datetime, err: RateLimitExceeded) -> datetime:
    """Respect the server's Retry-After deadline when it is later."""
    return max(deadline, err.retry_at) if err.retry_at is not None else deadline


def _future_items(
    items: list[dict[str, Any]],
    timestamp_key: str,
    now: datetime,
) -> list[dict[str, Any]]:
    """Return the items whose timestamp has not passed yet."""
    future_items = []
    for item in items:
        timestamp = item.get(timestamp_key)
        parsed = dt_util.parse_datetime(timestamp) if isinstance(timestamp, str) else None
        if parsed is not None and parsed >= now:
            future_items.append(item)
    return future_items


def _with_future_items(
    payload: dict[str, Any] | None,
    list_key: str,
    now: datetime,
) -> dict[str, Any] | None:
    """Return a forecast payload with its expired series items removed."""
    if payload is None:
        return None
    return {**payload, list_key: _future_items(payload.get(list_key, []), "datetime", now)}


def _annotate_observations(
    observations: dict[str, Any],
    *,
    station_id: str,
    station_name: str,
    source_type: str,
) -> dict[str, Any]:
    """Attach source station metadata to every observation."""
    return {
        parameter_id: {
            **observation,
            CONF_SOURCE_STATION_ID: station_id,
            CONF_SOURCE_STATION_NAME: station_name,
            CONF_SOURCE_TYPE: source_type,
        }
        for parameter_id, observation in observations.items()
    }


@dataclass
class _SharedApiState:
    """Rate-limit and concurrency state shared by all DMI config entries."""

    update_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    rate_limited_until: datetime | None = None
    consecutive_rate_limits: int = 0


@dataclass
class _ForecastCache:
    """A forecast product refreshed less often than the observations."""

    refresh_interval: timedelta
    data: Any = None
    attempted_at: datetime | None = None

    def is_due(self, now: datetime) -> bool:
        """Return whether the product should be requested again."""
        return self.attempted_at is None or now - self.attempted_at >= self.refresh_interval


class DMIDataUpdateCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    """Coordinator for fetching DMI weather data."""

    config_entry: ConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        config_entry: ConfigEntry,
        api_client: DMIApiClient,
    ) -> None:
        """Initialize the coordinator from the config entry's data and options."""
        self.api = api_client
        data = config_entry.data
        options = config_entry.options

        self.station_id: str = str(data.get(CONF_STATION_ID) or "")
        self.station_name: str = str(data.get(CONF_STATION_NAME) or DEFAULT_STATION_NAME)
        self.setup_type: str = str(data.get(CONF_SETUP_TYPE) or SETUP_TYPE_NORMAL)
        self.has_sea_observations: bool = bool(data.get(CONF_HAS_SEA_OBSERVATIONS, True))
        self.sea_observation_station_id: str = str(data.get(CONF_SEA_OBSERVATION_STATION_ID) or "")
        self.sea_observation_station_name: str = str(
            data.get(CONF_SEA_OBSERVATION_STATION_NAME) or self.sea_observation_station_id
        )
        self.tidewater_station_id: str = str(data.get(CONF_TIDEWATER_STATION_ID) or "")
        self.backup_stations: list[dict[str, Any]] = list(data.get(CONF_BACKUP_STATIONS, []))
        self.latitude: float | None = _optional_float(data.get(CONF_LATITUDE))
        self.longitude: float | None = _optional_float(data.get(CONF_LONGITUDE))
        self.include_forecast: bool = self.setup_type != SETUP_TYPE_SEA and options.get(
            CONF_INCLUDE_FORECAST, True
        )
        # The weather forecast is requested for a coordinate, so it needs one.
        self.weather_forecast_enabled: bool = bool(
            self.include_forecast and self.latitude is not None and self.longitude is not None
        )

        # The state must outlive this coordinator because Home Assistant
        # recreates coordinators when an initial config-entry setup is retried.
        self._api_state: _SharedApiState = hass.data.setdefault(
            RATE_LIMIT_STATE_KEY, _SharedApiState()
        )

        # Forecast products change much less often than observations, so each
        # is cached and refreshed on its own interval.
        self._tidewater = _ForecastCache(TIDEWATER_FORECAST_REFRESH_INTERVAL)
        self._dkss = _ForecastCache(DKSS_FORECAST_REFRESH_INTERVAL)
        self._weather = _ForecastCache(WEATHER_FORECAST_REFRESH_INTERVAL)
        self._weather_forecast_retry_at: datetime | None = None
        self._weather_forecast_rate_limits: int = 0
        self._weather_forecast_fetching = False
        self._weather_forecast_retry_unsub: Callable[[], None] | None = None
        self._weather_forecast_retry_tasks: set[asyncio.Task[None]] = set()

        # Sensor platform tracks which observation keys already have entities.
        self.known_sensor_keys: set[str] = set()

        super().__init__(
            hass,
            _LOGGER,
            name=f"{DOMAIN} ({self.station_name})",
            update_interval=timedelta(
                minutes=options.get(CONF_UPDATE_INTERVAL, DEFAULT_UPDATE_INTERVAL // 60)
            ),
            config_entry=config_entry,
        )

    @property
    def _stopping(self) -> bool:
        """Return whether the entry or Home Assistant is shutting down."""
        return self._shutdown_requested or self.hass.is_stopping

    async def async_shutdown(self) -> None:
        """Cancel scheduled and in-flight forecast retries when unloading the entry."""
        await super().async_shutdown()
        self._cancel_weather_forecast_retry()
        pending = self._weather_forecast_retry_tasks - {asyncio.current_task()}
        for task in pending:
            task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
        self._weather_forecast_retry_at = None

    # --- Weather forecast retries ---

    @property
    def weather_forecast_status(self) -> str:
        """Return forecast progress independently of observation availability."""
        if self._weather_forecast_fetching:
            return "fetching"
        if self._weather_forecast_retry_at is not None:
            return "retry_scheduled"
        return "available" if self._has_hourly_forecast(dt_util.utcnow()) else "no_data"

    @property
    def weather_forecast_retry_at(self) -> datetime | None:
        """Return the next scheduled weather forecast retry time."""
        return self._weather_forecast_retry_at

    @callback
    def _cancel_weather_forecast_retry(self) -> None:
        """Cancel the pending forecast retry timer, if present."""
        if self._weather_forecast_retry_unsub is not None:
            self._weather_forecast_retry_unsub()
            self._weather_forecast_retry_unsub = None

    @callback
    def _schedule_weather_forecast_retry(self, retry_at: datetime) -> None:
        """Retry the weather forecast at retry_at, replacing any pending retry."""
        self._weather_forecast_retry_at = retry_at
        self._cancel_weather_forecast_retry()
        if self._stopping:
            return
        self._weather_forecast_retry_unsub = async_track_point_in_utc_time(
            self.hass,
            self._async_retry_weather_forecast,
            retry_at,
        )

    async def _async_retry_weather_forecast(self, _: datetime) -> None:
        """Retry only the failed forecast when its deadline arrives."""
        self._weather_forecast_retry_unsub = None
        if self._stopping or not self.weather_forecast_enabled:
            return

        task = asyncio.current_task()
        if task is not None:
            self._weather_forecast_retry_tasks.add(task)
        try:
            async with self._api_state.update_lock:
                if self._stopping:
                    return
                now = dt_util.utcnow()
                if self._weather_forecast_retry_at is None or now < self._weather_forecast_retry_at:
                    return

                if self._is_rate_limited(now):
                    self._schedule_weather_forecast_retry(self._api_state.rate_limited_until)
                    self.async_update_listeners()
                    return

                await self._async_fetch_weather_forecast(now)
                if self.data is not None:
                    self.data = {**self.data, "forecast": self._current_weather_forecast(now)}
                    self.async_update_listeners()
        finally:
            if task is not None:
                self._weather_forecast_retry_tasks.discard(task)

    async def _async_fetch_weather_forecast(self, now: datetime) -> None:
        """Fetch a forecast while publishing request progress to existing entities."""
        self._weather_forecast_fetching = True
        if self.data is not None:
            self.async_update_listeners()
        try:
            async with asyncio.timeout(UPDATE_TIMEOUT_SECONDS):
                self._weather.attempted_at = now
                self._weather.data = await self.api.get_forecast(self.latitude, self.longitude)
            self._weather_forecast_retry_at = None
            self._weather_forecast_rate_limits = 0
            self._cancel_weather_forecast_retry()
        except REQUEST_ERRORS as err:
            self._record_weather_forecast_failure(err)
        finally:
            self._weather_forecast_fetching = False

    def _record_weather_forecast_failure(self, err: Exception) -> None:
        """Schedule a forecast retry, backing off when DMI returns HTTP 429."""
        if self._stopping:
            return
        now = dt_util.utcnow()
        if isinstance(err, RateLimitExceeded):
            self._weather_forecast_rate_limits += 1
            # Back off longer while a usable forecast is still cached.
            retry_cap = (
                MAX_RATE_LIMIT_COOLDOWN
                if self._has_hourly_forecast(now)
                else MAX_UNAVAILABLE_FORECAST_RETRY_INTERVAL
            )
            delay = _exponential_backoff(
                WEATHER_FORECAST_RETRY_INTERVAL, self._weather_forecast_rate_limits, retry_cap
            )
            retry_at = _not_before(now + delay, err)
        else:
            self._weather_forecast_rate_limits = 0
            retry_at = now + WEATHER_FORECAST_RETRY_INTERVAL

        self._schedule_weather_forecast_retry(retry_at)
        _LOGGER.warning(
            "Failed to refresh weather forecast for %s; retrying at %s; "
            "continuing with cached forecast: %s",
            self.station_id,
            retry_at,
            err,
        )

    def _weather_forecast_due(self, now: datetime) -> bool:
        """Return whether this update should request the weather forecast."""
        if self._weather_forecast_retry_at is not None:
            return now >= self._weather_forecast_retry_at
        return self._weather.is_due(now)

    # --- Cached forecast output ---

    def _current_weather_forecast(self, now: datetime) -> dict[str, Any] | None:
        """Return weather forecast metadata with unexpired hourly values."""
        return _with_future_items(self._weather.data, "hourly", now)

    def _has_hourly_forecast(self, now: datetime) -> bool:
        """Return whether the cached weather forecast still has future hours."""
        return bool((self._current_weather_forecast(now) or {}).get("hourly"))

    def _current_tidewater_forecast(self, now: datetime) -> list[dict[str, Any]] | None:
        """Return unexpired astronomical tide predictions."""
        if self._tidewater.data is None:
            return None
        return _future_items(self._tidewater.data, "prediction_time", now)

    def _current_dkss_forecast(self, now: datetime) -> dict[str, Any] | None:
        """Return DKSS metadata with unexpired forecast values."""
        return _with_future_items(self._dkss.data, "forecast", now)

    # --- Updates ---

    @staticmethod
    def _empty_data() -> dict[str, Any]:
        """Return an unavailable payload that allows setup to complete."""
        return {
            "observations": {},
            "forecast": None,
            "tidewater_forecast": None,
            "dkss_forecast": None,
            "last_updated": None,
        }

    def _cached_or_empty_data(self) -> dict[str, Any]:
        """Return the last data, or an empty payload before the first success."""
        return self.data if self.data is not None else self._empty_data()

    def _is_rate_limited(self, now: datetime) -> bool:
        """Return whether the shared DMI rate-limit cooldown is active."""
        until = self._api_state.rate_limited_until
        return until is not None and now < until

    async def _async_update_data(self) -> dict[str, Any]:
        """Fetch data from DMI, serving cached data when a refresh fails.

        Raises:
            UpdateFailed: If data fetch fails and no cached data is available.
        """
        # Multiple entries (and overlapping manual refreshes) otherwise burst
        # requests at DMI together. Recheck the shared cooldown only after
        # acquiring the lock because another entry may have just received 429.
        async with self._api_state.update_lock:
            return await self._async_update_data_locked()

    async def _async_update_data_locked(self) -> dict[str, Any]:
        """Fetch data while holding the shared DMI update lock."""
        now = dt_util.utcnow()

        # While rate limited, skip DMI entirely and serve cached data instead of
        # raising, so HA doesn't see a failure and accelerate its retry backoff.
        if self._is_rate_limited(now):
            _LOGGER.debug(
                "Skipping update for %s, still in rate-limit cooldown until %s",
                self.station_id,
                self._api_state.rate_limited_until,
            )
            return self._cached_or_empty_data()

        try:
            async with asyncio.timeout(UPDATE_TIMEOUT_SECONDS):
                _LOGGER.debug(
                    "Updating DMI data for station %s (forecast enabled=%s, coords=%s,%s)",
                    self.station_id,
                    self.include_forecast,
                    self.latitude,
                    self.longitude,
                )
                observations = await self._async_fetch_observations()

                is_sea = self.setup_type == SETUP_TYPE_SEA
                if is_sea and self.tidewater_station_id and self._tidewater.is_due(now):
                    await self._async_refresh_tidewater_forecast(now)
                tidewater_forecast = self._current_tidewater_forecast(now)

                if (
                    is_sea
                    and self.latitude is not None
                    and self.longitude is not None
                    and self._dkss.is_due(now)
                ):
                    await self._async_refresh_dkss_forecast(now)
                dkss_forecast = self._current_dkss_forecast(now)

                if self.weather_forecast_enabled and self._weather_forecast_due(now):
                    await asyncio.sleep(REQUEST_STAGGER_SECONDS)
                    await self._async_fetch_weather_forecast(now)
                forecast = self._current_weather_forecast(now)
        except RateLimitExceeded as err:
            self._start_rate_limit_cooldown(err)
            if self.data is None:
                _LOGGER.warning(
                    "Loading entry %s without initial data; DMI will be retried "
                    "on the next scheduled update",
                    self.station_id,
                )
            return self._cached_or_empty_data()
        except (CannotConnect, TimeoutError) as err:
            return self._cached_data_or_raise(err)

        # DMI is accepting requests again: clear the shared cooldown and backoff.
        self._api_state.rate_limited_until = None
        self._api_state.consecutive_rate_limits = 0
        return {
            "observations": observations,
            "forecast": forecast,
            "tidewater_forecast": tidewater_forecast,
            "dkss_forecast": dkss_forecast,
            "last_updated": now,
        }

    def _start_rate_limit_cooldown(self, err: RateLimitExceeded) -> None:
        """Pause every DMI entry, backing off exponentially on repeated 429s."""
        self._api_state.consecutive_rate_limits += 1
        cooldown = _exponential_backoff(
            RATE_LIMIT_COOLDOWN,
            self._api_state.consecutive_rate_limits,
            MAX_RATE_LIMIT_COOLDOWN,
        )
        self._api_state.rate_limited_until = _not_before(dt_util.utcnow() + cooldown, err)
        _LOGGER.warning(
            "DMI rate limit hit for %s, pausing all DMI updates for %s until %s",
            self.station_id,
            cooldown,
            self._api_state.rate_limited_until,
        )

    def _cached_data_or_raise(self, err: Exception) -> dict[str, Any]:
        """Serve cached data after a failed refresh, or fail when there is none."""
        warning, failure = next(
            (warning, failure)
            for error_type, warning, failure in _REFRESH_FAILURES
            if isinstance(err, error_type)
        )
        if self.data is None:
            raise UpdateFailed(f"{failure}: {err}") from err
        _LOGGER.warning(warning, self.station_id, err)
        return self.data

    async def _async_fetch_observations(self) -> dict[str, Any]:
        """Fetch observations from the configured DMI dataset."""
        if self.setup_type == SETUP_TYPE_SEA:
            # Prediction-only sea stations read observations from a nearby gauge.
            station_id = self.sea_observation_station_id or (
                self.station_id if self.has_sea_observations else ""
            )
            station_name = self.sea_observation_station_name or (
                self.station_name if station_id == self.station_id else ""
            )
            observations = await self.api.get_sea_observations(station_id) if station_id else {}
        else:
            station_id = self.station_id
            station_name = self.station_name
            observations = await self.api.get_observations(station_id)

        observations = _annotate_observations(
            observations,
            station_id=station_id,
            station_name=station_name,
            source_type=(
                SOURCE_TYPE_PRIMARY if station_id == self.station_id else SOURCE_TYPE_BACKUP
            ),
        )
        if self.setup_type == SETUP_TYPE_ADVANCED:
            await self._async_merge_backup_observations(observations)
        return observations

    async def _async_merge_backup_observations(self, observations: dict[str, Any]) -> None:
        """Fill parameters the primary station lacks from the selected backup stations."""
        for backup in self.backup_stations:
            backup_station_id = str(backup.get(CONF_STATION_ID) or "")
            backup_station_name = str(backup.get(CONF_STATION_NAME) or backup_station_id)
            selected_parameters = {
                str(parameter_id)
                for parameter_id in backup.get(CONF_BACKUP_PARAMETERS, [])
                if parameter_id
            }
            if not backup_station_id or not selected_parameters:
                continue

            await asyncio.sleep(REQUEST_STAGGER_SECONDS)
            try:
                backup_observations = await self.api.get_observations(backup_station_id)
            except (CannotConnect, TimeoutError) as err:
                # RateLimitExceeded propagates to start the shared cooldown.
                _LOGGER.warning(
                    "Failed to fetch backup observations for station %s; skipping backup: %s",
                    backup_station_id,
                    err,
                )
                continue

            backup_observations = _annotate_observations(
                {
                    parameter_id: observation
                    for parameter_id, observation in backup_observations.items()
                    if parameter_id in selected_parameters and parameter_id not in observations
                },
                station_id=backup_station_id,
                station_name=backup_station_name,
                source_type=SOURCE_TYPE_BACKUP,
            )
            observations.update(backup_observations)

    async def _async_refresh_tidewater_forecast(self, now: datetime) -> None:
        """Refresh the astronomical tide predictions."""
        await self._async_refresh_forecast(
            self._tidewater,
            now,
            lambda: self.api.get_tidewater_forecast(
                self.tidewater_station_id,
                now,
                now + timedelta(hours=TIDEWATER_FORECAST_HOURS),
            ),
            "Failed to refresh tide predictions for station %s; "
            "continuing with cached predictions: %s",
            self.tidewater_station_id,
        )

    async def _async_refresh_dkss_forecast(self, now: datetime) -> None:
        """Refresh the DKSS storm-surge forecast."""
        await self._async_refresh_forecast(
            self._dkss,
            now,
            lambda: self.api.get_dkss_forecast(
                self.latitude,
                self.longitude,
                now,
                now + timedelta(hours=DKSS_FORECAST_HOURS),
            ),
            "Failed to refresh DKSS forecast at %s,%s; continuing with cached forecast: %s",
            self.latitude,
            self.longitude,
        )

    @staticmethod
    async def _async_refresh_forecast(
        cache: _ForecastCache,
        now: datetime,
        fetch: Callable[[], Awaitable[Any]],
        failure_message: str,
        *failure_args: Any,
    ) -> None:
        """Refresh a cached forecast, keeping the cached copy when the request fails."""
        await asyncio.sleep(REQUEST_STAGGER_SECONDS)
        cache.attempted_at = now
        try:
            cache.data = await fetch()
        except REQUEST_ERRORS as err:
            _LOGGER.warning(failure_message, *failure_args, err)

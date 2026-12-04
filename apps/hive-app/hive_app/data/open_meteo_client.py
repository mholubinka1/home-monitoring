from collections.abc import Callable
from datetime import UTC, date, datetime
from typing import Any

import requests
from pydantic import BaseModel, ValidationError

from common.local_day import get_local_timezone
from hive_app.common.config import LocationSettings
from hive_app.data.model import (
    WeatherForecastDay,
    WeatherForecastHour,
    WeatherObservation,
)
from hive_app.data.weather_types import (
    REQUEST_TIMEOUT_SECONDS,
    FiniteFloat,
    location_key,
)

HOURLY_VARIABLES = (
    "temperature_2m",
    "relative_humidity_2m",
    "surface_pressure",
    "wind_speed_10m",
    "precipitation",
    "shortwave_radiation",
    "cloud_cover",
    "sunshine_duration",
)
HOURLY_FIELDS = ",".join(HOURLY_VARIABLES)
# The label on every backfilled (archive) observation, whichever endpoint
# supplied it (ADR-0029); the backfill's report filters on it.
ARCHIVE_SOURCE = "open-meteo-archive"
# Each live run re-reads this many past hours (plus the current hour's stamp),
# so an hour missed by an earlier run -- the daily restart, an outage -- is
# filled by the next one.
LOOKBACK_HOURS = 24
FORECAST_HOURLY_FIELDS = "temperature_2m,shortwave_radiation"
# Open-Meteo's forecast_hours counts from the current hour: 54 covers the rest
# of today plus all of tomorrow (the room forecast's horizon) in any hour.
FORECAST_HOURS = 54
DAILY_FIELDS = "temperature_2m_max,temperature_2m_min,temperature_2m_mean"


def _values_or_nulls(
    values: list[FiniteFloat | None] | None, length: int
) -> list[float | None]:
    """An array Open-Meteo omitted means no value for any entry."""
    return [None] * length if values is None else list(values)


class OpenMeteoHourly(BaseModel):
    time: list[datetime]
    temperature_2m: list[FiniteFloat | None] | None = None
    relative_humidity_2m: list[FiniteFloat | None] | None = None
    surface_pressure: list[FiniteFloat | None] | None = None
    wind_speed_10m: list[FiniteFloat | None] | None = None
    precipitation: list[FiniteFloat | None] | None = None
    shortwave_radiation: list[FiniteFloat | None] | None = None
    cloud_cover: list[FiniteFloat | None] | None = None
    sunshine_duration: list[FiniteFloat | None] | None = None

    def series(self) -> dict[str, list[float | None]]:
        """Every requested variable's values, one per hour. Open-Meteo may omit
        a variable's array entirely; that means no value for any hour, not a
        length mismatch."""
        return {
            name: _values_or_nulls(getattr(self, name), len(self.time))
            for name in HOURLY_VARIABLES
        }


def _checked_hourly(
    hourly_payload: dict[str, Any],
) -> tuple[OpenMeteoHourly, dict[str, list[float | None]]]:
    hourly = OpenMeteoHourly.model_validate(hourly_payload)
    series = hourly.series()
    mismatched = {
        name: len(values)
        for name, values in series.items()
        if len(values) != len(hourly.time)
    }
    if mismatched:
        raise ValueError(
            "Open-Meteo hourly response has mismatched array lengths: "
            f"{len(hourly.time)} time entries vs {mismatched}."
        )
    return hourly, series


class OpenMeteoDaily(BaseModel):
    time: list[date]
    temperature_2m_max: list[FiniteFloat]
    temperature_2m_min: list[FiniteFloat | None] | None = None
    temperature_2m_mean: list[FiniteFloat | None] | None = None


class OpenMeteoForecastResponse(BaseModel):
    daily: OpenMeteoDaily


class OpenMeteoClient:
    base_url: str = "https://api.open-meteo.com/v1/forecast"
    archive_url: str = "https://archive-api.open-meteo.com/v1/archive"

    def __init__(
        self,
        settings: LocationSettings,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._settings = settings
        self._clock = clock

    def _request(
        self, endpoint_params: dict[str, str], url: str | None = None
    ) -> dict[str, Any]:
        # Shared by every Open-Meteo endpoint this client calls: latitude
        # and longitude. Each caller passes its own "timezone" (see each
        # call site): the hourly calls use UTC, the daily forecast local days.
        response = requests.get(
            url=url if url is not None else self.base_url,
            params={
                "latitude": str(self._settings.latitude),
                "longitude": str(self._settings.longitude),
                **endpoint_params,
            },
            timeout=REQUEST_TIMEOUT_SECONDS,
        )
        response.raise_for_status()
        return response.json()

    def get_recent_observations(self) -> list[WeatherObservation]:
        payload = self._request(
            {
                "hourly": HOURLY_FIELDS,
                "past_hours": str(LOOKBACK_HOURS),
                # Only the current hour's stamp, whose sums cover the hour
                # that has just ended (Open-Meteo stamps an hourly sum at the
                # end of its hour; confirmed against the archive, ADR-0029).
                "forecast_hours": "1",
                # Forcing UTC means the naive hour stamps Open-Meteo returns
                # can be treated as UTC below without guessing an offset.
                "timezone": "UTC",
            }
        )
        return self._hourly_observations(payload["hourly"], "open-meteo")

    def get_archive_observations(
        self, start: date, end: date
    ) -> list[WeatherObservation]:
        """Hourly history from the archive for start..end inclusive. The archive
        returns provisional values up to the end of the current day; hours after
        the latest completed one are dropped, as for the live job."""
        payload = self._request(
            {
                "start_date": start.isoformat(),
                "end_date": end.isoformat(),
                "hourly": HOURLY_FIELDS,
                "timezone": "UTC",
            },
            url=self.archive_url,
        )
        return self._hourly_observations(payload["hourly"], ARCHIVE_SOURCE)

    def _hourly_observations(
        self, hourly_payload: dict[str, Any], source: str
    ) -> list[WeatherObservation]:
        """Shared by the live and archive paths so both map variables identically."""
        hourly, series = _checked_hourly(hourly_payload)
        location = location_key(self._settings.latitude, self._settings.longitude)
        current_hour = self._clock().replace(minute=0, second=0, microsecond=0)

        observations = []
        for i, naive_hour in enumerate(hourly.time):
            # Open-Meteo's naive stamps are UTC because the request asked for it.
            observed_at = naive_hour.replace(tzinfo=UTC)
            if observed_at > current_hour:
                continue
            hour = {name: values[i] for name, values in series.items()}
            # An hour with no values at all carries no information to store.
            if all(value is None for value in hour.values()):
                continue
            observations.append(
                WeatherObservation(
                    source=source,
                    location=location,
                    observed_at=observed_at,
                    temp=hour["temperature_2m"],
                    humidity=hour["relative_humidity_2m"],
                    pressure=hour["surface_pressure"],
                    wind_speed=hour["wind_speed_10m"],
                    precipitation=hour["precipitation"],
                    shortwave_radiation=hour["shortwave_radiation"],
                    cloud_cover=hour["cloud_cover"],
                    sunshine_duration=hour["sunshine_duration"],
                )
            )
        return observations

    def get_hourly_forecast(self) -> list[WeatherForecastHour]:
        payload = self._request(
            {
                "hourly": FORECAST_HOURLY_FIELDS,
                "forecast_hours": str(FORECAST_HOURS),
                "timezone": "UTC",
            }
        )
        hourly, series = _checked_hourly(payload["hourly"])
        location = location_key(self._settings.latitude, self._settings.longitude)
        fetched_at = self._clock()
        return [
            WeatherForecastHour(
                source="open-meteo",
                location=location,
                # Naive UTC as Open-Meteo gives it, stored as given.
                forecast_at=forecast_at,
                temp=temp,
                shortwave_radiation=radiation,
                fetched_at=fetched_at,
            )
            for forecast_at, temp, radiation in zip(
                hourly.time,
                series["temperature_2m"],
                series["shortwave_radiation"],
            )
            # An hour with neither value carries no information to store.
            if temp is not None or radiation is not None
        ]

    def get_forecast(self) -> list[WeatherForecastDay]:
        payload = self._request(
            {
                "daily": DAILY_FIELDS,
                # This repo buckets "day" as the configured local calendar
                # day (Europe/London by default) for consumption/cost data
                # (ADR-0010), not UTC -- requesting Open-Meteo's daily
                # aggregation in that same timezone keeps target_date aligned
                # with daily_consumption_summary's day boundaries, so a later
                # join (the heating model, ADR-0030) compares like-for-like
                # days instead of drifting by up to an hour around clock
                # changes.
                "timezone": get_local_timezone().key,
            }
        )
        try:
            parsed = OpenMeteoForecastResponse.model_validate(payload)
        except ValidationError as e:
            # A validation error quotes its input, and the response echoes the
            # coordinates; the job's error can reach the public ntfy topic, so
            # name only the failing fields' paths.
            fields = ", ".join(
                ".".join(map(str, error["loc"]))
                for error in e.errors(include_input=False)
            )
            raise ValueError(
                f"Open-Meteo forecast response is malformed at: {fields}."
            ) from None
        daily = parsed.daily

        min_temps = _values_or_nulls(daily.temperature_2m_min, len(daily.time))
        mean_temps = _values_or_nulls(daily.temperature_2m_mean, len(daily.time))

        if (
            len(daily.time) != len(daily.temperature_2m_max)
            or len(daily.time) != len(min_temps)
            or len(daily.time) != len(mean_temps)
        ):
            raise ValueError(
                "Open-Meteo forecast response has mismatched array lengths: "
                f"{len(daily.time)} time entries vs "
                f"{len(daily.temperature_2m_max)} temperature_2m_max entries vs "
                f"{len(min_temps)} temperature_2m_min entries vs "
                f"{len(mean_temps)} temperature_2m_mean entries."
            )

        fetched_at = self._clock()
        return [
            WeatherForecastDay(
                source="open-meteo",
                target_date=target_date,
                max_temp=max_temp,
                fetched_at=fetched_at,
                mean_temp=mean_temp,
                min_temp=min_temp,
            )
            for target_date, max_temp, mean_temp, min_temp in zip(
                daily.time, daily.temperature_2m_max, mean_temps, min_temps
            )
        ]

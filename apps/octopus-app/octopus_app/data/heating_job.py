"""Refreshes the heating model: refits it weekly and rewrites the forecast from
the stored (or newly fitted) model every run."""

import logging.config
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from logging import Logger, getLogger

from common import local_day
from octopus_app.common.logging import APP_LOGGER_NAME, config
from octopus_app.data import heating_forecast, heating_model
from octopus_app.data.gas_day import is_usable
from octopus_app.data.heating_model import BaselineKind, BaselinePoint, HeatingFit
from octopus_app.data.model import (
    ConsumptionSummary,
    Energy,
    HeatingForecastRecord,
    HeatingModelRecord,
    StoredHeatingModel,
)
from octopus_app.data.mysql.client import MariaDBClient

logging.config.dictConfig(config)
logger: Logger = getLogger(APP_LOGGER_NAME)

REFIT_AFTER_DAYS = 7  # a model this old or older is refitted
# Gas history is read from here: consumption summaries are never pruned, so the
# history keeps growing and a rolling cutoff would drop the oldest days.
HISTORY_START = date(2000, 1, 1)
FORECAST_DAYS = 7


def _require(value: float | None, name: str) -> float:
    if value is None:
        raise ValueError(f"a usable heating model is missing its {name}")
    return value


@dataclass(frozen=True)
class _RunInputs:
    """What one run reads: the usable gas days before today and the daily means."""

    today: date
    as_of: date
    summaries: list[ConsumptionSummary]
    gas: dict[date, float]
    means: dict[date, float]


@dataclass(frozen=True)
class _Derived:
    """What follows from the gas, the weather and a weight and threshold."""

    effective: dict[date, float]
    baseload: dict[date, BaselinePoint]


@dataclass(frozen=True)
class _Params:
    """The numbers a day is projected with."""

    threshold: float
    slope: float
    weight: float

    @classmethod
    def from_record(cls, record: HeatingModelRecord) -> "_Params":
        return cls(
            threshold=_require(record.threshold, "threshold"),
            slope=_require(record.slope, "slope"),
            weight=_require(record.weight, "weight"),
        )


def _usable_gas_summaries(
    mariadb: MariaDBClient, today: date
) -> list[ConsumptionSummary]:
    summaries = mariadb.read_daily_consumption_summary(Energy.gas, HISTORY_START, today)
    return [s for s in summaries if is_usable(s) and s.date < today]


def _load_inputs(mariadb: MariaDBClient, today: date) -> _RunInputs | None:
    summaries = _usable_gas_summaries(mariadb, today)
    if not summaries:
        return None
    gas = {s.date: float(s.total_kwh) for s in summaries}
    means = mariadb.read_complete_day_mean_temperatures(
        min(gas) - timedelta(days=1), today - timedelta(days=1)
    )
    return _RunInputs(today, max(gas), summaries, gas, means)


def _derive(inputs: _RunInputs, weight: float, threshold: float) -> _Derived:
    effective = heating_model.effective_temperatures(inputs.means, weight)
    baseload, _ = heating_model.baseload_and_away_days(inputs.gas, effective, threshold)
    return _Derived(effective, baseload)


def _window_start(as_of: date) -> date:
    return as_of - timedelta(days=heating_model.FIT_WINDOW_DAYS - 1)


def _unusable_record(
    fit: HeatingFit, inputs: _RunInputs, now: datetime
) -> HeatingModelRecord:
    quality = fit.quality
    return HeatingModelRecord(
        fitted_at=now,
        window_start=_window_start(inputs.as_of),
        window_end=inputs.as_of,
        usable=False,
        unusable_reason=fit.reason.value if fit.reason else None,
        days_used=quality.days_used if quality else None,
        threshold=fit.threshold,
        slope=fit.slope,
        weight=fit.weight,
        r_squared=quality.r_squared if quality else None,
        baseload=None,
        baseload_measured_days=None,
        baseload_interpolated_days=None,
        baseload_held_days=None,
    )


def _baseload_kind_count(
    inputs: _RunInputs, derived: _Derived, start: date, kind: BaselineKind
) -> int:
    return sum(
        1
        for offset in range((inputs.as_of - start).days + 1)
        if (point := derived.baseload.get(start + timedelta(days=offset)))
        and point.kind is kind
    )


def _usable_record(
    inputs: _RunInputs, fit: HeatingFit, now: datetime
) -> HeatingModelRecord:
    quality = fit.quality
    threshold = _require(fit.threshold, "threshold")
    derived = _derive(inputs, _require(fit.weight, "weight"), threshold)
    if quality is None or inputs.as_of not in derived.baseload:
        raise ValueError("a usable fit has no quality or baseload")
    start = _window_start(inputs.as_of)
    return HeatingModelRecord(
        fitted_at=now,
        window_start=start,
        window_end=inputs.as_of,
        usable=True,
        unusable_reason=None,
        days_used=quality.days_used,
        threshold=threshold,
        slope=fit.slope,
        weight=fit.weight,
        r_squared=quality.r_squared,
        baseload=derived.baseload[inputs.as_of].kwh,
        baseload_measured_days=_baseload_kind_count(
            inputs, derived, start, BaselineKind.MEASURED
        ),
        baseload_interpolated_days=_baseload_kind_count(
            inputs, derived, start, BaselineKind.INTERPOLATED
        ),
        baseload_held_days=_baseload_kind_count(
            inputs, derived, start, BaselineKind.HELD
        ),
    )


def _forecast_rows(
    mariadb: MariaDBClient, inputs: _RunInputs, derived: _Derived, params: _Params
) -> list[HeatingForecastRecord]:
    # From yesterday: when yesterday's observed mean is missing, its forecast
    # stands in for it.
    forecast_means = mariadb.read_weather_forecast_mean_temps(
        inputs.today - timedelta(days=1),
        inputs.today + timedelta(days=FORECAST_DAYS - 1),
    )
    model = heating_forecast.ForecastModel(
        params.threshold,
        params.slope,
        params.weight,
        derived.baseload[max(derived.baseload)].kwh,
    )
    return [
        HeatingForecastRecord(
            day.date, day.forecast_mean, day.effective_temperature, day.expected_gas
        )
        for day in heating_forecast.project_expected_gas(
            forecast_means,
            inputs.means,
            heating_forecast.ForecastWindow(inputs.today, FORECAST_DAYS),
            model,
        )
    ]


def _write_forecast(
    mariadb: MariaDBClient,
    inputs: _RunInputs,
    stored: StoredHeatingModel,
    now: datetime,
) -> bool | None:
    """Rewrites the forecast from the stored model and locks today's row;
    whether today had a row to lock, or None when no baseload can be
    measured."""
    model_id = stored.id
    params = _Params.from_record(stored.model)
    derived = _derive(inputs, params.weight, params.threshold)
    if not derived.baseload:
        logger.warning(
            f"Heating model refresh: no baseload can be measured for model "
            f"{model_id}; the forecast table is emptied."
        )
        mariadb.clear_heating_forecast_days()
        return None
    forecast = _forecast_rows(mariadb, inputs, derived, params)
    if not forecast:
        # A forecast from days ago is worse than none, so the table is emptied.
        logger.warning(
            f"Heating model refresh: no usable weather forecast for model "
            f"{model_id}; the forecast table is emptied."
        )
    mariadb.replace_heating_forecast_days(model_id, forecast, now)
    today = next((row for row in forecast if row.date == inputs.today), None)
    if today is not None:
        mariadb.lock_heating_forecast_day(model_id, today, now)
    elif forecast:
        logger.warning(
            f"Heating model refresh: the forecast for model {model_id} has no "
            f"row for {inputs.today}; today is not locked yet."
        )
    return today is not None


def _is_stale(latest: StoredHeatingModel | None, now: datetime) -> bool:
    """Whether the latest fit is REFIT_AFTER_DAYS or more local days old. Whole
    local days, not elapsed time: a run a few seconds earlier than last week's
    must not slip the refit to the next day."""
    if latest is None:
        return True
    age = local_day.to_local_date(now) - local_day.to_local_date(latest.model.fitted_at)
    return age >= timedelta(days=REFIT_AFTER_DAYS)


class HeatingModelJob:
    _mariadb: MariaDBClient

    def __init__(self, mariadb: MariaDBClient) -> None:
        self._mariadb = mariadb

    def refresh(self, now: datetime | None = None) -> bool:
        """Refit when the latest fit is REFIT_AFTER_DAYS or more local days old,
        or when no usable model exists yet, then rewrite the forecast with the
        newest usable model. A refit that comes out unusable is recorded, and
        that run uses the previous usable model.

        False when the forecast has no row for today, so today is not locked
        and a later run that day may lock it once the weather forecast arrives;
        True otherwise, including when a retry today could not help."""
        if now is None:
            now = datetime.now(UTC)
        inputs = _load_inputs(self._mariadb, local_day.to_local_date(now))
        if inputs is None:
            logger.info(
                "Heating model refresh: no usable gas days; the forecast table "
                "is emptied and nothing else written."
            )
            self._mariadb.clear_heating_forecast_days()
            return True
        usable = self._mariadb.read_latest_usable_heating_model()
        latest = self._mariadb.read_latest_heating_model()
        refit = usable is None or _is_stale(latest, now)
        refitted = self._refit(inputs, now) if refit else None
        stored = refitted or usable
        if stored is None:
            logger.info("Heating model refresh: no usable model yet; nothing written.")
            return True
        locked_today = _write_forecast(self._mariadb, inputs, stored, now)
        if locked_today is None:
            return True
        logger.info(
            f"Heating model refresh: {'refitted' if refitted else 'kept'} "
            f"model {stored.id}."
        )
        return locked_today

    def _refit(self, inputs: _RunInputs, now: datetime) -> StoredHeatingModel | None:
        fit = heating_model.fit_heating_model(
            inputs.summaries, inputs.means, inputs.as_of
        )
        if not fit.usable:
            self._mariadb.write_heating_model(_unusable_record(fit, inputs, now))
            logger.info(
                f"Heating model refresh: unusable fit "
                f"({fit.reason.value if fit.reason else 'no reason'}); "
                "keeping the previous usable model, if any."
            )
            return None
        record = _usable_record(inputs, fit, now)
        return StoredHeatingModel(self._mariadb.write_heating_model(record), record)

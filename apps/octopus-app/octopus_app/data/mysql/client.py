import logging.config
import math
from dataclasses import dataclass, fields
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from logging import Logger, getLogger
from typing import TYPE_CHECKING, Any

from sqlalchemy import (
    JSON,
    Boolean,
    Column,
    Date,
    DateTime,
    Float,
    Integer,
    MetaData,
    String,
    Table,
    and_,
    bindparam,
    func,
    or_,
    update,
)
from sqlalchemy.exc import OperationalError, ProgrammingError

from common import local_day
from common.config import MariaDBSettings
from common.exceptions import MariaDBError
from common.mariadb.client import MariaDBClientBase
from octopus_app.common.logging import APP_LOGGER_NAME, config
from octopus_app.data.model import (
    ComfortDayRecord,
    Consumption,
    ConsumptionSummary,
    CostForecast,
    DailyCostSummary,
    Energy,
    HeatingForecastRecord,
    HeatingIntervalRecord,
    HeatingModelRecord,
    HourlyWeather,
    RoomForecastIntervalRecord,
    RoomForecastSlotRecord,
    StoredHeatingModel,
    StoredThermalModel,
    ThermalModelRecord,
    as_energy_char,
    energy_from_char,
)
from octopus_app.data.mysql import model
from octopus_app.data.mysql.model import SQLBase
from octopus_app.data.octopus.model import (
    AgileForecastReading,
    Agreement,
    Meter,
    Product,
    Rate,
)
from octopus_app.data.thermostat_poll import ThermostatPoll

if TYPE_CHECKING:
    from _typeshed import DataclassInstance

SUMMARIZATION_WINDOW_DAYS = 14

logging.config.dictConfig(config)
logger: Logger = getLogger(APP_LOGGER_NAME)

# weather_observation/weather_forecast are owned by hive-app, but
# live in the same shared `octopus` MariaDB schema this client already connects
# to. They're declared here as plain Core Table objects against a SEPARATE,
# unregistered MetaData() instance -- never as ORM classes added to
# mysql/model.py's SQLBase -- so octopus-app's own Schema Sync create_all
# never mistakenly claims ownership of tables hive-app owns (which would risk
# drift/ordering races between the two apps' migrations). Column shapes
# mirror apps/hive-app/hive_app/data/mysql/model.py exactly; kept in sync by
# hand since importing the hive_app package from octopus_app would be a
# cross-app dependency this design deliberately avoids.
weather_metadata = MetaData()

weather_observation_table = Table(
    "weather_observation",
    weather_metadata,
    Column("id", Integer, primary_key=True),
    Column("source", String(20)),
    Column("location", String(20), nullable=False),
    Column("observed_at", DateTime, nullable=False),
    Column("temp", Float),
    Column("humidity", Float),
    Column("pressure", Float),
    Column("wind_speed", Float),
    Column("precipitation", Float),
    Column("shortwave_radiation", Float),
    Column("cloud_cover", Float),
    Column("sunshine_duration", Float),
    schema="octopus",
)

weather_forecast_table = Table(
    "weather_forecast",
    weather_metadata,
    Column("id", String(50), primary_key=True),
    Column("source", String(20)),
    Column("target_date", Date, nullable=False),
    Column("max_temp", Float),
    Column("mean_temp", Float),
    Column("fetched_at", DateTime, nullable=False),
    schema="octopus",
)

# hive-app's heating_status, read the same way (see the comment above).
heating_status_table = Table(
    "heating_status",
    weather_metadata,
    Column("id", Integer, primary_key=True),
    Column("polled_at", DateTime, nullable=False),
    Column("current_temp", Float),
    Column("target_temp", Float),
    Column("mode", String(20)),
    Column("state", String(20)),
    Column("boost_active", Boolean),
    Column("boost_ends_at", DateTime),
    Column("schedule", JSON),
    Column("working", Boolean),
    Column("online", Boolean),
    schema="octopus",
)

# hive-app's presence_period, read the same way (see the comment above).
presence_period_table = Table(
    "presence_period",
    weather_metadata,
    Column("id", Integer, primary_key=True),
    Column("state", String(20), nullable=False),
    Column("started_at", DateTime, nullable=False),
    Column("ended_at", DateTime, nullable=True),
    Column("phones_seen", Integer, nullable=False),
    schema="octopus",
)

# hive-app's weather_forecast_hour and heating_schedule, read the same way.
weather_forecast_hour_table = Table(
    "weather_forecast_hour",
    weather_metadata,
    Column("id", Integer, primary_key=True),
    Column("source", String(20)),
    Column("location", String(20), nullable=False),
    Column("forecast_at", DateTime, nullable=False),
    Column("temp", Float),
    Column("shortwave_radiation", Float),
    Column("fetched_at", DateTime, nullable=False),
    schema="octopus",
)

heating_schedule_table = Table(
    "heating_schedule",
    weather_metadata,
    Column("id", Integer, primary_key=True),
    Column("captured_at", DateTime, nullable=False),
    Column("schedule", JSON, nullable=False),
    schema="octopus",
)


# hive-app's source value for live hourly observations (archive rows carry
# 'open-meteo-archive'); a live reading wins over an archive one for an hour.
LIVE_WEATHER_SOURCE = "open-meteo"


def _is_missing_table_error(error: Exception) -> bool:
    # hive-app owns weather_observation/weather_forecast and creates them
    # via its own Schema Sync -- if hive-app has never run, these tables
    # simply don't exist yet in the shared database (the documented
    # "hive-app hasn't run yet" scenario).
    # MariaDB/PyMySQL raises ProgrammingError with error code 1146 ("table
    # doesn't exist"); SQLite (this app's test fixture) raises
    # OperationalError with a "no such table" message instead -- both are
    # the same logical condition under different backends, so both are
    # checked here rather than assuming one shape. Callers treat this the
    # same as the table existing but having no rows for the query -- an
    # empty result, not a database fault -- and fall back to the
    # flat-average projection method.
    orig = getattr(error, "orig", None)
    if "no such table" in str(orig or error).lower():
        return True
    code = next(iter(getattr(orig, "args", None) or ()), None)
    return code == 1146


def _finite_or_none(value: float | None) -> float | None:
    return value if value is not None and math.isfinite(value) else None


def _live_over_archive(rows: list[Any]) -> dict[datetime, Any]:
    """One observation per hour stamp (aware UTC): the live reading when there is
    one, else the archive's. temp is external, cross-app input, so a row whose
    temp is NULL, NaN or infinite counts as "no reading"."""
    live: dict[datetime, Any] = {}
    archive: dict[datetime, Any] = {}
    for row in rows:
        if _finite_or_none(row.temp) is None:
            continue
        stamp = row.observed_at.replace(tzinfo=UTC)  # the DB returns naive UTC
        (live if row.source == LIVE_WEATHER_SOURCE else archive)[stamp] = row
    return archive | live


@dataclass
class _DailyAccumulator:
    total_kwh: Decimal = Decimal(0)
    variable_cost: Decimal = Decimal(0)
    standing_charge: Decimal = Decimal(0)
    midday_standing_charge: Decimal | None = None
    row_count: int = 0

    @property
    def day_standing_charge(self) -> Decimal:
        # The charge in force at local midday, the convention already used for
        # estimated gap days; the largest charge seen only when no half-hour
        # starts at midday (a short day, or a day with a gap there).
        if self.midday_standing_charge is not None:
            return self.midday_standing_charge
        return self.standing_charge


def _starts_at_local_midday(period_from: datetime, day: date) -> bool:
    # Wall-clock 12:00, which exists on every day including both clock-change
    # days (an elapsed 12 hours after midnight does not).
    if period_from.tzinfo is None:
        period_from = period_from.replace(tzinfo=UTC)
    local = period_from.astimezone(local_day.get_local_timezone())
    return local.date() == day and local.time() == time(12, 0)


def _energy_scoped_id(energy_char: str, dt: datetime) -> str:
    return energy_char + dt.strftime("%Y%m%d%H%M%S")


def _rate_scoped_id(product_code: str, region: str, valid_from: datetime) -> str:
    return f"{product_code}_{region}_{valid_from.strftime('%Y%m%d%H%M')}"


def _forecast_scoped_id(region: str, period_from: datetime) -> str:
    return f"{region}_{period_from.strftime('%Y%m%d%H%M')}"


def _values_of(record: "DataclassInstance") -> dict[str, Any]:
    """A dataclass record's fields by name, for building its table row."""
    return {f.name: getattr(record, f.name) for f in fields(record)}


def _record_of[R: "DataclassInstance"](
    record_type: type[R], row: object, **overrides: Any
) -> R:
    """A dataclass record built from the same-named columns of an ORM row."""
    values = {f.name: getattr(row, f.name) for f in fields(record_type)}
    return record_type(**(values | overrides))


class MariaDBClient(MariaDBClientBase):  # pylint: disable=too-many-public-methods
    def __init__(self, settings: MariaDBSettings) -> None:
        super().__init__(settings, declarative_base=SQLBase, logger=logger)

    def write_consumption(self, meter: Meter, consumption: list[Consumption]) -> None:
        energy_char = as_energy_char(meter.energy)
        records = [
            model.consumption(
                id=_energy_scoped_id(energy_char, point.start),
                energy=energy_char,
                period_from=point.start,
                period_to=point.end,
                raw_value=point.raw,
                unit=point.unit.name,
                est_kwh=point.est_kwh,
            )
            for point in consumption
        ]
        self._write_all(records, "Consumption data")

    def write_agreement(self, meter: Meter, agreements: list[Agreement]) -> None:
        energy_char = as_energy_char(meter.energy)
        records = [
            model.agreement(
                id=_energy_scoped_id(energy_char, agreement.valid_from),
                energy=energy_char,
                product_code=agreement.product_code,
                tariff_code=agreement.tariff_code,
                valid_from=agreement.valid_from,
                valid_to=agreement.valid_to,
            )
            for agreement in agreements
        ]
        self._write_all(records, "Agreement data")

    def write_product(self, product: Product) -> None:
        record = model.product(
            product_code=product.product_code,
            display_name=product.display_name,
            direction=product.direction.value,
        )
        self._write_all([record], "Product data")

    def write_product_rate(
        self, product_code: str, region: str, rates: list[Rate]
    ) -> None:
        records = [
            model.product_rate(
                id=_rate_scoped_id(product_code, region, rate.valid_from),
                product_code=product_code,
                region=region,
                valid_from=rate.valid_from,
                valid_to=rate.valid_to,
                unit_rate=rate.unit_rate,
                standing_charge=rate.standing_charge,
            )
            for rate in rates
        ]
        self._write_all(records, "Product rate data")

    def write_agile_forecast(
        self,
        region: str,
        readings: list[AgileForecastReading],
        fetched_at: datetime,
    ) -> None:
        records = [
            model.agile_forecast(
                id=_forecast_scoped_id(region, reading.period_from),
                region=region,
                period_from=reading.period_from,
                period_to=reading.period_to,
                forecast_unit_rate=reading.unit_rate,
                fetched_at=fetched_at,
            )
            for reading in readings
        ]
        self._write_all(records, "Agile forecast data")

    def write_tariff_projection(
        self,
        product_code: str,
        region: str,
        slots: list[tuple[datetime, Decimal]],
        projected_at: datetime,
    ) -> None:
        # Replaces every row: the projection is only ever for the product in
        # force, so an empty list empties the table.
        self._replace_all_rows(
            model.tariff_projection,
            [
                model.tariff_projection(
                    id=_rate_scoped_id(product_code, region, slot_start),
                    product_code=product_code,
                    region=region,
                    period_from=slot_start,
                    period_to=slot_start + timedelta(minutes=30),
                    unit_rate=unit_rate,
                    projected_at=projected_at,
                )
                for slot_start, unit_rate in slots
            ],
            "tariff projection",
        )

    def write_cost_forecast(self, forecast: CostForecast) -> None:
        record = model.cost_forecast(
            billing_period_start=forecast.billing_period_start,
            billing_period_end=forecast.billing_period_end,
            actual_cost_to_date=forecast.actual_cost_to_date,
            projected_total_cost=forecast.projected_total_cost,
            computed_at=forecast.computed_at,
            energy=as_energy_char(forecast.energy),
            rates_estimated=forecast.rates_estimated,
            estimated_days=forecast.estimated_days,
        )
        self._write_all([record], "Cost forecast data")

    def write_heating_model(self, record: HeatingModelRecord) -> int:
        # Stored as naive UTC, like every other DATETIME here.
        row = model.heating_model(
            **_values_of(record)
            | {"fitted_at": record.fitted_at.astimezone(UTC).replace(tzinfo=None)}
        )
        try:
            with self.session_write_scope() as session:
                session.add(row)
                session.flush()
                return int(row.id)
        except Exception as e:
            logger.error(f"Failed to write heating model: {e}")
            raise MariaDBError(e) from e

    def read_latest_heating_model(self) -> StoredHeatingModel | None:
        return self._read_newest_heating_model()

    def read_latest_usable_heating_model(self) -> StoredHeatingModel | None:
        return self._read_newest_heating_model(usable_only=True)

    def _read_newest_heating_model(
        self, usable_only: bool = False
    ) -> StoredHeatingModel | None:
        hm = model.heating_model
        with self.session_read_scope() as session:
            query = session.query(hm)
            if usable_only:
                query = query.filter(hm.usable.is_(True))
            row = query.order_by(hm.fitted_at.desc(), hm.id.desc()).first()
            if row is None:
                return None
            return StoredHeatingModel(
                id=row.id,
                model=_record_of(
                    HeatingModelRecord,
                    row,
                    fitted_at=row.fitted_at.replace(tzinfo=UTC),
                ),
            )

    def write_thermal_model(self, record: ThermalModelRecord) -> int:
        # Stored as naive UTC, like every other DATETIME here.
        row = model.thermal_model(
            **_values_of(record)
            | {"fitted_at": record.fitted_at.astimezone(UTC).replace(tzinfo=None)}
        )
        try:
            with self.session_write_scope() as session:
                session.add(row)
                session.flush()
                return int(row.id)
        except Exception as e:
            logger.error(f"Failed to write thermal model: {e}")
            raise MariaDBError(e) from e

    def read_latest_thermal_model(self) -> StoredThermalModel | None:
        tm = model.thermal_model
        with self.session_read_scope() as session:
            row = session.query(tm).order_by(tm.fitted_at.desc(), tm.id.desc()).first()
            if row is None:
                return None
            return StoredThermalModel(
                id=row.id,
                model=_record_of(
                    ThermalModelRecord,
                    row,
                    fitted_at=row.fitted_at.replace(tzinfo=UTC),
                ),
            )

    def read_latest_warm_up_delay(self) -> int | None:
        """The Warm-Up Delay, in minutes, of the newest fit that learned one or
        carried one; None when none has."""
        tm = model.thermal_model
        with self.session_read_scope() as session:
            row = (
                session.query(tm.warm_up_delay_minutes)
                .filter(tm.warm_up_delay_source.in_(("learned", "carried")))
                .order_by(tm.fitted_at.desc(), tm.id.desc())
                .first()
            )
        return None if row is None or row[0] is None else int(row[0])

    def _replace_all_rows(
        self, table: type[SQLBase], rows: list[SQLBase], description: str
    ) -> None:
        # One transaction: a failure leaves the previous rows in place.
        try:
            with self.session_write_scope() as session:
                session.query(table).delete(synchronize_session=False)
                session.add_all(rows)
        except Exception as e:
            logger.error(f"Failed to replace {description}: {e}")
            raise MariaDBError(e) from e

    def replace_heating_forecast_days(
        self, model_id: int, rows: list[HeatingForecastRecord], computed_at: datetime
    ) -> None:
        stamp = computed_at.astimezone(UTC).replace(tzinfo=None)
        self._replace_all_rows(
            model.heating_forecast_day,
            [
                model.heating_forecast_day(
                    model_id=model_id, computed_at=stamp, **_values_of(row)
                )
                for row in rows
            ],
            "heating forecast days",
        )

    def clear_heating_forecast_days(self) -> None:
        """Empties the forecast table: a forecast from days ago is worse than none."""
        self._replace_all_rows(model.heating_forecast_day, [], "heating forecast days")

    def read_heating_forecast_days(self) -> list[tuple[int, HeatingForecastRecord]]:
        hf = model.heating_forecast_day
        with self.session_read_scope() as session:
            return [
                (row.model_id, _record_of(HeatingForecastRecord, row))
                for row in session.query(hf).order_by(hf.date).all()
            ]

    def read_current_product_rate(
        self, product_code: str, region: str, as_of: datetime
    ) -> Rate | None:
        pr = model.product_rate
        with self.session_read_scope() as session:
            row = (
                session.query(pr)
                .filter(
                    pr.product_code == product_code,
                    pr.region == region,
                    pr.valid_from <= as_of,
                    or_(pr.valid_to.is_(None), as_of < pr.valid_to),
                )
                # Explicit ordering, not bare .first(): if overlapping rows
                # ever matched (bad upstream data), .first() with no ORDER
                # BY is nondeterministic. Most-recently-started wins, same
                # "ORDER BY valid_from DESC LIMIT 1" convention already used
                # for current-rate lookups in data/grafana/mariadb/electricity-queries.md.
                .order_by(pr.valid_from.desc())
                .first()
            )
        if row is None:
            return None
        return Rate(
            valid_from=row.valid_from,
            valid_to=row.valid_to,
            unit_rate=row.unit_rate,
            standing_charge=row.standing_charge,
        )

    def read_product_rates_for_local_day(
        self, product_code: str, region: str, day: date
    ) -> list[Rate]:
        # Every product_rate row overlapping the local day -- one row for a
        # standard/fixed tariff (a single rate typically spans the whole
        # agreement), up to ~48 for Agile (one row per half-hour slot). Used
        # to price an estimated gap-filled day at the rate(s) actually
        # published for that specific day, rather than a single instant.
        day_start = local_day.start_of_local_day(day)
        day_end = local_day.start_of_local_day(day + timedelta(days=1))
        pr = model.product_rate
        with self.session_read_scope() as session:
            rows = (
                session.query(pr)
                .filter(
                    pr.product_code == product_code,
                    pr.region == region,
                    pr.valid_from < day_end,
                    or_(pr.valid_to.is_(None), pr.valid_to > day_start),
                )
                .order_by(pr.valid_from)
                .all()
            )
        # DATETIME columns come back tz-naive regardless of backend -- every
        # value stored here is UTC by convention (see read_agile_forecast),
        # reattached here so callers can compare directly against
        # local_day's tz-aware day_start/day_end boundaries.
        return [
            Rate(
                valid_from=row.valid_from.replace(tzinfo=UTC),
                valid_to=row.valid_to.replace(tzinfo=UTC) if row.valid_to else None,
                unit_rate=row.unit_rate,
                standing_charge=row.standing_charge,
            )
            for row in rows
        ]

    def read_agile_forecast(
        self, region: str, as_of: datetime
    ) -> list[AgileForecastReading]:
        af = model.agile_forecast
        with self.session_read_scope() as session:
            rows = (
                session.query(af)
                .filter(af.region == region, af.period_from >= as_of)
                .order_by(af.period_from)
                .all()
            )
        # DATETIME columns come back tz-naive regardless of backend -- every
        # value stored here is UTC by convention (matching local_day's own
        # naive-to-UTC normalization), so it's reattached here rather than
        # left for callers to guess. Without this, the tz-aware `as_of`
        # comparison in _project_agile_variable_cost would raise comparing
        # naive to aware.
        return [
            AgileForecastReading(
                period_from=row.period_from.replace(tzinfo=UTC),
                period_to=row.period_to.replace(tzinfo=UTC),
                unit_rate=row.forecast_unit_rate,
            )
            for row in rows
        ]

    def read_elapsed_billing_period_costs(
        self, period_from: datetime, period_to: datetime, region: str, energy: Energy
    ) -> list[DailyCostSummary]:
        # Joins each half-hourly consumption row to whichever agreement and
        # product_rate actually applied at that moment (not just the
        # current one), so a mid-period rate change is naturally reflected
        # day-by-day. A day with zero consumption rows produces no row here
        # at all -- it's the caller's responsibility to fill that gap, since
        # there's no consumption row to join a standing charge through.
        c = model.consumption
        a = model.agreement
        pr = model.product_rate

        with self.session_read_scope() as session:
            rows = (
                session.query(
                    c.period_from,
                    c.est_kwh.label("est_kwh"),
                    pr.unit_rate.label("unit_rate"),
                    pr.standing_charge.label("standing_charge"),
                )
                .join(
                    a,
                    and_(
                        a.energy == c.energy,
                        c.period_from >= a.valid_from,
                        or_(a.valid_to.is_(None), c.period_from < a.valid_to),
                    ),
                )
                .join(
                    pr,
                    and_(
                        pr.product_code == a.product_code,
                        pr.region == region,
                        c.period_from >= pr.valid_from,
                        or_(pr.valid_to.is_(None), c.period_from < pr.valid_to),
                    ),
                )
                .filter(
                    c.energy == as_energy_char(energy),
                    c.period_from >= period_from,
                    c.period_from < period_to,
                )
                .all()
            )

        # Grouped in Python by local calendar day, not the raw
        # UTC date -- Octopus's own daily reporting (and the "day" a UK user
        # means by "cost for 26 July") is local time. See ADR-0010 for why
        # this is Python/zoneinfo-based rather than SQL CONVERT_TZ.
        daily: dict[date, _DailyAccumulator] = {}
        for row in rows:
            day = local_day.to_local_date(row.period_from)
            bucket = daily.setdefault(day, _DailyAccumulator())
            bucket.total_kwh += row.est_kwh
            bucket.variable_cost += row.est_kwh * row.unit_rate
            bucket.standing_charge = max(bucket.standing_charge, row.standing_charge)
            if _starts_at_local_midday(row.period_from, day):
                bucket.midday_standing_charge = row.standing_charge
            bucket.row_count += 1

        # Octopus's consumption API has a real settlement lag -- a day can
        # still be missing rows more than 24 hours after it ends. A
        # strictly-past day must have all of that local day's expected
        # half-hourly rows (48 normally, 46/50 on a UK clock-change date) to
        # be treated as final; the current/most-recent day (period_to's
        # local date) is exempt since it's expected to be partial by
        # definition ("cost so far"). An incomplete past day drops out
        # entirely here, same as a day with zero consumption rows already
        # does, and is picked up by the caller's gap-fill.
        today = local_day.to_local_date(period_to)
        return [
            DailyCostSummary(
                date=day,
                total_kwh=bucket.total_kwh,
                day_cost_gbp=(bucket.variable_cost + bucket.day_standing_charge) / 100,
            )
            for day, bucket in daily.items()
            if day == today
            or bucket.row_count == local_day.expected_half_hour_count(day)
        ]

    def read_half_hourly_consumption(
        self, energy: Energy, period_from: datetime, period_to: datetime
    ) -> list[tuple[datetime, Decimal]]:
        c = model.consumption
        with self.session_read_scope() as session:
            rows = (
                session.query(c.period_from, c.est_kwh)
                .filter(
                    c.energy == as_energy_char(energy),
                    c.period_from >= period_from,
                    c.period_from < period_to,
                )
                .all()
            )
        # DATETIME columns come back tz-naive; every value stored is UTC.
        return [(row.period_from.replace(tzinfo=UTC), row.est_kwh) for row in rows]

    def read_daily_consumption_summary(
        self, energy: Energy, start_date: date, end_date: date
    ) -> list[ConsumptionSummary]:
        # Inclusive [start_date, end_date] range read straight from the
        # already-summarized daily_consumption_summary table -- unlike
        # read_elapsed_billing_period_costs (which derives daily totals from
        # raw half-hourly consumption rows). Callers pass either a trailing
        # window (the cost forecast's bootstrap) or the whole history (the
        # heating model job); summaries are never pruned.
        dcs = model.daily_consumption_summary
        with self.session_read_scope() as session:
            rows = (
                session.query(dcs)
                .filter(
                    dcs.energy == as_energy_char(energy),
                    dcs.date >= start_date,
                    dcs.date <= end_date,
                )
                .all()
            )
        return [
            ConsumptionSummary(
                energy=energy,
                date=row.date,
                total_kwh=row.total_kwh,
                half_hour_count=row.half_hour_count,
            )
            for row in rows
        ]

    def read_complete_day_mean_temperatures(
        self, start_date: date, end_date: date
    ) -> dict[date, float]:
        # Mean of a local day's hourly temperatures, only for days whose every
        # hour is present -- a partial day is absent, never a skewed mean. A
        # stamp H holds the hour ending at H (ADR-0029), so a day's hours are
        # exactly local_day.hour_end_stamps(day): 23, 24 or 25 of them.
        # weather_observation is hive-app's table, read cross-app (see the
        # module-level comment on weather_observation_table).
        # Only days inside [start_date, end_date] are returned. An effective
        # temperature also needs the previous day's mean, so a caller wanting
        # one for start_date should ask from the day before.
        wo = weather_observation_table
        rows = self._read_current_location_weather(
            [wo.c.temp],
            local_day.hour_end_stamps(start_date)[0],
            local_day.hour_end_stamps(end_date)[-1],
        )
        by_hour = _live_over_archive(rows)

        means: dict[date, float] = {}
        for offset in range((end_date - start_date).days + 1):
            day = start_date + timedelta(days=offset)
            stamps = local_day.hour_end_stamps(day)
            if all(stamp in by_hour for stamp in stamps):
                means[day] = sum(by_hour[stamp].temp for stamp in stamps) / len(stamps)
        return means

    def read_hourly_weather(
        self, start: datetime, end: datetime
    ) -> dict[datetime, HourlyWeather]:
        """The outdoor temperature and radiation (W/m2) of each hour stamp in
        [start, end] (naive UTC) for the current location. A stamp without a
        usable temperature is absent; its radiation may be None."""
        wo = weather_observation_table
        rows = self._read_current_location_weather(
            [wo.c.temp, wo.c.shortwave_radiation], start, end
        )
        return {
            stamp.replace(tzinfo=None): HourlyWeather(
                temp=row.temp, radiation=_finite_or_none(row.shortwave_radiation)
            )
            for stamp, row in _live_over_archive(rows).items()
        }

    def _read_current_location_weather(
        self, columns: list[Any], window_start: datetime, window_end: datetime
    ) -> list[Any]:
        """The source, stamp and columns of the current location's observations
        with a stamp in [window_start, window_end]; a missing table reads as no
        rows."""
        wo = weather_observation_table
        try:
            with self.session_read_scope() as session:
                # The current location is the one on the newest observation;
                # rows stored under an earlier location are not this home's.
                # Two locations can share the newest stamp (both polled in the
                # hour an override changed), so break the tie by key to make
                # the choice deterministic rather than whichever row comes first.
                newest = (
                    session.query(wo.c.location)
                    .order_by(wo.c.observed_at.desc(), wo.c.location.desc())
                    .first()
                )
                if newest is None:
                    return []
                return (
                    session.query(wo.c.source, wo.c.observed_at, *columns)
                    .filter(
                        wo.c.location == newest.location,
                        wo.c.observed_at >= window_start,
                        wo.c.observed_at <= window_end,
                    )
                    .all()
                )
        except (OperationalError, ProgrammingError) as error:
            if not _is_missing_table_error(error):
                raise
            return []

    def _read_heating_status(self, *columns: Any, where: tuple[Any, ...]) -> list[Any]:
        """Rows of hive-app's heating_status, oldest first. It is hive-app's
        table, so a missing one reads as no rows."""
        try:
            with self.session_read_scope() as session:
                return (
                    session.query(*columns)
                    .filter(*where)
                    .order_by(heating_status_table.c.polled_at)
                    .all()
                )
        except (OperationalError, ProgrammingError) as error:
            if not _is_missing_table_error(error):
                raise
            return []

    def read_heating_polls(
        self, start: datetime, end: datetime
    ) -> list[tuple[datetime, str | None, bool | None]]:
        """Thermostat polls in [start, end) (naive UTC), oldest first."""
        hs = heating_status_table
        rows = self._read_heating_status(
            hs.c.polled_at,
            hs.c.state,
            hs.c.boost_active,
            where=(hs.c.polled_at >= start, hs.c.polled_at < end),
        )
        return [(row.polled_at, row.state, row.boost_active) for row in rows]

    def read_thermostat_polls(
        self, start: datetime, end: datetime
    ) -> list[tuple[datetime, float | None, str | None, bool | None]]:
        """The (time, room temperature, state, boost) of the thermostat polls in
        [start, end) (naive UTC), oldest first."""
        hs = heating_status_table
        rows = self._read_heating_status(
            hs.c.polled_at,
            hs.c.current_temp,
            hs.c.state,
            hs.c.boost_active,
            where=(hs.c.polled_at >= start, hs.c.polled_at < end),
        )
        return [
            (row.polled_at, row.current_temp, row.state, row.boost_active)
            for row in rows
        ]

    def read_comfort_polls(
        self, start: datetime, end: datetime
    ) -> list[ThermostatPoll]:
        """The thermostat polls in [start, end) (naive UTC), oldest first, with
        the target, state and boost the comfort job judges them by."""
        hs = heating_status_table
        rows = self._read_heating_status(
            hs.c.polled_at,
            hs.c.current_temp,
            hs.c.target_temp,
            hs.c.mode,
            hs.c.state,
            hs.c.boost_active,
            hs.c.online,
            where=(hs.c.polled_at >= start, hs.c.polled_at < end),
        )
        return [
            ThermostatPoll(
                polled_at=row.polled_at,
                current_temp=row.current_temp,
                target_temp=row.target_temp,
                mode=row.mode,
                state=row.state,
                boost_active=row.boost_active,
                online=row.online,
            )
            for row in rows
        ]

    def read_no_one_home_periods(
        self, start: datetime, end: datetime
    ) -> list[tuple[datetime, datetime | None]]:
        """The (started_at, ended_at) of hive-app's no_one_home Presence Periods
        overlapping [start, end) (naive UTC), oldest first; ended_at is None while
        the period is open. A missing table reads as no periods."""
        pp = presence_period_table
        try:
            with self.session_read_scope() as session:
                rows = (
                    session.query(pp.c.started_at, pp.c.ended_at)
                    .filter(
                        pp.c.state == "no_one_home",
                        pp.c.started_at < end,
                        or_(pp.c.ended_at.is_(None), pp.c.ended_at > start),
                    )
                    .order_by(pp.c.started_at)
                    .all()
                )
                return [(row.started_at, row.ended_at) for row in rows]
        except (OperationalError, ProgrammingError) as error:
            if not _is_missing_table_error(error):
                raise
            return []

    def read_first_heating_poll(self) -> datetime | None:
        """The earliest thermostat poll (naive UTC), or None when there is none or
        hive-app's table is missing."""
        hs = heating_status_table
        try:
            with self.session_read_scope() as session:
                return session.query(func.min(hs.c.polled_at)).scalar()
        except (OperationalError, ProgrammingError) as error:
            if not _is_missing_table_error(error):
                raise
            return None

    def read_latest_heating_interval_end(self) -> datetime | None:
        """The end (naive UTC) of the newest stored heating_interval, if any."""
        with self.session_read_scope() as session:
            row = (
                session.query(model.heating_interval.ends_at)
                .order_by(model.heating_interval.starts_at.desc())
                .first()
            )
        return None if row is None else row[0]

    def read_gas_unit_rate(self, region: str, as_of: datetime) -> float | None:
        """Pence per kWh of the gas rate on the agreement in force at as_of."""
        ag = model.agreement
        pr = model.product_rate
        with self.session_read_scope() as session:
            row = (
                session.query(pr.unit_rate)
                .join(ag, ag.product_code == pr.product_code)
                .filter(
                    ag.energy == "G",
                    ag.valid_from <= as_of,
                    or_(ag.valid_to.is_(None), as_of < ag.valid_to),
                    pr.region == region,
                    pr.valid_from <= as_of,
                    or_(pr.valid_to.is_(None), as_of < pr.valid_to),
                )
                .order_by(pr.valid_from.desc())
                .first()
            )
        return None if row is None else float(row.unit_rate)

    def read_heating_intervals(
        self, start: datetime, end: datetime
    ) -> list[HeatingIntervalRecord]:
        """The stored heating_interval rows starting in [start, end) (naive UTC)."""
        hi = model.heating_interval
        with self.session_read_scope() as session:
            rows = (
                session.query(hi)
                .filter(hi.starts_at >= start, hi.starts_at < end)
                .order_by(hi.starts_at)
                .all()
            )
            return [_record_of(HeatingIntervalRecord, row) for row in rows]

    def replace_heating_intervals(
        self, start: datetime, end: datetime, rows: list[HeatingIntervalRecord]
    ) -> None:
        """Replaces every heating_interval row starting in [start, end) (naive
        UTC) with rows."""
        hi = model.heating_interval
        try:
            with self.session_write_scope() as session:
                session.query(hi).filter(
                    hi.starts_at >= start, hi.starts_at < end
                ).delete(synchronize_session=False)
                session.add_all(hi(**_values_of(row)) for row in rows)
        except Exception as e:
            logger.error(f"Failed to replace heating intervals: {e}")
            raise MariaDBError(e) from e

    def write_early_on_minutes(self, early_on_minutes: dict[datetime, int]) -> None:
        """Sets early_on_minutes, and nothing else, on the stored Heating Interval
        rows by starts_at (naive UTC)."""
        if not early_on_minutes:
            return
        hi = model.heating_interval
        statement = (
            update(hi.__table__)
            .where(hi.__table__.c.starts_at == bindparam("row_starts_at"))
            .values(early_on_minutes=bindparam("row_early"))
        )
        try:
            with self.session_write_scope() as session:
                session.execute(
                    statement,
                    [
                        {"row_starts_at": starts_at, "row_early": early}
                        for starts_at, early in early_on_minutes.items()
                    ],
                )
        except Exception as e:
            logger.error(f"Failed to write early on-minutes: {e}")
            raise MariaDBError(e) from e

    def replace_room_forecast(
        self,
        kind: str,
        scenario: str,
        rows: list[RoomForecastIntervalRecord],
        start: datetime | None = None,
        end: datetime | None = None,
    ) -> None:
        """Replaces the stored rows of the kind and scenario with rows. With
        start and end (naive UTC), only the stored rows whose starts_at lies in
        [start, end) are replaced."""
        rf = model.room_forecast_interval
        try:
            with self.session_write_scope() as session:
                stale = session.query(rf).filter(
                    rf.kind == kind, rf.scenario == scenario
                )
                if start is not None and end is not None:
                    stale = stale.filter(rf.starts_at >= start, rf.starts_at < end)
                stale.delete(synchronize_session=False)
                session.add_all(rf(**_values_of(row)) for row in rows)
        except Exception as e:
            logger.error(f"Failed to replace room forecast: {e}")
            raise MariaDBError(e) from e

    def read_day_ahead_computed_at(
        self, scenario: str, start: datetime, end: datetime
    ) -> datetime | None:
        """The newest computed_at among the scenario's day-ahead rows whose
        starts_at lies in [start, end) (naive UTC), or None when there are none."""
        rf = model.room_forecast_interval
        with self.session_read_scope() as session:
            return (
                session.query(func.max(rf.computed_at))
                .filter(
                    rf.kind == "day_ahead",
                    rf.scenario == scenario,
                    rf.starts_at >= start,
                    rf.starts_at < end,
                )
                .scalar()
            )

    def read_room_forecast_slots(
        self, scenario: str, day: date
    ) -> list[RoomForecastSlotRecord]:
        """The stored slots of the scenario for the local day, in order."""
        rs = model.room_forecast_slot
        with self.session_read_scope() as session:
            rows = (
                session.query(rs)
                .filter(rs.scenario == scenario, rs.day == day)
                .order_by(rs.position)
                .all()
            )
            return [_record_of(RoomForecastSlotRecord, row) for row in rows]

    def replace_room_forecast_slots(
        self, scenario: str, rows: list[RoomForecastSlotRecord]
    ) -> None:
        """Replaces every stored slot of the scenario with rows."""
        rs = model.room_forecast_slot
        try:
            with self.session_write_scope() as session:
                session.query(rs).filter(rs.scenario == scenario).delete(
                    synchronize_session=False
                )
                session.add_all(rs(**_values_of(row)) for row in rows)
        except Exception as e:
            logger.error(f"Failed to replace room forecast slots: {e}")
            raise MariaDBError(e) from e

    def read_hourly_weather_forecast(
        self, start: datetime, end: datetime
    ) -> dict[datetime, HourlyWeather]:
        """The forecast outdoor temperature and radiation (W/m2) of each hour
        stamp in [start, end] (naive UTC) for the current location. A stamp
        without a usable temperature is absent; its radiation may be None. A
        missing table reads as no rows."""
        wf = weather_forecast_hour_table
        try:
            with self.session_read_scope() as session:
                location = (
                    session.query(wf.c.location)
                    .order_by(wf.c.forecast_at.desc(), wf.c.location.desc())
                    .first()
                )
                if location is None:
                    return {}
                rows = (
                    session.query(wf.c.forecast_at, wf.c.temp, wf.c.shortwave_radiation)
                    .filter(
                        wf.c.location == location.location,
                        wf.c.forecast_at >= start,
                        wf.c.forecast_at <= end,
                    )
                    .all()
                )
        except (OperationalError, ProgrammingError) as error:
            if not _is_missing_table_error(error):
                raise
            return {}
        return {
            row.forecast_at: HourlyWeather(
                temp=row.temp, radiation=_finite_or_none(row.shortwave_radiation)
            )
            for row in rows
            if _finite_or_none(row.temp) is not None
        }

    def read_latest_heating_schedule(self) -> dict[str, Any] | None:
        """The newest stored weekly schedule, or None when there is none or
        hive-app's table is missing."""
        hs = heating_schedule_table
        try:
            with self.session_read_scope() as session:
                row = session.query(hs.c.schedule).order_by(hs.c.id.desc()).first()
        except (OperationalError, ProgrammingError) as error:
            if not _is_missing_table_error(error):
                raise
            return None
        return None if row is None else row.schedule

    def read_latest_heating_status(
        self, at_or_before: datetime | None = None
    ) -> tuple[datetime, float | None, str | None, float | None, bool | None] | None:
        """The newest thermostat poll's (time, room temperature, mode, target
        temperature, boost active), at or before the bound when given, or None
        when there is none or hive-app's table is missing."""
        hs = heating_status_table
        try:
            with self.session_read_scope() as session:
                query = session.query(
                    hs.c.polled_at,
                    hs.c.current_temp,
                    hs.c.mode,
                    hs.c.target_temp,
                    hs.c.boost_active,
                )
                if at_or_before is not None:
                    query = query.filter(
                        hs.c.polled_at <= at_or_before.replace(tzinfo=None)
                    )
                row = query.order_by(hs.c.polled_at.desc(), hs.c.id.desc()).first()
        except (OperationalError, ProgrammingError) as error:
            if not _is_missing_table_error(error):
                raise
            return None
        return (
            None
            if row is None
            else (
                row.polled_at,
                row.current_temp,
                row.mode,
                row.target_temp,
                row.boost_active,
            )
        )

    def read_heating_on_hours(self, start: datetime, end: datetime) -> list[datetime]:
        """The starts (naive UTC) of the hours in [start, end) that contain a
        stored heating_interval with minutes on."""
        hi = model.heating_interval
        with self.session_read_scope() as session:
            rows = (
                session.query(hi.starts_at)
                .filter(hi.starts_at >= start, hi.starts_at < end, hi.on_minutes > 0)
                .order_by(hi.starts_at)
                .all()
            )
        return sorted({row[0].replace(minute=0) for row in rows})

    def read_latest_comfort_day(self) -> tuple[date, datetime] | None:
        """The newest stored comfort_day's date and when it was written (naive
        UTC), if any."""
        cd = model.comfort_day
        with self.session_read_scope() as session:
            row = (
                session.query(cd.date, cd.computed_at).order_by(cd.date.desc()).first()
            )
        return None if row is None else (row[0], row[1])

    def read_comfort_day_computed_at(self, day: date) -> datetime | None:
        """When a day's comfort_day was written (naive UTC), if it is stored."""
        cd = model.comfort_day
        with self.session_read_scope() as session:
            row = session.query(cd.computed_at).filter(cd.date == day).first()
        return None if row is None else row[0]

    def read_previous_comfort_day(self, before: date) -> ComfortDayRecord | None:
        """The newest stored comfort_day before a date that has a comfort
        temperature."""
        cd = model.comfort_day
        with self.session_read_scope() as session:
            row = (
                session.query(cd)
                .filter(cd.date < before, cd.comfort_temp.isnot(None))
                .order_by(cd.date.desc())
                .first()
            )
            return None if row is None else _record_of(ComfortDayRecord, row)

    def write_comfort_days(self, rows: list[ComfortDayRecord]) -> None:
        """Writes each comfort_day row over any stored row for its date."""
        try:
            with self.session_write_scope() as session:
                for row in rows:
                    session.merge(model.comfort_day(**_values_of(row)))
        except Exception as e:
            logger.error(f"Failed to write comfort days: {e}")
            raise MariaDBError(e) from e

    def read_weather_forecast_mean_temps(
        self, start_date: date, end_date: date
    ) -> dict[date, float]:
        # target_date is already a plain calendar date (one row per forecast
        # day, per hive-app's model) -- no local-day bucketing needed here.
        wf = weather_forecast_table
        try:
            with self.session_read_scope() as session:
                rows = (
                    session.query(wf.c.target_date, wf.c.mean_temp)
                    .filter(
                        wf.c.target_date >= start_date,
                        wf.c.target_date <= end_date,
                    )
                    .all()
                )
        except (OperationalError, ProgrammingError) as error:
            if not _is_missing_table_error(error):
                raise
            return {}
        # The temperature is external, cross-app input (hive-app's
        # weather_forecast), so a non-finite row is treated as "no forecast
        # for that day" (the same as a missing row), not fed into a
        # projection.
        return {
            target_date: value
            for target_date, value in rows
            if value is not None and math.isfinite(value)
        }

    def read_consumption_summarization_window(
        self, as_of: date
    ) -> list[ConsumptionSummary]:
        # Deliberately no lower bound on the raw `consumption` scan below:
        # gap detection (a day outside the trailing window with no existing
        # summary row) requires seeing all of history, not just the recent
        # cutoff. Table growth is bounded by the raw retention window via
        # the daily prune_old_data job (see DataPruner), which always runs
        # after this summarization job in the same scheduling tick -- so by
        # the time pruning deletes anything, it has already been summarized.
        # `- 1` because the window is inclusive of as_of itself: 14 trailing
        # days means as_of, as_of-1, ..., as_of-13 (14 dates), not 15.
        cutoff = as_of - timedelta(days=SUMMARIZATION_WINDOW_DAYS - 1)
        with self.session_read_scope() as session:
            raw_rows = session.query(
                model.consumption.energy,
                model.consumption.period_from,
                model.consumption.est_kwh,
            ).all()

            # Grouped in Python by local calendar day, not the
            # raw UTC date -- keeps this job's day boundaries consistent
            # with ConsumptionSummaryBackfill, which also buckets by local
            # day (via local_day.to_local_date).
            daily_totals: dict[tuple[str, date], Decimal] = {}
            daily_counts: dict[tuple[str, date], int] = {}
            for row in raw_rows:
                day = local_day.to_local_date(row.period_from)
                key = (row.energy, day)
                daily_totals[key] = daily_totals.get(key, Decimal(0)) + row.est_kwh
                daily_counts[key] = daily_counts.get(key, 0) + 1

            # `daily_consumption_summary` is exempt from raw-data pruning
            # (kept for long-running yearly comparisons), so it grows
            # unbounded over years -- restricted to just the dates present
            # in daily_totals (bounded by raw retention) rather than
            # fetching the whole table.
            candidate_days = {day for _, day in daily_totals}
            existing_summary_days: set[tuple[str, date]] = set()
            if candidate_days:
                existing_summary_days = {
                    (row.energy, row.date)
                    for row in session.query(
                        model.daily_consumption_summary.energy,
                        model.daily_consumption_summary.date,
                    )
                    .filter(model.daily_consumption_summary.date.in_(candidate_days))
                    .all()
                }

        return [
            ConsumptionSummary(
                energy=energy_from_char(energy_char),
                date=day,
                total_kwh=total_kwh,
                half_hour_count=daily_counts[energy_char, day],
            )
            for (energy_char, day), total_kwh in daily_totals.items()
            if day >= cutoff or (energy_char, day) not in existing_summary_days
        ]

    def counted_history_start(self) -> date | None:
        # The date from which every energy has counted days: the latest of
        # each energy's oldest counted day, or None when any energy has no
        # counted day at all -- judged against every Energy, not just those
        # present in the table, so an energy whose rows were all lost counts.
        dcs = model.daily_consumption_summary
        with self.session_read_scope() as session:
            oldest_counted: dict[str, date] = dict(
                session.query(dcs.energy, func.min(dcs.date))
                .filter(dcs.half_hour_count.isnot(None))
                .group_by(dcs.energy)
                .all()
            )
        if any(as_energy_char(energy) not in oldest_counted for energy in Energy):
            return None
        return max(oldest_counted.values())

    def write_consumption_summary(self, summaries: list[ConsumptionSummary]) -> None:
        records = [
            model.daily_consumption_summary(
                energy=as_energy_char(summary.energy),
                date=summary.date,
                total_kwh=summary.total_kwh,
                half_hour_count=summary.half_hour_count,
            )
            for summary in summaries
        ]
        self._write_all(records, "Consumption summary data")

    def prune_consumption_older_than(self, cutoff: datetime) -> int:
        try:
            with self.session_write_scope() as session:
                deleted = (
                    session.query(model.consumption)
                    .filter(model.consumption.period_from < cutoff)
                    .delete(synchronize_session=False)
                )
                logger.debug(
                    f"Pruned {deleted} consumption row(s) older than {cutoff}."
                )
                return deleted
        except Exception as e:
            logger.error(f"Failed to prune consumption data: {e}")
            raise MariaDBError(e) from e

    def prune_product_rates_older_than(self, cutoff: datetime) -> int:
        try:
            with self.session_write_scope() as session:
                deleted = (
                    session.query(model.product_rate)
                    .filter(
                        model.product_rate.valid_to.isnot(None),
                        model.product_rate.valid_to < cutoff,
                    )
                    .delete(synchronize_session=False)
                )
                logger.debug(
                    f"Pruned {deleted} product_rate row(s) older than {cutoff}."
                )
                return deleted
        except Exception as e:
            logger.error(f"Failed to prune product rate data: {e}")
            raise MariaDBError(e) from e

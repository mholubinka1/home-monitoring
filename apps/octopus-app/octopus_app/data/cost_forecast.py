import logging.config
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from itertools import groupby
from logging import Logger, getLogger
from typing import Protocol

from common import local_day
from octopus_app.common.logging import APP_LOGGER_NAME, config
from octopus_app.data.meter_agreements import MeterAgreements
from octopus_app.data.model import (
    ConsumptionSummary,
    CostForecast,
    DailyCostSummary,
    Energy,
    HeatingForecastRecord,
    StoredHeatingModel,
)
from octopus_app.data.octopus.model import (
    AgileForecastReading,
    Agreement,
    BillingPeriod,
    MeterSource,
    Rate,
    TariffType,
)
from octopus_app.data.rate_segments import DayRates, hours_between, local_midday
from octopus_app.data.time_of_use_cost import TimeOfUseProjection

logging.config.dictConfig(config)
logger: Logger = getLogger(APP_LOGGER_NAME)

TILE_SOURCE_WINDOW_DAYS = 7
HALF_HOURS_PER_DAY = 48

# Window of already-summarized days before the period started, averaged when
# the period has no real day yet (ADR-0023).
BOOTSTRAP_WINDOW_DAYS = 7

# A few days of upstream rate holes are worth estimating through; more is a
# systemic problem whose estimated cost must not be persisted, so the refresh
# fails. Counts days with estimated RATES, not kWh-only estimates.
MAX_RATE_ESTIMATED_DAYS = 3

# How far back to look for a fully published day to borrow rates from: long
# enough to span an upstream outage, recent enough to stay representative.
RATE_FALLBACK_LOOKBACK_DAYS = 7


def _decimal_from_float(value: float) -> Decimal:
    # str(), not Decimal(float): the float's binary noise would otherwise be
    # captured verbatim in a money calculation.
    return Decimal(str(value))


def project_daily_average_consumption(daily_totals_kwh: list[Decimal]) -> Decimal:
    if not daily_totals_kwh:
        raise ValueError(
            "No elapsed days of consumption to project a future average from."
        )
    return sum(daily_totals_kwh, start=Decimal(0)) / len(daily_totals_kwh)


def tile_forecast_beyond(
    forecast: list[AgileForecastReading], target_end: date
) -> list[AgileForecastReading]:
    if not forecast:
        return []

    by_day = {
        day: list(readings)
        for day, readings in groupby(
            sorted(forecast, key=lambda r: r.period_from),
            key=lambda r: local_day.to_local_date(r.period_from),
        )
    }
    real_days = sorted(by_day.keys())
    last_real_day = real_days[-1]
    if target_end <= last_real_day:
        return []

    source_days = real_days[-TILE_SOURCE_WINDOW_DAYS:]

    tiled: list[AgileForecastReading] = []
    day_offset = 1
    while True:
        synthetic_day = last_real_day + timedelta(days=day_offset)
        source_day = source_days[(day_offset - 1) % len(source_days)]
        shift = synthetic_day - source_day
        for reading in by_day[source_day]:
            tiled.append(
                AgileForecastReading(
                    period_from=reading.period_from + shift,
                    period_to=reading.period_to + shift,
                    unit_rate=reading.unit_rate,
                )
            )
        if synthetic_day >= target_end:
            break
        day_offset += 1

    return tiled


class CostForecastSource(MeterSource, Protocol):
    region_code: str

    def get_current_billing_period(self) -> BillingPeriod: ...

    def read_agile_forecast(
        self, region: str, as_of: datetime
    ) -> list[AgileForecastReading]: ...

    def read_elapsed_billing_period_costs(
        self, period_from: datetime, period_to: datetime, region: str, energy: Energy
    ) -> list[DailyCostSummary]: ...

    def read_current_product_rate(
        self, product_code: str, region: str, as_of: datetime
    ) -> Rate | None: ...

    def read_product_rates_for_local_day(
        self, product_code: str, region: str, day: date
    ) -> list[Rate]: ...

    def read_half_hourly_consumption(
        self, energy: Energy, period_from: datetime, period_to: datetime
    ) -> list[tuple[datetime, Decimal]]: ...

    def read_daily_consumption_summary(
        self, energy: Energy, start_date: date, end_date: date
    ) -> list[ConsumptionSummary]: ...

    def read_latest_usable_heating_model(self) -> StoredHeatingModel | None: ...

    def read_heating_forecast_days(
        self,
    ) -> list[tuple[int, HeatingForecastRecord]]: ...

    def persist_cost_forecast(self, forecast: CostForecast) -> None: ...


class CostForecastRetriever:
    _client: CostForecastSource

    def __init__(self, client: CostForecastSource) -> None:
        self._client = client

    def refresh(self, as_of: datetime | None = None) -> None:
        if as_of is None:
            as_of = datetime.now(UTC)

        # Refreshed every run so a newly added gas meter is picked up without a
        # container restart.
        self._client.refresh_meters()
        billing_period = self._client.get_current_billing_period()

        # Electricity is required (a missing meter raises in _agreements);
        # gas is optional, since an electricity-only account has no gas meter.
        self._refresh_for_energy(Energy.electricity, billing_period, as_of)

        if any(m.energy == Energy.gas for m in self._client.meters):
            self._refresh_for_energy(Energy.gas, billing_period, as_of)

    def _refresh_for_energy(
        self, energy: Energy, billing_period: BillingPeriod, as_of: datetime
    ) -> None:
        elapsed_start = local_day.start_of_local_day(billing_period.start)

        # Assumes as_of lies within the billing period, as Kraken documents. A
        # stale period would count days of the next period into this one until
        # Kraken rolls over; that case is not guarded.
        agreement = self._current_agreement(energy, as_of)
        daily_costs = self._client.read_elapsed_billing_period_costs(
            elapsed_start, as_of, self._client.region_code, energy
        )
        daily_costs = self._fill_zero_consumption_days(
            energy, billing_period.start, as_of, daily_costs
        )
        actual_cost_to_date = sum((d.day_cost_gbp for d in daily_costs), Decimal(0))

        remaining_cost = self._project_remaining_cost(
            energy, billing_period, agreement, daily_costs, as_of
        )

        estimated_days = [d.date for d in daily_costs if d.rates_estimated]

        forecast = CostForecast(
            billing_period_start=billing_period.start,
            billing_period_end=billing_period.end,
            actual_cost_to_date=actual_cost_to_date,
            projected_total_cost=actual_cost_to_date + remaining_cost,
            computed_at=as_of,
            energy=energy,
            rates_estimated=bool(estimated_days),
            estimated_days=(
                ",".join(d.isoformat() for d in sorted(estimated_days))
                if estimated_days
                else None
            ),
        )
        self._client.persist_cost_forecast(forecast)
        logger.info(
            f"Cost forecast refresh: {energy.name} billing period "
            f"{billing_period.start}-{billing_period.end}, actual to date "
            f"£{actual_cost_to_date}, projected total "
            f"£{forecast.projected_total_cost}."
        )

    def _agreements(self, energy: Energy) -> MeterAgreements:
        meter = next((m for m in self._client.meters if m.energy == energy), None)
        if meter is None:
            raise RuntimeError(
                f"No {energy.name} meter found -- cannot compute a cost forecast."
            )
        return MeterAgreements(meter.agreements)

    def _current_agreement(self, energy: Energy, as_of: datetime) -> Agreement:
        agreement = self._agreements(energy).covering(as_of)
        if agreement is None:
            raise RuntimeError(
                f"No current agreement found for the {energy.name} meter as "
                f"of {as_of} -- cannot compute a cost forecast."
            )
        return agreement

    def _agreement_for_day(self, energy: Energy, day: date) -> Agreement:
        # Midday is the instant the day's standing charge is read at (13:00
        # local on a spring-forward day), so it also decides a mid-day renewal.
        agreement = self._agreements(energy).covering(local_midday(day))
        if agreement is None:
            raise RuntimeError(
                f"No {energy.name} agreement covers {day} -- cannot compute a "
                "cost forecast for that day."
            )
        return agreement

    def _fill_zero_consumption_days(
        self,
        energy: Energy,
        billing_period_start: date,
        as_of: datetime,
        daily_costs: list[DailyCostSummary],
    ) -> list[DailyCostSummary]:
        # A day with no consumption rows, or a past day missing some half-hours
        # (settlement lag), yields no row from the rate join. Rather than
        # standing-charge-only (ADR-0023), price an estimated variable cost:
        # interpolated when later data exists (interior), else projected from an
        # average (trailing) -- see _estimate_gap_day_kwh.
        present_day_set = {d.date for d in daily_costs}
        # as_of's local date is a real but still-arriving row: it is never
        # re-estimated as a gap, and is excluded from the averages used to
        # estimate other gap days, which its partial total would understate.
        as_of_local_date = local_day.to_local_date(as_of)
        average_candidates = [d for d in daily_costs if d.date != as_of_local_date]
        present_days = sorted(d.date for d in average_candidates)
        kwh_by_present_day = {d.date: d.total_kwh for d in average_candidates}
        filled = list(daily_costs)
        day = billing_period_start
        while local_day.start_of_local_day(day) < as_of:
            if day not in present_day_set:
                # Today with no rows is priced standing-charge-only: the
                # remaining_hours in _project_remaining_cost already cover all
                # of today's unmetered variable cost, so estimating it here
                # would double-count it.
                daily_kwh = (
                    None
                    if day == as_of_local_date
                    else self._estimate_gap_day_kwh(
                        energy,
                        day,
                        present_days,
                        kwh_by_present_day,
                        billing_period_start,
                    )
                )
                # Today uses the agreement current at as_of: its midday may lie
                # beyond what that agreement is known to cover.
                gap_agreement = (
                    self._current_agreement(energy, as_of)
                    if day == as_of_local_date
                    else self._agreement_for_day(energy, day)
                )
                filled.append(self._price_gap_day(gap_agreement, day, daily_kwh))
                if sum(d.rates_estimated for d in filled) > MAX_RATE_ESTIMATED_DAYS:
                    raise RuntimeError(
                        f"More than {MAX_RATE_ESTIMATED_DAYS} days need "
                        f"their {gap_agreement.product_code} rates estimated "
                        f"(cap reached at {day}, at most "
                        f"{MAX_RATE_ESTIMATED_DAYS} per energy per refresh) "
                        "-- refusing to persist a cost forecast this "
                        "dependent on estimated rates."
                    )
            day += timedelta(days=1)
        return filled

    def _estimate_gap_day_kwh(
        self,
        energy: Energy,
        day: date,
        present_days: list[date],
        kwh_by_present_day: dict[date, Decimal],
        billing_period_start: date,
    ) -> Decimal | None:
        before = next((d for d in reversed(present_days) if d < day), None)
        after = next((d for d in present_days if d > day), None)

        if after is not None:
            # Interior gap: data has resumed, so interpolate from the real
            # neighbour(s); with no earlier one, from the after-day alone.
            neighbours = [kwh_by_present_day[d] for d in (before, after) if d]
            return project_daily_average_consumption(neighbours)

        if present_days:
            # Trailing gap: use the period average the remaining-days
            # projection uses.
            return project_daily_average_consumption(
                [kwh_by_present_day[d] for d in present_days]
            )

        # Bootstrap: no real day in this period yet. Use the week before the
        # period; None (standing-charge-only) if that history is missing too.
        return self._bootstrap_daily_kwh_average(energy, billing_period_start)

    def _bootstrap_daily_kwh_average(
        self, energy: Energy, billing_period_start: date
    ) -> Decimal | None:
        window_end = billing_period_start - timedelta(days=1)
        window_start = window_end - timedelta(days=BOOTSTRAP_WINDOW_DAYS - 1)
        summaries = self._client.read_daily_consumption_summary(
            energy, window_start, window_end
        )
        if not summaries:
            return None
        return project_daily_average_consumption([s.total_kwh for s in summaries])

    def _price_gap_day(
        self, agreement: Agreement, day: date, daily_kwh: Decimal | None
    ) -> DailyCostSummary:
        rates = self._client.read_product_rates_for_local_day(
            agreement.product_code, self._client.region_code, day
        )
        # Rates can overlap (a rare upstream anomaly). DayRates resolves the day
        # into non-overlapping segments once, so the standing charge and the
        # variable cost cannot disagree about which rate covers an instant.
        day_rates = DayRates(rates, day)
        # Standing-charge-only day: only the local-midday rate is needed, and
        # Agile publishes to 23:00 local, an hour short of midnight in BST.
        if daily_kwh is None and not day_rates.covers_midday():
            raise RuntimeError(
                f"No product_rate found for {agreement.product_code} "
                f"on {day} -- the local-midday rate is missing, so "
                "that day's standing charge cannot be computed for "
                "actual_cost_to_date."
            )
        rates_estimated = False
        standing_rates = day_rates
        variable_cost = (
            day_rates.variable_cost(daily_kwh) if daily_kwh is not None else Decimal(0)
        )
        if daily_kwh is not None and not day_rates.fully_covered():
            # An upstream rate hole is estimated rather than failing the whole
            # refresh (ADR-0026): uncovered hours take the day's own average
            # rate; only what is wholly missing (standing charge, or unit rate
            # when nothing is published) is borrowed from an earlier full day.
            rates_estimated = True
            if not day_rates.covers_midday():
                standing_rates = self._nearest_earlier_full_day(agreement, day)
            if not day_rates.has_rates():
                variable_cost = daily_kwh * standing_rates.average_unit_rate()
                borrowed = "unit rate and standing charge"
            elif not day_rates.covers_midday():
                borrowed = "standing charge"
            else:
                borrowed = "nothing"
            logger.warning(
                f"Cost forecast: {agreement.product_code} rates for {day} are "
                "missing or incomplete; pricing that day at estimated rates "
                f"(uncovered hours at its own average; borrowed from the "
                f"nearest earlier full day: {borrowed})."
            )

        standing_charge = standing_rates.standing_charge()

        return DailyCostSummary(
            date=day,
            total_kwh=daily_kwh if daily_kwh is not None else Decimal(0),
            day_cost_gbp=(variable_cost + standing_charge) / 100,
            is_gap_filled=True,
            rates_estimated=rates_estimated,
        )

    def _nearest_earlier_full_day(self, agreement: Agreement, day: date) -> DayRates:
        # Walks back from the day before `day` (never today); only the rates
        # matter, so the found day may itself be a consumption gap.
        for offset in range(1, RATE_FALLBACK_LOOKBACK_DAYS + 1):
            earlier_day = day - timedelta(days=offset)
            earlier_rates = DayRates(
                self._client.read_product_rates_for_local_day(
                    agreement.product_code, self._client.region_code, earlier_day
                ),
                earlier_day,
            )
            if earlier_rates.fully_covered():
                return earlier_rates
        raise RuntimeError(
            f"No product_rate found for {agreement.product_code} "
            f"on {day}, and no fully published day in the previous "
            f"{RATE_FALLBACK_LOOKBACK_DAYS} days to estimate it from -- "
            "cannot compute actual_cost_to_date without silently omitting "
            "that day's standing charge or estimated variable cost."
        )

    def _remaining_billing_window(
        self,
        billing_period: BillingPeriod,
        daily_costs: list[DailyCostSummary],
        as_of: datetime,
    ) -> tuple[int, Decimal] | None:
        # billing_period.end is the last billable day, inclusive: Kraken's
        # separate nextBillingDate field would be redundant otherwise.
        # remaining_days is counted from daily_costs, not (end - as_of.date()),
        # which drops today from both counts when as_of is exactly midnight.
        total_period_days = (billing_period.end - billing_period.start).days + 1
        remaining_days = total_period_days - len(daily_costs)

        # Unlike remaining_days, remaining_hours includes the rest of today.
        # Today's flat standing charge is already in the elapsed days, but its
        # unmetered variable cost would otherwise be dropped daily, since
        # consumption data lags.
        period_end_boundary = local_day.start_of_local_day(
            billing_period.end + timedelta(days=1)
        )
        remaining_hours = hours_between(as_of, period_end_boundary)
        if remaining_hours <= 0:
            return None
        return remaining_days, remaining_hours

    def _project_remaining_cost(
        self,
        energy: Energy,
        billing_period: BillingPeriod,
        agreement: Agreement,
        daily_costs: list[DailyCostSummary],
        as_of: datetime,
    ) -> Decimal:
        window = self._remaining_billing_window(billing_period, daily_costs, as_of)
        if window is None:
            return Decimal(0)
        remaining_days, remaining_hours = window

        # Gap-filled days are not observed usage: counting them as zero kWh
        # would drag the projection down whenever recent days are unsettled.
        # as_of's local date is excluded as still partial (see
        # _fill_zero_consumption_days). With no real day yet, fall back to the
        # full list rather than raise on an empty one.
        real_days = self._real_elapsed_days(daily_costs, as_of)
        future_daily_kwh = project_daily_average_consumption(
            [d.total_kwh for d in real_days] or [d.total_kwh for d in daily_costs]
        )
        current_rate = self._client.read_current_product_rate(
            agreement.product_code, self._client.region_code, as_of
        )
        if current_rate is None:
            raise RuntimeError(
                f"No product_rate found for {agreement.product_code} in "
                f"{self._client.region_code} as of {as_of} -- cannot "
                "project remaining billing period cost."
            )

        standing_cost = max(remaining_days, 0) * current_rate.standing_charge

        if agreement.tariff_type == TariffType.agile:
            variable_cost = self._project_agile_variable_cost(
                billing_period.end, future_daily_kwh, as_of
            )
        elif energy == Energy.gas:
            # Gas loops over the remaining days so each can use the heating
            # model's expected gas or the flat average.
            variable_cost = self._project_gas_variable_cost(
                billing_period.end, as_of, future_daily_kwh, current_rate
            )
        elif agreement.tariff_type == TariffType.go:
            agreements = self._agreements(energy)
            variable_cost = TimeOfUseProjection(
                self._client,
                energy,
                agreements.for_slot,
                as_of,
            ).variable_cost(
                agreements.usage_since(agreement),
                billing_period.end,
                future_daily_kwh,
                real_days,
            )
        else:
            variable_cost = (
                (remaining_hours / 24) * future_daily_kwh * current_rate.unit_rate
            )

        return (variable_cost + standing_cost) / 100

    @staticmethod
    def _real_elapsed_days(
        daily_costs: list[DailyCostSummary], as_of: datetime
    ) -> list[DailyCostSummary]:
        as_of_local_date = local_day.to_local_date(as_of)
        return [
            d for d in daily_costs if not d.is_gap_filled and d.date != as_of_local_date
        ]

    def _project_agile_variable_cost(
        self, billing_period_end: date, future_daily_kwh: Decimal, as_of: datetime
    ) -> Decimal:
        # Reads what the hourly Agile Forecast Refresh job last persisted, so an
        # outage of the forecast source does not fail this projection.
        forecast_readings = self._client.read_agile_forecast(
            self._client.region_code, as_of
        )
        # With no readings, tile_forecast_beyond has nothing to tile and the
        # variable cost would silently project as zero, so raise instead.
        if not forecast_readings:
            raise RuntimeError(
                f"No Agile forecast data found for region "
                f"{self._client.region_code} from {as_of} onward -- cannot "
                "project remaining billing period cost."
            )
        # +1 day: billing_period_end is inclusive, so its slots must be in the
        # window (its standing fee is already charged via remaining_days).
        end_datetime = local_day.start_of_local_day(
            billing_period_end + timedelta(days=1)
        )
        tiled = tile_forecast_beyond(forecast_readings, billing_period_end)
        remaining_readings = [
            r
            for r in forecast_readings + tiled
            if as_of <= r.period_from < end_datetime
        ]
        per_slot_kwh = future_daily_kwh / HALF_HOURS_PER_DAY
        return sum((per_slot_kwh * r.unit_rate for r in remaining_readings), Decimal(0))

    @staticmethod
    def _hours_in_day(day: date) -> Decimal:
        return hours_between(
            local_day.start_of_local_day(day),
            local_day.start_of_local_day(day + timedelta(days=1)),
        )

    def _hours_remaining_in_day(self, as_of: datetime, day: date) -> Decimal:
        # as_of's local day gets the remainder to local midnight; later days get
        # a full 24 hours. max() keeps a non-today day from going negative.
        day_start = local_day.start_of_local_day(day)
        day_end = local_day.start_of_local_day(day + timedelta(days=1))
        return hours_between(max(as_of, day_start), day_end)

    def _model_expected_gas(self) -> dict[date, Decimal]:
        # Forecast rows belong to the model that produced them, and the job keeps
        # them on the latest USABLE model, so read that one, not the newest row.
        # No usable model, or rows from a different one, means no figures.
        stored = self._client.read_latest_usable_heating_model()
        if stored is None:
            logger.info(
                "Gas variable cost: no usable heating model -- using the "
                "average-consumption method for the whole remaining period."
            )
            return {}
        stored_rows = self._client.read_heating_forecast_days()
        figures = {
            record.date: _decimal_from_float(record.expected_gas)
            for model_id, record in stored_rows
            if model_id == stored.id
        }
        if stored_rows and not figures:
            logger.info(
                "Gas variable cost: the stored forecast days do not match the "
                "latest usable heating model -- using the average-consumption "
                "method until the job rewrites them."
            )
        return figures

    def _project_gas_variable_cost(
        self,
        billing_period_end: date,
        as_of: datetime,
        future_daily_kwh: Decimal,
        current_rate: Rate,
    ) -> Decimal:
        expected_gas = self._model_expected_gas()

        as_of_local_date = local_day.to_local_date(as_of)
        variable_cost = Decimal(0)
        model_day_count = 0
        day = as_of_local_date
        while day <= billing_period_end:
            # The model projects only a week ahead; later days use the flat
            # average.
            hours_remaining = self._hours_remaining_in_day(as_of, day)
            if day in expected_gas:
                model_day_count += 1
                # The model's figure is the whole local day's total, so scale by
                # hours on a 23- or 25-hour clock-change day.
                remaining_share = hours_remaining / self._hours_in_day(day)
                day_kwh = expected_gas[day]
            else:
                remaining_share = hours_remaining / 24
                day_kwh = future_daily_kwh
            variable_cost += remaining_share * day_kwh * current_rate.unit_rate
            day += timedelta(days=1)

        # One summary line per refresh shows how many days were model-driven.
        total_remaining_days = (billing_period_end - as_of_local_date).days + 1
        logger.info(
            f"Gas variable cost: {model_day_count}/{total_remaining_days} "
            "remaining day(s) used the heating model, the rest used the "
            "flat average."
        )
        return variable_cost

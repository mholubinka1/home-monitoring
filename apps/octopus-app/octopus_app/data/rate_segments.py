from datetime import date, datetime, timedelta
from decimal import Decimal
from itertools import pairwise

from common import local_day
from octopus_app.data.octopus.model import Rate

RateSegment = tuple[datetime, datetime, Rate]


def _day_overlap(
    rate: Rate, day_start: datetime, day_end: datetime
) -> tuple[datetime, datetime] | None:
    overlap_start = max(rate.valid_from, day_start)
    overlap_end = min(rate.valid_to or day_end, day_end)
    if overlap_end <= overlap_start:
        return None
    return overlap_start, overlap_end


def day_segments(
    rates: list[Rate], day_start: datetime, day_end: datetime
) -> list[RateSegment]:
    # Partitions [day_start, day_end) into non-overlapping segments, each
    # assigned a single winning rate -- the one with the latest
    # valid_from among every rate whose (day-clipped) window fully
    # spans that segment ("most-recently-started wins", the same
    # tiebreak read_current_product_rate already uses for its own
    # overlapping-row lookup). A stretch no rate's window fully spans
    # produces no segment at all, surfacing as a gap for the callers'
    # coverage checks to catch (segments_fully_cover_day, or the
    # midday-only check for a standing-charge-only day).
    clipped = [
        (overlap[0], overlap[1], rate)
        for rate in rates
        if (overlap := _day_overlap(rate, day_start, day_end)) is not None
    ]
    boundaries = sorted({day_start, day_end, *(b for c in clipped for b in c[:2])})
    segments: list[RateSegment] = []
    for segment_start, segment_end in pairwise(boundaries):
        covering = [c for c in clipped if c[0] <= segment_start and segment_end <= c[1]]
        if not covering:
            continue
        winner = max(covering, key=lambda c: c[2].valid_from)
        segments.append((segment_start, segment_end, winner[2]))
    return segments


def segments_fully_cover_day(
    segments: list[RateSegment],
    day_start: datetime,
    day_end: datetime,
) -> bool:
    if not segments or segments[0][0] != day_start or segments[-1][1] != day_end:
        return False
    return all(segments[i][1] == segments[i + 1][0] for i in range(len(segments) - 1))


def local_midday(day: date) -> datetime:
    # 12 hours after the local day starts (13:00 local on a spring-forward
    # day) -- the instant the standing charge is read at.
    return local_day.start_of_local_day(day) + timedelta(hours=12)


def decimal_from_float(value: float) -> Decimal:
    # str(), not Decimal(float): the float's binary noise would otherwise be
    # captured verbatim in a money calculation.
    return Decimal(str(value))


def hours_between(start: datetime, end: datetime) -> Decimal:
    return decimal_from_float((end - start).total_seconds()) / Decimal(3600)


class DayRates:
    """One local day's published rates, split into non-overlapping segments
    (see day_segments), with the day's rate arithmetic."""

    def __init__(self, rates: list[Rate], day: date) -> None:
        self._day = day
        self._start = local_day.start_of_local_day(day)
        self._end = local_day.start_of_local_day(day + timedelta(days=1))
        self._segments = day_segments(rates, self._start, self._end)

    def covers_midday(self) -> bool:
        midday = local_midday(self._day)
        return any(start <= midday < end for start, end, _ in self._segments)

    def fully_covered(self) -> bool:
        return segments_fully_cover_day(self._segments, self._start, self._end)

    def has_rates(self) -> bool:
        return bool(self._segments)

    def _published_hours(self) -> Decimal:
        return sum(
            (hours_between(start, end) for start, end, _ in self._segments),
            Decimal(0),
        )

    def average_unit_rate(self) -> Decimal:
        # Time-weighted, so an Agile day's peak counts for as long as it was
        # published. Requires has_rates().
        weighted_rate = sum(
            (
                hours_between(start, end) * rate.unit_rate
                for start, end, rate in self._segments
            ),
            Decimal(0),
        )
        return weighted_rate / self._published_hours()

    def standing_charge(self) -> Decimal:
        # A flat per-day fee: on a day a tariff renewal changes it, the
        # segment covering local midday decides, not the larger of the two.
        # The caller checks covers_midday() first.
        midday = local_midday(self._day)
        _, _, rate = next(s for s in self._segments if s[0] <= midday < s[1])
        return rate.standing_charge

    def variable_cost(self, kwh: Decimal) -> Decimal:
        cost = Decimal(0)
        day_hours = hours_between(self._start, self._end)
        for start, end, rate in self._segments:
            cost += (hours_between(start, end) / day_hours) * kwh * rate.unit_rate
        if self._segments and not self.fully_covered():
            # Uncovered hours are priced at the published segments' average,
            # so a hole neither inflates nor deflates the day's cost.
            uncovered_hours = day_hours - self._published_hours()
            cost += (uncovered_hours / day_hours) * kwh * self.average_unit_rate()
        return cost

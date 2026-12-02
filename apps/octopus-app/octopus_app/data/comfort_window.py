"""The Comfort Window of a Local Day: the day it opens on owns all of it, even the
part after midnight (ADR-0041). No database."""

from dataclasses import dataclass
from datetime import date, datetime, timedelta

from common import local_day
from common.weekly_schedule import WEEKDAYS
from octopus_app.common.config import ComfortWindows


@dataclass(frozen=True)
class ComfortWindow:
    """A day's comfort window as naive local wall times."""

    day: date
    opens: datetime
    closes: datetime

    @property
    def stored_span(self) -> tuple[datetime, datetime]:
        """(opens, closes) as naive UTC, as stored."""
        return local_day.naive_utc_of(self.opens), local_day.naive_utc_of(self.closes)

    @property
    def settled_from(self) -> datetime:
        """When the day is over for good (naive UTC): its next midnight, or its
        window's close if that is later."""
        return max(
            local_day.naive_utc_start_of_local_day(self.day + timedelta(days=1)),
            self.stored_span[1],
        )


def of(windows: ComfortWindows, day: date) -> ComfortWindow:
    """The day's comfort window. An end at or before the start is the next day
    (00:00 is midnight at the end of the day)."""
    window = getattr(windows, WEEKDAYS[day.weekday()])
    opens = datetime.combine(day, window.start)
    closes = datetime.combine(day, window.end)
    if closes <= opens:
        closes += timedelta(days=1)
    return ComfortWindow(day, opens, closes)


def open_from(
    windows: ComfortWindows, after: datetime, through_day: date
) -> list[ComfortWindow]:
    """The windows still open after a local time, in day order: those of the day
    before it through `through_day`, keeping the ones that close after it. An
    overnight window can still be open the day after it began."""
    first = after.date() - timedelta(days=1)
    days = (through_day - first).days + 1
    candidates = (of(windows, first + timedelta(days=n)) for n in range(days))
    return [window for window in candidates if window.closes > after]

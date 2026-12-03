"""One reading of the thermostat and the facts it carries. No database."""

from dataclasses import dataclass
from datetime import datetime


@dataclass(frozen=True, slots=True)
class ThermostatPoll:
    """One Thermostat Poll as stored; any reading may be missing."""

    polled_at: datetime
    current_temp: float | None
    target_temp: float | None
    mode: str | None
    state: str | None
    boost_active: bool | None
    online: bool | None = None

    @property
    def heating_on(self) -> bool:
        """The thermostat calls for heat or a boost runs. Offline polls count."""
        return self.state == "ON" or bool(self.boost_active)

    @property
    def is_evidence(self) -> bool:
        """Hive could reach the thermostat: an offline poll repeats stale values,
        so it is never evidence. NULL (older rows) is online."""
        return self.online is not False

    def holds(self, temp: float) -> bool:
        """Hive holds the temperature, in half degrees, on an Evidence Poll."""
        return (
            self.is_evidence
            and self.target_temp is not None
            and round(self.target_temp * 2) == round(temp * 2)
        )

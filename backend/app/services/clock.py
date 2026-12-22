"""Injectable clock. Prices and availability depend on "today", so tests and evals pin it."""

import datetime as dt
from typing import Protocol

# India has no daylight saving, so a fixed offset is exact (and needs no tz database).
IST = dt.timezone(dt.timedelta(hours=5, minutes=30), "IST")


class Clock(Protocol):
    def now(self) -> dt.datetime: ...

    def today(self) -> dt.date: ...


class SystemClock:
    def now(self) -> dt.datetime:
        return dt.datetime.now(IST)

    def today(self) -> dt.date:
        return self.now().date()


class FixedClock:
    def __init__(self, at: dt.datetime) -> None:
        self._at = at if at.tzinfo else at.replace(tzinfo=IST)

    def now(self) -> dt.datetime:
        return self._at

    def today(self) -> dt.date:
        return self._at.date()

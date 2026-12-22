"""Day-by-day itinerary builder (deterministic).

For each day: work out the usable window (arrival, departure, pace), pick attractions that
are open that day and suit the weather and the traveller's interests, keep each day
geographically tight, then simulate the day minute by minute (travel time, opening hours,
sunrise/sunset/night timing, lunch) so every scheduled item is actually doable.
"""

import datetime as dt
import math
from dataclasses import dataclass, field

from app.domain.attraction import Attraction, AttractionCategory, BestTime
from app.domain.common import Coordinates
from app.domain.geo import City, Terrain
from app.domain.plan import Activity, ActivityKind, DayKind, DayPlan, Journey
from app.domain.trip import Pace, TravelStyle, TripRequest
from app.domain.weather import DailyWeather, WeatherCondition
from app.services.clock import IST
from app.services.costs import attraction_fee
from app.services.geo import haversine_km


@dataclass(frozen=True)
class PaceRules:
    start: dt.time
    end: dt.time
    max_activity_minutes: int
    max_items: int


PACE = {
    Pace.RELAXED: PaceRules(dt.time(10, 0), dt.time(19, 0), 270, 3),
    Pace.BALANCED: PaceRules(dt.time(9, 0), dt.time(20, 0), 400, 4),
    Pace.PACKED: PaceRules(dt.time(8, 0), dt.time(21, 30), 560, 6),
}
NIGHT_END = dt.time(23, 30)
SETTLE_IN_MIN = 75      # after arriving in the city: check in, freshen up
CHECKOUT_MIN = 60       # before leaving for the return journey
LUNCH_FROM = dt.time(12, 30)

INTEREST_CATEGORIES: dict[str, set[AttractionCategory]] = {
    "history": {AttractionCategory.HERITAGE, AttractionCategory.MUSEUM},
    "heritage": {AttractionCategory.HERITAGE},
    "culture": {AttractionCategory.HERITAGE, AttractionCategory.EXPERIENCE, AttractionCategory.MUSEUM},
    "museum": {AttractionCategory.MUSEUM},
    "temple": {AttractionCategory.SPIRITUAL},
    "spiritual": {AttractionCategory.SPIRITUAL},
    "religio": {AttractionCategory.SPIRITUAL},
    "beach": {AttractionCategory.BEACH},
    "nature": {AttractionCategory.NATURE, AttractionCategory.LAKE, AttractionCategory.PARK,
               AttractionCategory.VIEWPOINT, AttractionCategory.WILDLIFE},
    "wildlife": {AttractionCategory.WILDLIFE},
    "adventure": {AttractionCategory.ADVENTURE},
    "trek": {AttractionCategory.ADVENTURE, AttractionCategory.NATURE},
    "food": {AttractionCategory.FOOD},
    "shopping": {AttractionCategory.MARKET},
    "market": {AttractionCategory.MARKET},
    "nightlife": {AttractionCategory.NIGHTLIFE},
    "party": {AttractionCategory.NIGHTLIFE},
    "photo": {AttractionCategory.VIEWPOINT},
    "relax": {AttractionCategory.BEACH, AttractionCategory.PARK, AttractionCategory.LAKE},
    "lake": {AttractionCategory.LAKE},
}
# Time-of-day ordering bucket and the earliest sensible start for each preference.
BUCKET = {BestTime.MORNING: 1, BestTime.ANY: 2, BestTime.AFTERNOON: 2, BestTime.SUNSET: 3,
          BestTime.EVENING: 3, BestTime.NIGHT: 4}
EARLIEST = {BestTime.AFTERNOON: dt.time(12, 30), BestTime.SUNSET: dt.time(16, 30),
            BestTime.EVENING: dt.time(16, 30), BestTime.NIGHT: dt.time(19, 30)}
SUNSET_AROUND = dt.time(18, 0)


@dataclass
class ItineraryResult:
    days: list[DayPlan]
    activity_cost: int
    unscheduled_must_see: list[str] = field(default_factory=list)


def interest_categories(interests: list[str]) -> set[AttractionCategory]:
    out: set[AttractionCategory] = set()
    for text in interests:
        t = text.lower()
        for key, cats in INTEREST_CATEGORIES.items():
            if key in t:
                out |= cats
    return out


def travel_minutes(a: Coordinates, b: Coordinates, terrain: Terrain) -> int:
    km = haversine_km(a.lat, a.lon, b.lat, b.lon) * 1.35
    if km < 0.3:
        return 0
    speed = 40 if km > 25 else (18 if terrain in (Terrain.HILL, Terrain.MOUNTAIN) else 22)
    return int(math.ceil((km / speed * 60 + 10) / 5) * 5)


def _at(date: dt.date, t: dt.time) -> dt.datetime:
    return dt.datetime.combine(date, t, tzinfo=IST)


def _is_sunrise_trip(a: Attraction) -> bool:
    return (a.best_time is BestTime.MORNING and a.opens <= dt.time(6, 0)
            and a.duration_minutes <= 180
            and a.category in (AttractionCategory.VIEWPOINT, AttractionCategory.EXPERIENCE,
                               AttractionCategory.SPIRITUAL))


class ItineraryBuilder:
    def __init__(self, request: TripRequest, city: City, attractions: list[Attraction],
                 weather: dict[dt.date, DailyWeather], hotel: Coordinates,
                 fewer_paid: bool = False) -> None:
        self.r = request
        self.city = city
        self.attractions = attractions
        self.weather = weather
        self.hotel = hotel
        self.rules = PACE[request.preferences.pace]
        self.interests = interest_categories(request.preferences.interests)
        self.fewer_paid = fewer_paid

    # ------------------------------------------------------------------ public

    def build(self, outbound: Journey, return_journey: Journey | None) -> ItineraryResult:
        arrive = outbound.arrival
        leave = (return_journey.departure - dt.timedelta(minutes=CHECKOUT_MIN)
                 if return_journey else _at(self.r.end_date or arrive.date(), dt.time(20, 0)))
        dates = [arrive.date() + dt.timedelta(days=i)
                 for i in range((leave.date() - arrive.date()).days + 1)]

        windows: dict[dt.date, tuple[dt.datetime, dt.datetime, DayKind]] = {}
        for d in dates:
            start, end = _at(d, self.rules.start), _at(d, self.rules.end)
            first, last = d == arrive.date(), d == leave.date()
            if first:
                start = max(start, arrive + dt.timedelta(minutes=SETTLE_IN_MIN))
            if last:
                end = min(end, leave)
            kind = (DayKind.ARRIVAL_AND_DEPARTURE if first and last else DayKind.ARRIVAL if first
                    else DayKind.DEPARTURE if last else DayKind.FULL)
            windows[d] = (start, end, kind)

        assigned: set[int] = set()
        schedules: dict[dt.date, list[Activity]] = {}
        # Full days first: they can take day trips and the best sights.
        order = sorted(dates, key=lambda d: (windows[d][2] is not DayKind.FULL, d))
        for d in order:
            start, end, kind = windows[d]
            schedules[d] = self._plan_day(d, start, end, kind, assigned)

        days = []
        for d in dates:
            start, end, kind = windows[d]
            acts = schedules[d]
            days.append(DayPlan(date=d, kind=kind, activities=tuple(acts),
                                weather=self.weather.get(d),
                                notes=tuple(self._notes(d, kind, start, end, acts))))

        must_open = [a for a in self.attractions if a.must_see and any(a.open_on(d) for d in dates)]
        missed = [a.name for a in must_open if a.id not in assigned]
        cost = sum(a.fee_total for day in days for a in day.activities)
        return ItineraryResult(days=days, activity_cost=cost, unscheduled_must_see=missed)

    # --------------------------------------------------------------- per day

    def _score(self, a: Attraction, d: dt.date, kind: DayKind) -> float | None:
        if not a.open_on(d):
            return None
        if a.is_day_trip and (kind is not DayKind.FULL or
                              (self.r.preferences.pace is Pace.RELAXED and not a.must_see)):
            return None
        score = 40 + (35 if a.must_see else 0) + (18 if a.category in self.interests else 0)
        w = self.weather.get(d)
        if w:
            if w.is_wet:
                score += 12 if a.indoor else -30
            if w.is_extreme_heat and not a.indoor and a.best_time in (BestTime.ANY,
                                                                      BestTime.AFTERNOON):
                score -= 12
            if w.condition is WeatherCondition.SNOW and a.category is AttractionCategory.ADVENTURE:
                score -= 10
        if self.fewer_paid and a.fee:
            score -= min(30, a.fee / 50)
        elif self.r.preferences.style is TravelStyle.BUDGET and a.fee >= 1000:
            score -= 10
        if a.category is AttractionCategory.NIGHTLIFE and (self.r.travellers.children
                                                           or self.r.travellers.seniors):
            score -= 25
        return score

    def _plan_day(self, d: dt.date, start: dt.datetime, end: dt.datetime, kind: DayKind,
                  assigned: set[int]) -> list[Activity]:
        if end - start < dt.timedelta(minutes=60):
            return []
        pool = [(s, a) for a in self.attractions if a.id not in assigned
                and (s := self._score(a, d, kind)) is not None]
        chosen: list[Attraction] = []
        best_schedule: list[Activity] = []
        while True:
            centre = _centroid([a.location for a in chosen]) if chosen else self.hotel
            ranked = sorted(pool, key=lambda p: -(p[0] - 3 * haversine_km(
                centre.lat, centre.lon, p[1].location.lat, p[1].location.lon)))
            added = False
            for _score, a in ranked:
                if a in chosen or (chosen and (a.is_day_trip or any(c.is_day_trip for c in chosen))):
                    continue
                if len(chosen) >= self.rules.max_items:
                    break
                trial = [*chosen, a]
                if sum(x.duration_minutes for x in trial) > max(self.rules.max_activity_minutes,
                                                                a.duration_minutes):
                    continue
                schedule = self._simulate(d, start, end, trial)
                if schedule is not None:
                    chosen, best_schedule, added = trial, schedule, True
                    break
            if not added:
                break
        assigned.update(a.id for a in chosen)
        return best_schedule

    def _simulate(self, d: dt.date, start: dt.datetime, end: dt.datetime,
                  items: list[Attraction]) -> list[Activity] | None:
        """Order items sensibly and check every one fits its opening hours and the day."""
        ordered = _order(items, self.hotel)
        t, loc, lunched = start, self.hotel, False
        acts: list[Activity] = []
        if ordered and _is_sunrise_trip(ordered[0]) and start.date() == d:
            t = min(t, _at(d, max(ordered[0].opens, dt.time(4, 0))) - dt.timedelta(
                minutes=travel_minutes(self.hotel, ordered[0].location, self.city.terrain)))
        for a in ordered:
            travel = travel_minutes(loc, a.location, self.city.terrain)
            earliest = max(t + dt.timedelta(minutes=travel), _at(d, a.opens))
            if a.best_time in EARLIEST:
                earliest = max(earliest, _at(d, EARLIEST[a.best_time]))
            if a.best_time is BestTime.SUNSET:
                earliest = max(earliest, _at(d, SUNSET_AROUND) - dt.timedelta(
                    minutes=a.duration_minutes))
            if not lunched and earliest >= _at(d, LUNCH_FROM) and acts:
                lunch_start = max(t, _at(d, LUNCH_FROM))
                acts.append(Activity(kind=ActivityKind.MEAL, name="Lunch break", start=lunch_start,
                                     end=lunch_start + dt.timedelta(minutes=60)))
                t, lunched = lunch_start + dt.timedelta(minutes=60), True
                earliest = max(earliest, t + dt.timedelta(minutes=travel))
            finish = earliest + dt.timedelta(minutes=a.duration_minutes)
            # Night activities may run past the pace's usual end, but never past a departure.
            constrained = end < _at(d, self.rules.end)
            day_end = (_at(d, NIGHT_END) if a.best_time is BestTime.NIGHT and not constrained
                       else end)
            if finish > _at(d, a.closes) or finish > day_end:
                return None
            acts.append(Activity(
                kind=ActivityKind.ATTRACTION, name=a.name, start=earliest, end=finish,
                attraction_id=a.id, category=a.category.value, travel_minutes_before=travel,
                fee_total=attraction_fee(a.fee, self.r.travellers), indoor=a.indoor,
                note="Must-see" if a.must_see else None))
            t, loc = finish, a.location
        return acts

    # ----------------------------------------------------------------- notes

    def _notes(self, d: dt.date, kind: DayKind, start: dt.datetime, end: dt.datetime,
               acts: list[Activity]) -> list[str]:
        notes = []
        w = self.weather.get(d)
        if w and w.is_wet:
            notes.append(f"Rain likely ({w.rain_probability:.0%}): indoor-friendly plan, carry an "
                         "umbrella.")
        if w and w.is_extreme_heat:
            notes.append(f"Very hot (up to {w.temp_max_c:.0f}°C): outdoor sights are early or late; "
                         "stay hydrated.")
        if w and w.condition is WeatherCondition.SNOW:
            notes.append("Snow expected: mountain roads can close, keep the plan flexible.")
        if kind in (DayKind.ARRIVAL, DayKind.ARRIVAL_AND_DEPARTURE) and not acts:
            notes.append("Travel day: arrive, check in and rest.")
        if kind is DayKind.DEPARTURE and not acts:
            notes.append("Departure day: check out and head to your transport.")
        if kind is DayKind.FULL and not acts:
            notes.append("Free day to explore at your own pace.")
        return notes



def _centroid(points: list[Coordinates]) -> Coordinates:
    return Coordinates(lat=sum(p.lat for p in points) / len(points),
                       lon=sum(p.lon for p in points) / len(points))


def _order(items: list[Attraction], start: Coordinates) -> list[Attraction]:
    """By time-of-day bucket; within a bucket, nearest-neighbour from the previous stop."""
    out: list[Attraction] = []
    loc = start
    sunrise = [a for a in items if _is_sunrise_trip(a)]
    rest = [a for a in items if a not in sunrise]
    for bucket in sorted({BUCKET[a.best_time] for a in rest} | ({0} if sunrise else set())):
        group = sunrise if bucket == 0 else [a for a in rest if BUCKET[a.best_time] == bucket]
        while group:
            nxt = min(group, key=lambda a: haversine_km(loc.lat, loc.lon, a.location.lat,
                                                        a.location.lon))
            out.append(nxt)
            group.remove(nxt)
            loc = nxt.location
    return out

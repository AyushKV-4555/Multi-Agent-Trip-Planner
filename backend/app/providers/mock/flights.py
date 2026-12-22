"""Mock flight provider over the generated schedules. Builds direct and one-stop itineraries."""

import calendar
import datetime as dt

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db import models as m
from app.domain.search import SearchResult
from app.domain.transport import (
    FareType,
    FlightFare,
    FlightItinerary,
    FlightSearchQuery,
    FlightSegment,
)
from app.providers.base import InvalidQuery
from app.services.clock import IST, Clock
from app.services.places import PlaceDirectory
from app.services.policies import flight_policy
from app.services.pricing import flight_quote

MIN_LAYOVER = 60
MIN_SELF_TRANSFER_LAYOVER = 120
MAX_LAYOVER = 360
MAX_CONNECTIONS_RETURNED = 12
MIN_MINUTES_BEFORE_DEPARTURE = 120  # online booking closes 2h before departure
FLEXI_MARKUP = 1.22
THROUGH_FARE_DISCOUNT = 0.92


def _runs_on(f: m.FlightScheduleRow, date: dt.date) -> bool:
    return date.weekday() in f.days_of_week and date.month in f.operating_months


class MockFlightProvider:
    name = "mock"

    def __init__(self, sessions: async_sessionmaker[AsyncSession], places: PlaceDirectory,
                 clock: Clock) -> None:
        self._sessions = sessions
        self._places = places
        self._clock = clock

    async def search(self, query: FlightSearchQuery) -> SearchResult[FlightItinerary]:
        for code in (query.origin, query.destination):
            if code not in self._places.airports:
                raise InvalidQuery(f"Unknown airport code {code!r}")
        today = self._clock.today()
        if query.date < today:
            return SearchResult(notes=["Departure date is in the past."])

        async with self._sessions() as s:
            rows = (await s.scalars(select(m.FlightScheduleRow).where(or_(
                m.FlightScheduleRow.origin == query.origin,
                m.FlightScheduleRow.destination == query.destination)))).all()
            airlines = {a.code: a for a in (await s.scalars(select(m.AirlineRow))).all()}

        season, popularity = self._places.route_demand_profile(
            self._places.served_city(query.origin), self._places.served_city(query.destination))

        def quote(f: m.FlightScheduleRow, date: dt.date) -> tuple[int, int]:
            return flight_quote(flight_no=f.flight_no, date=date, today=today,
                                base_fare=f.base_fare, seats=f.seats,
                                departure_hour=f.departure_time.hour,
                                season=season, popularity=popularity)

        def segment(f: m.FlightScheduleRow, date: dt.date) -> FlightSegment:
            dep = dt.datetime.combine(date, f.departure_time, tzinfo=IST)
            return FlightSegment(
                flight_no=f.flight_no, airline_code=f.airline_code,
                airline_name=airlines[f.airline_code].name, origin=f.origin,
                destination=f.destination, departure=dep,
                arrival=dep + dt.timedelta(minutes=f.duration_minutes),
                duration_minutes=f.duration_minutes, aircraft_seats=f.seats)

        def fares(price_pp: int, airline: m.AirlineRow) -> tuple[FlightFare, ...]:
            out = []
            for ftype in (FareType.SAVER, FareType.FLEXI):
                pp = price_pp if ftype is FareType.SAVER else int(round(price_pp * FLEXI_MARKUP, -1))
                out.append(FlightFare(
                    fare_type=ftype, price_per_person=pp, total_price=pp * query.passengers,
                    cabin_baggage_kg=airline.cabin_baggage_kg,
                    checkin_baggage_kg=airline.checkin_baggage_kg,
                    meal_included=airline.full_service,
                    date_change_fee=0 if ftype is FareType.FLEXI else (
                        2500 if airline.full_service else 2999),
                    cancellation=flight_policy(ftype.value, airline.full_service)))
            return tuple(out)

        cutoff = self._clock.now() + dt.timedelta(minutes=MIN_MINUTES_BEFORE_DEPARTURE)
        items: list[FlightItinerary] = []
        sold_out = 0
        scheduled_direct = [f for f in rows
                            if f.origin == query.origin and f.destination == query.destination]

        # Direct flights
        for f in scheduled_direct:
            if not _runs_on(f, query.date) or segment(f, query.date).departure < cutoff:
                continue
            price, seats = quote(f, query.date)
            if seats < query.passengers:
                sold_out += 1
                continue
            items.append(FlightItinerary(
                offer_id=f"FL|{query.date}|{f.flight_no}", segments=(segment(f, query.date),),
                fares=fares(price, airlines[f.airline_code]), seats_left=seats))

        # One-stop connections via any intermediate airport
        if query.max_stops >= 1:
            first_legs = [f for f in rows if f.origin == query.origin
                          and f.destination != query.destination and _runs_on(f, query.date)]
            second_legs = [f for f in rows if f.destination == query.destination
                           and f.origin != query.origin]
            connections: list[FlightItinerary] = []
            for l1 in first_legs:
                s1 = segment(l1, query.date)
                if s1.departure < cutoff:
                    continue
                for l2 in second_legs:
                    if l2.origin != l1.destination:
                        continue
                    for d2 in (query.date, query.date + dt.timedelta(days=1)):
                        if not _runs_on(l2, d2):
                            continue
                        s2 = segment(l2, d2)
                        layover = (s2.departure - s1.arrival).total_seconds() / 60
                        self_transfer = l1.airline_code != l2.airline_code
                        min_lay = MIN_SELF_TRANSFER_LAYOVER if self_transfer else MIN_LAYOVER
                        if not min_lay <= layover <= MAX_LAYOVER:
                            continue
                        p1, seats1 = quote(l1, query.date)
                        p2, seats2 = quote(l2, d2)
                        seats = min(seats1, seats2)
                        if seats < query.passengers:
                            sold_out += 1
                            continue
                        total = p1 + p2
                        airline = airlines[l1.airline_code]
                        if not self_transfer:
                            total = int(round(total * THROUGH_FARE_DISCOUNT, -1))
                        else:
                            # Separate tickets: the stricter (lower) allowance applies.
                            a2 = airlines[l2.airline_code]
                            if a2.checkin_baggage_kg < airline.checkin_baggage_kg:
                                airline = a2
                        connections.append(FlightItinerary(
                            offer_id=f"FL|{query.date}|{l1.flight_no}+{l2.flight_no}@{d2}",
                            segments=(s1, s2), fares=fares(total, airline), seats_left=seats,
                            self_transfer=self_transfer))
            connections.sort(key=lambda i: (i.total_duration_minutes, i.cheapest_total))
            items.extend(connections[:MAX_CONNECTIONS_RETURNED])

        items.sort(key=lambda i: (i.stops, i.cheapest_total))
        notes = self._notes(query, scheduled_direct, items, sold_out)
        return SearchResult(items=items, sold_out=sold_out, notes=notes)

    def _notes(self, query: FlightSearchQuery, scheduled_direct: list[m.FlightScheduleRow],
               items: list[FlightItinerary], sold_out: int) -> list[str]:
        notes: list[str] = []
        if not scheduled_direct:
            notes.append(f"No direct flights are scheduled between {query.origin} and "
                         f"{query.destination}.")
        elif not any(_runs_on(f, query.date) for f in scheduled_direct):
            months = sorted({mo for f in scheduled_direct for mo in f.operating_months})
            if query.date.month not in months:
                names = ", ".join(calendar.month_abbr[mo] for mo in months)
                notes.append(f"Direct flights on this route are seasonal (operate: {names}).")
            else:
                notes.append("Direct flights on this route do not operate on this weekday.")
        if sold_out:
            notes.append(f"{sold_out} option(s) are sold out for {query.passengers} passenger(s).")
        if not items:
            notes.append("No bookable flights found; consider another date, a nearby airport, "
                         "or train/bus.")
        return notes

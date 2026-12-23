"""Transport agent: door-to-door journeys across flights, trains and buses.

Deterministic on purpose. Searching gateways, chaining taxi legs and scoring are exact
work; an LLM adds nothing but latency and risk here. What makes it "agentic" is that the
planner can re-run it with different relaxations (nearby gateways, accept waitlists).
"""

import asyncio
import datetime as dt
import itertools
import logging

from pydantic import BaseModel, Field

from app.domain.common import TransportMode
from app.domain.geo import City, Gateway, GatewayKind
from app.domain.plan import BookingRef, Journey, Leg
from app.domain.transport import (
    AvailabilityStatus,
    BusSearchQuery,
    BusType,
    FlightItinerary,
    FlightSearchQuery,
    TrainOption,
    TrainSearchQuery,
)
from app.domain.trip import TravelStyle, TripRequest
from app.providers.base import ProviderError
from app.providers.registry import Providers
from app.services.costs import BOARDING_BUFFER_MIN, cab_fare

log = logging.getLogger(__name__)

CLASS_PREFERENCE = {
    TravelStyle.BUDGET: ["SL", "3A", "CC", "2A"],
    TravelStyle.COMFORT: ["3A", "CC", "2A", "EC", "1A", "SL"],
    TravelStyle.LUXURY: ["1A", "EC", "2A", "3A", "CC"],
}
CLASS_COMFORT = {"1A": 92, "EC": 85, "2A": 80, "3A": 70, "CC": 68, "SL": 42}
BUS_COMFORT = {BusType.VOLVO_AC: 58, BusType.AC_SLEEPER: 58, BusType.AC_SEATER: 50,
               BusType.NON_AC_SLEEPER: 38, BusType.NON_AC_SEATER: 30}
STYLE_WEIGHTS = {  # cost, time, comfort
    TravelStyle.BUDGET: (0.55, 0.2, 0.25),
    TravelStyle.COMFORT: (0.35, 0.35, 0.3),
    TravelStyle.LUXURY: (0.15, 0.4, 0.45),
}
MIN_TAXI_KM = 3
MAX_OPTIONS = 8


class TransportRelaxation(BaseModel):
    nearby_gateways: bool = False
    min_confirm_probability: float = Field(default=0.8, ge=0, le=1)
    # Constraints relative to a proposed plan, per direction ("cheaper", "faster").
    max_cost: dict[str, int] = Field(default_factory=dict)
    max_minutes: dict[str, int] = Field(default_factory=dict)
    exclude_ids: list[str] = Field(default_factory=list, description="Journeys no longer bookable")
    # Guided booking: the traveller chooses the mode and class, so search them all and filter.
    only_mode: TransportMode | None = None
    travel_class: str | None = Field(None, description="Flight fare type, train class or bus type")
    all_classes: bool = Field(False, description="One journey per fare type / train class, not "
                              "just the one that suits the travel style best")
    max_options: int = MAX_OPTIONS


class TransportOutcome(BaseModel):
    journeys: list[Journey] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)
    searched_date: dt.date | None = None


class TransportAgent:
    def __init__(self, providers: Providers) -> None:
        self._p = providers

    async def find(self, request: TripRequest, direction: str, date: dt.date,
                   relax: TransportRelaxation) -> TransportOutcome:
        places = self._p.places
        if direction == "outbound":
            o_city = places.city(request.origin_city_id)
            d_city = places.city(request.destination_city_id)
        else:
            o_city = places.city(request.destination_city_id)
            d_city = places.city(request.origin_city_id)
        people = request.travellers.total
        avoid = set(request.preferences.avoid_modes)
        n_gw = 3 if relax.nearby_gateways else 2

        if relax.only_mode:
            avoid |= set(TransportMode) - {relax.only_mode}
        tasks = []
        if TransportMode.FLIGHT not in avoid:
            pairs = self._gateway_pairs(o_city, d_city, GatewayKind.AIRPORT, n_gw)
            tasks += [self._flights(o_city, d_city, a, b, date, people, direction, relax)
                      for a, b in pairs]
        if TransportMode.TRAIN not in avoid:
            pairs = self._gateway_pairs(o_city, d_city, GatewayKind.STATION, n_gw)
            tasks += [self._trains(o_city, d_city, a, b, date, request, direction, relax)
                      for a, b in pairs]
        if TransportMode.BUS not in avoid:
            tasks.append(self._buses(o_city, d_city, date, people, direction, relax))

        results = await asyncio.gather(*tasks)
        journeys = [j for js, _ in results for j in js]
        notes = list(dict.fromkeys(n for _, ns in results for n in ns))
        journeys = _dedupe(journeys)
        if relax.exclude_ids:
            journeys = [j for j in journeys if j.id not in relax.exclude_ids]
        cap_cost, cap_min = relax.max_cost.get(direction), relax.max_minutes.get(direction)
        if cap_cost or cap_min:
            kept = [j for j in journeys if (not cap_cost or j.total_cost < cap_cost)
                    and (not cap_min or j.door_to_door_minutes < cap_min)]
            if kept:
                journeys = kept
            else:
                notes.append(f"No {direction} option is {'cheaper' if cap_cost else 'faster'} "
                             "than the current one.")
        scored = _score(journeys, request)
        top = scored[:relax.max_options] if relax.all_classes else _diverse_top(scored, relax.max_options)
        return TransportOutcome(journeys=top, notes=notes, searched_date=date)

    # --------------------------------------------------------------- gateways

    def _gateway_pairs(self, o: City, d: City, kind: GatewayKind, n: int
                       ) -> list[tuple[Gateway, Gateway]]:
        o_gw = self._p.places.gateways_for(o.id, kind)[:n]
        d_gw = self._p.places.gateways_for(d.id, kind)[:n]
        pairs = [(a, b) for a, b in itertools.product(o_gw, d_gw) if a.code != b.code]
        # Fewest road kilometres first; cap the number of searches.
        pairs.sort(key=lambda p: p[0].road_km + p[1].road_km)
        return pairs[: n * 2]

    def _taxi(self, frm: str, to: str, gw: Gateway, city: City, *, depart: dt.datetime | None = None,
              arrive: dt.datetime | None = None, people: int) -> Leg | None:
        if gw.road_km < MIN_TAXI_KM:
            return None
        minutes = dt.timedelta(minutes=gw.drive_minutes)
        start = depart if depart else arrive - minutes
        return Leg(mode=TransportMode.CAB, origin=frm, destination=to, departure=start,
                   arrival=start + minutes, cost=cab_fare(gw.road_km, people, city.terrain),
                   carrier="Taxi")

    def _wrap(self, o_city: City, d_city: City, o_gw: Gateway, d_gw: Gateway, main: list[Leg],
              buffer_min: int, people: int) -> list[Leg]:
        legs = list(main)
        first_dep = main[0].departure - dt.timedelta(minutes=buffer_min)
        pre = self._taxi(f"{o_city.name} city", o_gw.name, o_gw, o_city, arrive=first_dep,
                         people=people)
        post = self._taxi(d_gw.name, f"{d_city.name} city", d_gw, d_city, depart=main[-1].arrival,
                          people=people)
        return [x for x in (pre, *legs, post) if x is not None]

    # ---------------------------------------------------------------- flights

    async def _flights(self, o_city, d_city, a: Gateway, b: Gateway, date, people, direction,
                       relax: TransportRelaxation) -> tuple[list[Journey], list[str]]:
        try:
            r = await self._p.flights.search(FlightSearchQuery(
                origin=a.code, destination=b.code, date=date, passengers=people))
        except ProviderError as e:
            return [], [f"Flight search {a.code}->{b.code} failed: {e}"]
        out = []
        expand = relax.all_classes or relax.travel_class
        for it in r.items:
            fares = [f for f in it.fares if not relax.travel_class
                     or f.fare_type.value == relax.travel_class] if expand else it.fares[:1]
            for fare in fares:
                seats = f"{it.seats_left} seats left" if it.seats_left <= 9 else None
                legs = [self._flight_leg(it, i, fare.fare_type.value) for i in range(len(it.segments))]
                legs[0] = legs[0].model_copy(update={"cost": fare.total_price, "availability": seats})
                all_legs = self._wrap(o_city, d_city, a, b, legs, BOARDING_BUFFER_MIN["flight"], people)
                flags = []
                if it.self_transfer:
                    flags.append("self_transfer")
                if it.stops:
                    flags.append("connection")
                ref = BookingRef(kind="flight", offer_id=it.offer_id, origin=a.code, destination=b.code,
                                 date=date, passengers=people, option=fare.fare_type.value,
                                 price=fare.total_price, starts_at=it.segments[0].departure,
                                 policy=fare.cancellation)
                # The default (first) fare keeps the plain offer id, as plans saved before did.
                jid = it.offer_id if fare is it.fares[0] else f"{it.offer_id}|{fare.fare_type.value}"
                out.append(_journey(jid, direction, all_legs, TransportMode.FLIGHT, flags, ref))
        return out, [f"Flights {a.code}->{b.code}: {n}" for n in r.notes]

    @staticmethod
    def _flight_leg(it: FlightItinerary, i: int, fare_type: str | None = None) -> Leg:
        s = it.segments[i]
        return Leg(mode=TransportMode.FLIGHT, origin=s.origin, destination=s.destination,
                   departure=s.departure, arrival=s.arrival, cost=0,
                   carrier=f"{s.airline_name} {s.flight_no}", offer_id=it.offer_id,
                   booking_class=fare_type or it.fares[0].fare_type.value)

    # ----------------------------------------------------------------- trains

    async def _trains(self, o_city, d_city, a: Gateway, b: Gateway, date, request: TripRequest,
                      direction, relax: TransportRelaxation) -> tuple[list[Journey], list[str]]:
        people = request.travellers.total
        try:
            r = await self._p.trains.search(TrainSearchQuery(
                origin=a.code, destination=b.code, date=date, passengers=people))
        except ProviderError as e:
            return [], [f"Train search {a.code}->{b.code} failed: {e}"]
        out = []
        for t in r.items:
            for cls in _classes_for(t, request, relax):
                out.append(self._train_journey(o_city, d_city, a, b, t, cls, date, people, direction))
        notes = [f"Trains {a.code}->{b.code}: {n}" for n in r.notes]
        if r.items and not out:
            notes.append(f"Trains {a.code}->{b.code}: no class with a confirmed or likely-to-confirm "
                         "ticket")
        return out, notes

    def _train_journey(self, o_city, d_city, a: Gateway, b: Gateway, t: TrainOption, cls, date,
                       people: int, direction: str) -> Journey:
        leg = Leg(mode=TransportMode.TRAIN, origin=a.name, destination=b.name,
                  departure=t.departure, arrival=t.arrival, cost=cls.total_fare,
                  carrier=f"{t.train_no} {t.train_name}", offer_id=t.offer_id,
                  booking_class=cls.travel_class.value, status=cls.status.value,
                  confirm_probability=cls.confirm_probability,
                  availability=_availability(cls))
        flags = []
        if cls.status is AvailabilityStatus.WAITLIST:
            flags.append("waitlist")
        if cls.status is AvailabilityStatus.RAC:
            flags.append("rac")
        all_legs = self._wrap(o_city, d_city, a, b, [leg], BOARDING_BUFFER_MIN["train"], people)
        ref = BookingRef(kind="train", offer_id=t.offer_id, origin=a.code, destination=b.code,
                         date=date, passengers=people, option=cls.travel_class.value,
                         price=cls.total_fare, starts_at=t.departure, policy=cls.cancellation)
        return _journey(f"{t.offer_id}|{cls.travel_class.value}", direction, all_legs,
                        TransportMode.TRAIN, flags, ref)

    # ------------------------------------------------------------------ buses

    async def _buses(self, o_city: City, d_city: City, date, people, direction,
                     relax: TransportRelaxation) -> tuple[list[Journey], list[str]]:
        try:
            r = await self._p.buses.search(BusSearchQuery(
                origin_city=o_city.id, destination_city=d_city.id, date=date, passengers=people))
        except ProviderError as e:
            return [], [f"Bus search failed: {e}"]
        out = []
        for b in r.items:
            if relax.travel_class and b.bus_type.value != relax.travel_class:
                continue
            leg = Leg(mode=TransportMode.BUS, origin=f"{o_city.name} ({b.boarding_point})",
                      destination=f"{d_city.name} ({b.dropping_point})", departure=b.departure,
                      arrival=b.arrival, cost=b.total_price, carrier=b.operator,
                      offer_id=b.offer_id, booking_class=b.bus_type.value,
                      availability=f"{b.seats_left} seats left" if b.seats_left <= 9 else None)
            flags = ["overnight"] if b.departure.date() != b.arrival.date() else []
            if b.bus_type in (BusType.NON_AC_SEATER, BusType.NON_AC_SLEEPER):
                flags.append("non_ac")
            ref = BookingRef(kind="bus", offer_id=b.offer_id, origin=o_city.id, destination=d_city.id,
                             date=date, passengers=people, option=b.bus_type.value,
                             price=b.total_price, starts_at=b.departure, policy=b.cancellation)
            out.append(_journey(b.offer_id, direction, [leg], TransportMode.BUS, flags, ref))
        return out, [f"Buses: {n}" for n in r.notes]


# ------------------------------------------------------------------- helpers


GUIDED_MIN_CONFIRM = 0.3  # below this a waitlist is not worth offering, even to choose from


def _classes_for(t: TrainOption, request: TripRequest, relax: TransportRelaxation) -> list:
    """The classes to offer for a train: the best for the travel style, or (guided booking)
    every bookable class, or only the class the traveller chose."""
    if not (relax.all_classes or relax.travel_class):
        cls = _pick_class(t, request, relax.min_confirm_probability)
        return [cls] if cls else []
    out = []
    for c in t.classes:
        if relax.travel_class and c.travel_class.value != relax.travel_class:
            continue
        if c.status in (AvailabilityStatus.AVAILABLE, AvailabilityStatus.RAC) or (
                c.status is AvailabilityStatus.WAITLIST and c.confirm_probability >= GUIDED_MIN_CONFIRM):
            out.append(c)
    return out


def _availability(c) -> str:
    match c.status:
        case AvailabilityStatus.AVAILABLE:
            return f"AVL {c.count}"
        case AvailabilityStatus.RAC:
            return f"RAC {c.count}"
        case AvailabilityStatus.WAITLIST:
            return f"WL {c.count} · {c.confirm_probability:.0%} chance"
    return c.status.value


def _pick_class(t: TrainOption, request: TripRequest, min_prob: float):
    by_cls = {c.travel_class.value: c for c in t.classes}
    for cls in CLASS_PREFERENCE[request.preferences.style]:
        c = by_cls.get(cls)
        if c is None:
            continue
        if c.status in (AvailabilityStatus.AVAILABLE, AvailabilityStatus.RAC):
            return c
        if c.status is AvailabilityStatus.WAITLIST and c.confirm_probability >= min_prob:
            return c
    return None


def _journey(jid: str, direction: str, legs: list[Leg], mode: TransportMode, flags: list[str],
             ref: BookingRef | None = None) -> Journey:
    main = [leg for leg in legs if leg.mode is not TransportMode.CAB]
    arrival = legs[-1].arrival
    if arrival.hour >= 22 or arrival.hour < 5:
        flags.append("late_arrival")
    if 0 <= main[0].departure.hour < 5:
        flags.append("red_eye")
    if any(_is_night_drive(leg) for leg in legs):
        flags.append("night_drive")
    route = " → ".join([main[0].origin, *[leg.destination for leg in main]])
    carriers = " + ".join(leg.carrier for leg in main)
    return Journey(id=jid, direction=direction, legs=tuple(legs),
                   total_cost=sum(leg.cost for leg in legs), main_mode=mode,
                   risk_flags=tuple(dict.fromkeys(flags)),
                   summary=f"{mode.value.title()}: {carriers} ({route})", booking_ref=ref)


NIGHT_DRIVE_MIN_MINUTES = 90


def _is_night_drive(leg: Leg) -> bool:
    """A long road transfer with any part between 22:00 and 05:00 (tiring, riskier on hill roads)."""
    if leg.mode is not TransportMode.CAB or leg.duration_minutes < NIGHT_DRIVE_MIN_MINUTES:
        return False
    t = leg.departure
    while t < leg.arrival:
        if t.hour >= 22 or t.hour < 5:
            return True
        t += dt.timedelta(minutes=30)
    return False


def _dedupe(journeys: list[Journey]) -> list[Journey]:
    seen: dict[str, Journey] = {}
    for j in journeys:
        if j.id not in seen or j.total_cost < seen[j.id].total_cost:
            seen[j.id] = j
    return list(seen.values())


def _comfort(j: Journey, request: TripRequest) -> float:
    main = [leg for leg in j.legs if leg.mode is not TransportMode.CAB]
    if j.main_mode is TransportMode.FLIGHT:
        base = 82
    elif j.main_mode is TransportMode.TRAIN:
        base = CLASS_COMFORT.get(main[0].booking_class, 60)
    else:
        base = BUS_COMFORT.get(BusType(main[0].booking_class), 40)
    flags = set(j.risk_flags)
    vulnerable = request.travellers.children or request.travellers.seniors
    penalties = {
        "self_transfer": 15, "connection": 8, "red_eye": 12, "late_arrival": 8, "rac": 15,
        "non_ac": 10, "overnight": 20 if vulnerable else 8,
        "night_drive": 25 if vulnerable else 12,
    }
    score = base - sum(p for f, p in penalties.items() if f in flags)
    score -= (1 - j.min_confirm_probability) * 60
    if vulnerable and main[0].booking_class == "SL":
        score -= 12
    return max(score, 0)


def _score(journeys: list[Journey], request: TripRequest) -> list[Journey]:
    if not journeys:
        return []
    cheapest = min(j.total_cost for j in journeys) or 1
    fastest = min(j.door_to_door_minutes for j in journeys) or 1
    wc, wt, wf = STYLE_WEIGHTS[request.preferences.style]
    preferred = set(request.preferences.preferred_modes)
    out = []
    for j in journeys:
        cost_s = 100 * cheapest / max(j.total_cost, 1)
        time_s = 100 * fastest / max(j.door_to_door_minutes, 1)
        score = wc * cost_s + wt * time_s + wf * _comfort(j, request)
        if j.main_mode in preferred:
            score += 10
        out.append(j.model_copy(update={"score": round(min(score, 100), 1)}))
    return sorted(out, key=lambda j: -j.score)


def _diverse_top(journeys: list[Journey], n: int) -> list[Journey]:
    """Top by score, but keep the best option of every mode so trade-offs stay visible."""
    picked: list[Journey] = []
    for mode in TransportMode:
        best = next((j for j in journeys if j.main_mode is mode), None)
        if best:
            picked.append(best)
    for j in journeys:
        if len(picked) >= n:
            break
        if j not in picked:
            picked.append(j)
    return sorted(picked, key=lambda j: -j.score)


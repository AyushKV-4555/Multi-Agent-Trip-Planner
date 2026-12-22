"""Response shapes for the web UI: the turn result plus what the map needs."""

import datetime as dt

from pydantic import BaseModel, Field

from app.domain.plan import ActivityKind, TripPlan
from app.graph.context import PlannerContext
from app.graph.planner import TurnResult


class Point(BaseModel):
    name: str
    lat: float
    lon: float


class Stop(Point):
    day: int
    date: dt.date
    order: int
    start: dt.datetime
    category: str | None = None


class HotelPoint(Point):
    stars: int
    area: str


class MapView(BaseModel):
    origin: Point
    destination: Point
    hotel: HotelPoint | None = None
    stops: list[Stop] = Field(default_factory=list)


class TurnView(TurnResult):
    map: MapView | None = None


def map_view(plan: TripPlan | None, ctx: PlannerContext) -> MapView | None:
    if plan is None or not plan.request.destination_city_id or not plan.request.origin_city_id:
        return None
    places = ctx.providers.places
    o, d = places.city(plan.request.origin_city_id), places.city(plan.request.destination_city_id)
    by_id = {a.id: a for a in ctx.attractions.for_city(d.id)}
    stops = []
    for day_no, day in enumerate(plan.days, 1):
        order = 0
        for act in day.activities:
            a = by_id.get(act.attraction_id) if act.kind is ActivityKind.ATTRACTION else None
            if a is None:
                continue
            order += 1
            stops.append(Stop(name=a.name, lat=a.location.lat, lon=a.location.lon, day=day_no,
                              date=day.date, order=order, start=act.start, category=act.category))
    hotel = None
    if plan.stay:
        h = plan.stay.hotel
        hotel = HotelPoint(name=h.name, lat=h.location.lat, lon=h.location.lon, stars=h.stars,
                           area=h.area_name)
    return MapView(origin=Point(name=o.name, lat=o.location.lat, lon=o.location.lon),
                   destination=Point(name=d.name, lat=d.location.lat, lon=d.location.lon),
                   hotel=hotel, stops=stops)


def turn_view(result: TurnResult, ctx: PlannerContext) -> TurnView:
    return TurnView(**dict(result), map=map_view(result.plan, ctx))

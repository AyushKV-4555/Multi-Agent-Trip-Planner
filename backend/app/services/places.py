"""In-memory directory of static places (cities, areas, airports, stations, gateways).

This data is small and read on nearly every request, so it is loaded once at startup.
"""

from dataclasses import dataclass, field

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db import models as m
from app.domain.common import Coordinates
from app.domain.geo import (
    Airport,
    AirportSize,
    Area,
    City,
    CityResolution,
    CityTier,
    Gateway,
    GatewayKind,
    Station,
    Terrain,
)
from app.services.geo import CityResolver

# Season profiles that describe business/plains cities rather than leisure destinations.
NON_LEISURE_SEASONS = {"general", "plains_north", "plains_east", "plains_west"}
TIER_POPULARITY = {CityTier.METRO: 1.05, CityTier.LARGE: 1.05, CityTier.MEDIUM: 1.0,
                   CityTier.SMALL: 0.97}


@dataclass
class PlaceDirectory:
    cities: dict[str, City]
    areas: dict[int, Area]
    airports: dict[str, Airport]
    stations: dict[str, Station]
    gateways: dict[str, list[Gateway]]
    resolver: CityResolver = field(init=False)
    _served_city: dict[str, str] = field(init=False, default_factory=dict)

    def __post_init__(self) -> None:
        self.resolver = CityResolver(self.cities.values())
        # Which city does each airport/station mainly serve? Own city, else nearest by road.
        best: dict[str, tuple[int, str]] = {}
        for city_id, gws in self.gateways.items():
            for g in gws:
                score = -1 if g.is_own else g.road_km
                if g.code not in best or score < best[g.code][0]:
                    best[g.code] = (score, city_id)
        self._served_city = {code: cid for code, (_, cid) in best.items()}

    # ------------------------------------------------------------------ loading

    @classmethod
    async def load(cls, session_factory: async_sessionmaker[AsyncSession]) -> "PlaceDirectory":
        async with session_factory() as s:
            cities = (await s.scalars(select(m.CityRow))).all()
            areas = (await s.scalars(select(m.AreaRow))).all()
            airports = (await s.scalars(select(m.AirportRow))).all()
            stations = (await s.scalars(select(m.StationRow))).all()
            gw_rows = (await s.scalars(select(m.CityGatewayRow))).all()

        airport_names = {a.code: a.name for a in airports}
        station_names = {st.code: st.name for st in stations}
        gateways: dict[str, list[Gateway]] = {}
        for g in sorted(gw_rows, key=lambda g: (g.city_id, not g.is_own, g.road_km)):
            names = airport_names if g.kind == GatewayKind.AIRPORT else station_names
            gateways.setdefault(g.city_id, []).append(Gateway(
                kind=GatewayKind(g.kind), code=g.code, name=names.get(g.code, g.code),
                road_km=g.road_km, drive_minutes=g.drive_minutes, is_own=g.is_own))

        return cls(
            cities={c.id: City(
                id=c.id, name=c.name, state=c.state, location=Coordinates(lat=c.lat, lon=c.lon),
                tier=CityTier(c.tier), terrain=Terrain(c.terrain), tags=tuple(c.tags),
                season=c.season, cost_index=c.cost_index, aliases=tuple(c.aliases),
                airport_code=c.airport_code, station_code=c.station_code) for c in cities},
            areas={a.id: Area(id=a.id, city_id=a.city_id, name=a.name,
                              location=Coordinates(lat=a.lat, lon=a.lon), tags=tuple(a.tags))
                   for a in areas},
            airports={a.code: Airport(code=a.code, name=a.name, city_id=a.city_id,
                                      location=Coordinates(lat=a.lat, lon=a.lon),
                                      size=AirportSize(a.size)) for a in airports},
            stations={st.code: Station(code=st.code, name=st.name, city_id=st.city_id,
                                       location=Coordinates(lat=st.lat, lon=st.lon))
                      for st in stations},
            gateways=gateways,
        )

    # ------------------------------------------------------------------ lookups

    def resolve_city(self, text: str) -> CityResolution:
        return self.resolver.resolve(text)

    def city(self, city_id: str) -> City | None:
        return self.cities.get(city_id)

    def gateways_for(self, city_id: str, kind: GatewayKind | None = None) -> list[Gateway]:
        return [g for g in self.gateways.get(city_id, []) if kind is None or g.kind == kind]

    def areas_in(self, city_id: str) -> list[Area]:
        return [a for a in self.areas.values() if a.city_id == city_id]

    def served_city(self, gateway_code: str) -> City | None:
        """The city an airport/station mainly serves (Bagdogra -> Darjeeling, KUU -> Manali)."""
        cid = self._served_city.get(gateway_code)
        return self.cities.get(cid) if cid else None

    def route_demand_profile(self, origin_city: City | None, dest_city: City | None
                             ) -> tuple[str, float]:
        """(season profile, popularity) for a route: the leisure end drives demand."""
        cities = [c for c in (dest_city, origin_city) if c is not None]
        if not cities:
            return "general", 1.0
        leisure = [c for c in cities if c.season not in NON_LEISURE_SEASONS]
        driver = leisure[0] if leisure else cities[0]
        return driver.season, TIER_POPULARITY[driver.tier]

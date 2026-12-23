"""Stay agent: shortlist hotels that fit the group, style, preferences and sights."""

import datetime as dt
import logging
from statistics import median

from pydantic import BaseModel, Field

from app.domain.common import Coordinates
from app.domain.plan import StayChoice
from app.domain.stay import HotelOffer, HotelSearchQuery, HotelSort, RoomOffer
from app.domain.trip import DietaryPreference, TravelStyle, TripRequest
from app.providers.base import ProviderError
from app.providers.registry import Providers
from app.services.costs import rooms_needed
from app.services.geo import haversine_km

log = logging.getLogger(__name__)

STAR_RANGE = {TravelStyle.BUDGET: (1, 3), TravelStyle.COMFORT: (3, 4), TravelStyle.LUXURY: (4, 5)}
MAX_CANDIDATES = 10


class StayRelaxation(BaseModel):
    stars_down: int = Field(default=0, ge=0, le=3, description="Widen the star range downwards")
    drop_area_preference: bool = False
    # Constraints relative to a proposed plan ("cheaper hotel", "a better one", "another one").
    max_total: int | None = Field(default=None, description="Stay must cost less than this")
    min_stars: int | None = Field(default=None, description="Raise the star floor")
    min_rating: float | None = None
    exclude_hotel_ids: list[int] = Field(default_factory=list)


class StayOutcome(BaseModel):
    candidates: list[StayChoice] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)


def star_range(request: TripRequest, relax: StayRelaxation) -> tuple[int, int]:
    lo, hi = STAR_RANGE[request.preferences.style]
    if request.preferences.min_hotel_stars:
        lo = max(lo, request.preferences.min_hotel_stars)
        hi = max(hi, lo)
    lo = max(1, lo - relax.stars_down)
    if relax.min_stars:
        lo = max(lo, relax.min_stars)
        hi = max(hi, lo)
    if relax.max_total:  # cheaper: allow going below the style's usual range
        lo = max(1, lo - 1)
    return lo, hi


class StayAgent:
    def __init__(self, providers: Providers) -> None:
        self._p = providers

    async def find(self, request: TripRequest, focus: Coordinates | None,
                   relax: StayRelaxation) -> StayOutcome:
        nights = request.nights or 0
        if nights == 0:
            return StayOutcome(notes=["Same-day trip: no hotel needed."])
        rooms = rooms_needed(request.travellers)
        lo, hi = star_range(request, relax)
        tags = () if relax.drop_area_preference else tuple(request.preferences.hotel_area_tags)
        base = dict(city_id=request.destination_city_id, check_in=request.start_date,
                    check_out=request.end_date, guests=request.travellers.total, rooms=rooms,
                    min_stars=lo, area_tags=tags, near=focus, limit=25)
        notes: list[str] = []
        offers: dict[str, HotelOffer] = {}
        try:
            await self._search(base, hi, offers, notes)
            if not offers and rooms < request.travellers.total:
                # Family rooms go first in peak weeks; one more ordinary room usually works,
                # as a booking site would offer.
                await self._search({**base, "rooms": rooms + 1}, hi, offers, notes)
                if offers:
                    notes.append(f"No single room for all {request.travellers.total} of you is "
                                 f"free, so these are {rooms + 1} rooms.")
        except ProviderError as e:
            return StayOutcome(notes=[f"Hotel search failed: {e}"])

        if not offers:
            notes.append(f"No {lo}-{hi} star properties available"
                         + (f" in areas tagged {list(tags)}" if tags else "") + ".")
            return StayOutcome(notes=list(dict.fromkeys(notes)))

        choices = [self._choice(o, request, focus) for o in offers.values()]
        constrained = [c for c in choices if _meets(c, relax)]
        if constrained:
            choices = constrained
        else:  # keep the current options rather than failing the whole plan
            notes.append("No other hotel matches that change, so the hotel options are unchanged.")
        candidates = _score(choices, request, focus)
        candidates.sort(key=lambda c: -c.score)
        return StayOutcome(candidates=candidates[:MAX_CANDIDATES], notes=list(dict.fromkeys(notes)))

    async def _search(self, base: dict, hi: int, offers: dict[str, HotelOffer],
                      notes: list[str]) -> None:
        for sort in (HotelSort.PRICE, HotelSort.RATING):
            r = await self._p.hotels.search(HotelSearchQuery(**base, sort=sort))
            notes += r.notes
            offers.update({o.offer_id: o for o in r.items if o.hotel.stars <= hi})

    @staticmethod
    def _choice(o: HotelOffer, request: TripRequest, focus) -> StayChoice:
        # Budget travellers take the cheapest rate; others keep flexibility (refundable).
        want_refundable = request.preferences.style is not TravelStyle.BUDGET
        rooms_sorted = sorted(o.rooms_offers, key=lambda r: r.total_price)
        room: RoomOffer = next((r for r in rooms_sorted if r.refundable == want_refundable),
                               rooms_sorted[0])
        return StayChoice(offer_id=f"{o.offer_id}|{room.room_type_id}|{'R' if room.refundable else 'N'}",
                          hotel=o.hotel, room=room, rooms=o.rooms, check_in=o.check_in,
                          check_out=o.check_out, total_cost=room.total_price)


def _score(cands: list[StayChoice], request: TripRequest, focus: Coordinates | None
           ) -> list[StayChoice]:
    per_night = [c.total_cost / c.rooms / max(c.nights, 1) for c in cands]
    med = median(per_night)
    tags = set(request.preferences.hotel_area_tags)
    veg = request.preferences.diet in (DietaryPreference.VEGETARIAN, DietaryPreference.VEGAN,
                                       DietaryPreference.JAIN)
    value_weight = {TravelStyle.BUDGET: 35, TravelStyle.COMFORT: 22, TravelStyle.LUXURY: 8}[
        request.preferences.style]
    scored = []
    for i, c in enumerate(cands):
        h = c.hotel
        score = (h.rating - 3) * 25                               # 3.0 -> 0, 5.0 -> 50
        score += value_weight * (med / max(per_night[i], 1) - 1)  # cheaper than median -> bonus
        if focus:
            km = haversine_km(focus.lat, focus.lon, h.location.lat, h.location.lon)
            score += max(0, 15 - 2.5 * km)                        # close to the sights
        if tags & set(h.area_tags):
            score += 10
        if veg and "pure_veg" in h.amenities:
            score += 6
        if c.room.breakfast_included:
            score += 4
        if request.preferences.style is TravelStyle.LUXURY:
            score += h.stars * 4
        scored.append(c.model_copy(update={"score": round(max(0.0, min(score + 30, 100)), 1)}))
    return scored


def _meets(c: StayChoice, relax: StayRelaxation) -> bool:
    return ((relax.max_total is None or c.total_cost < relax.max_total)
            and (relax.min_rating is None or c.hotel.rating >= relax.min_rating)
            and c.hotel.id not in relax.exclude_hotel_ids)


def stay_cost_from(choice: StayChoice, check_in: dt.date) -> int:
    """Cost if the stay starts later than booked (overnight journey arriving next day)."""
    offset = (check_in - choice.check_in).days
    nightly = choice.room.nightly_prices[max(offset, 0):]
    return sum(nightly) * choice.rooms

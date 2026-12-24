"""Mock hotel supplier: ten deterministic hotels per city, ranked for a group's needs."""

import datetime as dt
import math
import random
import re

from app.schemas import HotelOption
from app.services.cities import City

NAMES = {
    "budget": ["{area} Inn", "Hotel Sai Residency", "Comfort Stay {area}", "Backpackers Nest {city}",
               "Green Leaf Lodge", "Hotel Shanti Palace"],
    "mid": ["The {area} Grand", "Hotel {city} Heritage", "Palm Court Hotel", "Lotus Suites {area}",
            "Silver Oak Hotel", "The Banyan Retreat"],
    "luxury": ["The {city} Palace", "Saffron Crest Resort & Spa", "Amber Bay Resort", "The Grand Meridian"],
}
PRICE = {"budget": (1100, 2400), "mid": (2800, 5800), "luxury": (8000, 17000)}
RATING = {"budget": (3.4, 4.2), "mid": (3.9, 4.5), "luxury": (4.4, 4.9)}
STARS = {"budget": 2, "mid": 3, "luxury": 5}
TIERS = ["budget"] * 4 + ["mid"] * 4 + ["luxury"] * 2

# What people ask for, mapped to hotel tags/amenities.
PREFERENCE_WORDS = {
    "pool": "pool", "swimming": "pool", "breakfast": "breakfast", "budget": "budget", "cheap": "budget",
    "sasta": "budget", "luxury": "luxury", "premium": "luxury", "family": "family", "kids": "family",
    "child": "family", "beach": "beach", "sea": "beach", "view": "view", "mountain": "view",
    "central": "central", "market": "central", "spa": "spa", "parking": "parking", "gym": "gym",
}


def city_hotels(city: City, check_in: dt.date) -> list[HotelOption]:
    rng = random.Random(f"hotels:{city.id}")
    season = 1.2 if check_in.month in (12, 1) or (check_in.month == 5 and city.terrain in ("hill", "mountain")) else 1.0
    used: set[str] = set()
    hotels = []
    for i, tier in enumerate(TIERS):
        area = city.areas[i % len(city.areas)]
        name = next(n for n in rng.sample(NAMES[tier], len(NAMES[tier]))
                    if n.format(area=area, city=city.name) not in used).format(area=area, city=city.name)
        used.add(name)
        amenities = ["wifi"]
        amenities += [a for a, p in (("breakfast", 0.6), ("parking", 0.6), ("restaurant", 0.7)) if rng.random() < p]
        if tier != "budget":
            amenities += [a for a, p in (("pool", 0.5 if tier == "mid" else 0.9), ("gym", 0.5)) if rng.random() < p]
        if tier == "luxury":
            amenities += ["spa", "breakfast"] if "breakfast" not in amenities else ["spa"]
        max_guests = rng.choice([2, 2, 3]) if tier == "budget" else rng.choice([2, 3, 4])
        tags = [tier]
        if max_guests >= 3:
            tags.append("family")
        if i % len(city.areas) == 0:
            tags.append("central")
        if city.terrain == "coastal" or "beach" in city.tags:
            tags.append("beach")
        if city.terrain in ("hill", "mountain"):
            tags.append("view")
        low, high = PRICE[tier]
        hotels.append(HotelOption(
            id=f"{city.id}-h{i + 1}", name=name, city=city.id, area=area,
            rating=round(rng.uniform(*RATING[tier]), 1), stars=STARS[tier], tier=tier,
            price_per_night=int(round(rng.uniform(low, high) * city.cost_index * season / 50) * 50),
            max_guests=max_guests, rooms=1, amenities=sorted(set(amenities)), tags=tags))
    return hotels


def wanted_tags(preferences: list[str]) -> set[str]:
    words = re.findall(r"[a-z]+", " ".join(preferences).lower())
    return {PREFERENCE_WORDS[w] for w in words if w in PREFERENCE_WORDS}


def search(city: City, check_in: dt.date, travellers: int,
           preferences: list[str], max_per_night: int | None = None, limit: int = 5) -> list[HotelOption]:
    """Best hotels for this group: rating, matching preferences, and fitting the budget share.

    `rooms` is set per hotel from its room size, and prices stay per room per night.
    """
    wanted = wanted_tags(preferences)
    scored = []
    for h in city_hotels(city, check_in):
        h.rooms = math.ceil(travellers / h.max_guests)
        # Value for money: rating counts, but so does price (₹1,000/night costs 2 points).
        score = h.rating * 20 - h.price_per_night / 500 + 12 * len(wanted & (set(h.tags) | set(h.amenities)))
        if max_per_night is not None and h.price_per_night * h.rooms > max_per_night:
            score -= 40  # still shown if nothing else fits, but sinks below affordable ones
        scored.append((score, h))
    scored.sort(key=lambda s: (-s[0], s[1].price_per_night))
    return [h for _, h in scored[:limit]]


def all_for(city: City, check_in: dt.date, travellers: int) -> list[HotelOption]:
    """Every hotel in the city with rooms set, for the budget optimiser."""
    hotels = city_hotels(city, check_in)
    for h in hotels:
        h.rooms = math.ceil(travellers / h.max_guests)
    return hotels

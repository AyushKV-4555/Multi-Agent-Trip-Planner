"""Generate hotels and room types for every city.

Names are fictional on purpose so nobody mistakes synthetic prices for a real property's.
Each city gets a spread of star ratings, at least one property per area, and properties
that fit the area (hostels near backpacker areas, resorts on beaches, a houseboat on the
backwaters, desert camps on the dunes).
"""

import datetime as dt
import random

from app.data.generator.reference import RefArea, RefCity, Reference
from app.domain.geo import Terrain

HOTELS_PER_TIER = {"metro": 18, "large": 15, "medium": 12, "small": 10}
STAR_WEIGHTS = {
    "metro": {1: 0.08, 2: 0.17, 3: 0.32, 4: 0.25, 5: 0.18},
    "large": {1: 0.10, 2: 0.20, 3: 0.33, 4: 0.24, 5: 0.13},
    "medium": {1: 0.10, 2: 0.25, 3: 0.35, 4: 0.20, 5: 0.10},
    "small": {1: 0.12, 2: 0.28, 3: 0.35, 4: 0.18, 5: 0.07},
}
BASE_NIGHTLY = {1: 1000, 2: 1700, 3: 3000, 4: 5800, 5: 11500}
ROOMS_RANGE = {1: (8, 20), 2: (15, 35), 3: (25, 70), 4: (40, 120), 5: (60, 200)}

WORDS = [
    "Sagar", "Aranya", "Kesar", "Neel", "Shanti", "Utsav", "Tara", "Mayur", "Chandan", "Kamal",
    "Sitara", "Basera", "Amrit", "Vasant", "Megh", "Surya", "Prithvi", "Ananda", "Kaveri",
    "Ganga", "Indra", "Hira", "Moti", "Saffron", "Lotus", "Banyan", "Peacock", "Monsoon",
    "Sandal", "Jasmine", "Tulsi", "Akash", "Dhara", "Kiran", "Navrang", "Rangoli", "Suvarna",
    "Vatika", "Nilaya", "Kalpa", "Ashoka", "Mahua", "Chinar", "Deodar", "Coral", "Teak",
]

BUDGET_TAGS = {"budget", "backpacker", "near_station", "central"}
UPSCALE_TAGS = {"upscale", "beach", "lake", "resort", "scenic", "heritage", "sea_view",
                "waterfront", "mountain_view", "tea_estates", "coffee_estates", "fort_view"}
VEG_CITIES = {"rishikesh", "varanasi", "amritsar"}

# property type -> [(room name, occupancy, price multiplier, share of rooms)]
ROOM_TEMPLATES: dict[str, list[tuple[str, int, float, float]]] = {
    "hostel": [("Dorm Bed", 1, 0.35, 0.7), ("Private Room", 2, 1.0, 0.3)],
    "guest_house": [("Standard Room", 2, 1.0, 0.7), ("Family Room", 4, 1.5, 0.3)],
    "hotel_low": [("Standard Room", 2, 1.0, 0.7), ("Family Room", 4, 1.5, 0.3)],
    "hotel_3": [("Standard Room", 2, 1.0, 0.55), ("Deluxe Room", 2, 1.3, 0.35),
                ("Family Suite", 4, 1.7, 0.1)],
    "hotel_4": [("Deluxe Room", 2, 1.0, 0.6), ("Premium Room", 3, 1.35, 0.3),
                ("Suite", 4, 2.2, 0.1)],
    "hotel_5": [("Deluxe Room", 2, 1.0, 0.6), ("Club Room", 2, 1.5, 0.3), ("Suite", 4, 2.6, 0.1)],
    "resort": [("Cottage", 2, 1.0, 0.55), ("View Room", 2, 1.35, 0.35), ("Villa", 4, 2.4, 0.1)],
    "heritage": [("Heritage Room", 2, 1.0, 0.75), ("Royal Suite", 3, 2.0, 0.25)],
    "houseboat": [("1-Bedroom Houseboat", 2, 1.0, 0.6), ("2-Bedroom Houseboat", 4, 1.7, 0.4)],
    "camp": [("Swiss Tent", 2, 1.0, 0.7), ("Luxury Tent", 3, 1.6, 0.3)],
}


def _stars(rng: random.Random, tier: str) -> int:
    w = STAR_WEIGHTS[tier]
    return rng.choices(list(w), weights=list(w.values()))[0]


def _area_for(rng: random.Random, areas: tuple[RefArea, ...], stars: int) -> int:
    def fit(a: RefArea) -> float:
        tags = set(a.tags)
        if stars <= 2:
            return 3.0 if tags & BUDGET_TAGS else 0.5
        if stars >= 4:
            return 3.0 if tags & UPSCALE_TAGS else 0.7
        return 1.0
    return rng.choices(range(len(areas)), weights=[fit(a) for a in areas])[0]


def _property_type(rng: random.Random, city: RefCity, area: RefArea, stars: int,
                   used: set[str]) -> str:
    tags = set(area.tags)
    if "houseboat" in tags and "houseboat" not in used and stars >= 3:
        return "houseboat"
    if "camps" in tags and stars <= 4:
        return "camp"
    if stars == 1:
        return "hostel" if tags & {"backpacker", "budget"} and rng.random() < 0.6 else "guest_house"
    if stars == 2 and rng.random() < 0.3:
        return "guest_house"
    if stars >= 4 and city.season in ("heritage_rajasthan", "desert") and rng.random() < 0.5:
        return "heritage"
    if stars >= 4 and tags & {"beach", "resort", "scenic", "tea_estates", "coffee_estates",
                              "backwaters", "snow"}:
        return "resort" if rng.random() < 0.7 else "hotel"
    return "hotel"


def _name(rng: random.Random, ptype: str, stars: int, city: RefCity, area: RefArea,
          word: str) -> str:
    beachy = "beach" in area.tags
    hilly = city.terrain in (Terrain.HILL, Terrain.MOUNTAIN)
    options = {
        "hostel": [f"{word} Backpackers Hostel", f"The {word} Hostel"],
        "guest_house": [f"{word} Guest House", f"{word} Homestay"],
        "houseboat": [f"{word} Houseboats"],
        "camp": [f"{word} Desert Camp", f"{word} Dunes Camp"],
        "heritage": [f"{word} Haveli", f"{word} Garh Heritage Hotel"],
        "resort": [f"{word} Beach Resort"] if beachy else (
            [f"{word} Valley Resort", f"{word} Hill Resort"] if hilly else [f"{word} Resort & Spa"]),
    }.get(ptype)
    if options is None:
        options = {
            1: [f"Hotel {word}", f"{word} Lodge"],
            2: [f"Hotel {word}", f"{word} Inn", f"{word} Stay", f"Hotel {word} Palace"],
            3: [f"{word} Residency", f"Hotel {word} Grand", f"{word} Comforts", f"{word} Plaza",
                f"Hotel {word} International", f"The {word} House", f"{word} Park Hotel"],
            4: [f"The {word} Suites", f"{word} Regency", f"{word} Business Hotel",
                f"{area.name} {word} Hotel", f"The {word} Crest"],
            5: [f"The {word} Grand", f"{word} Signature", f"The {word} Retreat & Spa",
                f"The {word} Pavilion"],
        }[stars]
    return rng.choice(options)


def _amenities(rng: random.Random, city: RefCity, area: RefArea, stars: int,
               ptype: str) -> list[str]:
    hilly = city.terrain in (Terrain.HILL, Terrain.MOUNTAIN)
    a = {"wifi"}
    if stars >= 2:
        a |= {"24h_front_desk"}
        if not hilly:
            a.add("ac")
    if stars >= 3:
        a |= {"restaurant", "room_service"}
        if rng.random() < 0.6:
            a.add("parking")
    if stars >= 4:
        a |= {"gym", "laundry"}
        a |= {x for x, p in (("bar", 0.6), ("pool", 0.5), ("airport_shuttle", 0.3))
              if rng.random() < p}
    if stars == 5:
        a |= {"pool", "spa", "bar", "concierge"}
        if rng.random() < 0.6:
            a.add("airport_shuttle")
    tags = set(area.tags)
    if "beach" in tags and stars >= 3 and rng.random() < 0.75:
        a.add("beach_access")
    if "lake" in tags:
        a.add("lake_view")
    if hilly:
        a.add("heater")
        if rng.random() < 0.6:
            a.add("mountain_view")
    if "family" in tags and stars >= 4:
        a.add("kids_club")
    if stars >= 3 and rng.random() < 0.5 or stars == 5:
        a.add("wheelchair_accessible")
    if rng.random() < 0.1:
        a.add("pet_friendly")
    if city.id in VEG_CITIES and ("restaurant" in a or rng.random() < 0.5):
        a.add("pure_veg")
    if ptype == "hostel":
        a |= {"common_kitchen", "lockers"}
    return sorted(a)


# Extension pass (generator v3): more properties in small and medium towns, where 10-12 hotels
# sold out too easily in peak weeks (real hill and beach towns have hundreds).
EXTRA_HOTELS_PER_TIER = {"small": 8, "medium": 5}


def build_hotels(rng: random.Random, ref: Reference, area_ids: dict[tuple[str, str], int],
                 hotel_id: int = 1, room_id: int = 1, counts: dict[str, int] | None = None,
                 taken: dict[str, list[str]] | None = None) -> tuple[list[dict], list[dict]]:
    """`counts`: hotels per city id (default: by tier). `taken`: existing names per city, whose
    words are not reused."""
    hotels: list[dict] = []
    rooms: list[dict] = []

    for city in ref.cities:
        n = counts[city.id] if counts is not None else HOTELS_PER_TIER[city.tier]
        if n == 0:
            continue
        star_list = [_stars(rng, city.tier) for _ in range(n)]
        n_areas = min(len(city.areas), n)
        # One hotel per area first, matched to the area's character...
        for i, area in enumerate(city.areas[:n_areas]):
            tags = set(area.tags)
            if tags & BUDGET_TAGS and not tags & UPSCALE_TAGS:
                star_list[i] = min(star_list[i], 3)
            elif tags & UPSCALE_TAGS:
                star_list[i] = max(star_list[i], 3)
        # ...then guarantee a budget and an upscale option in every city...
        if min(star_list) > 2:
            star_list[n_areas] = rng.choice([1, 2])
        if max(star_list) < 4:
            star_list[n_areas + 1] = 4 if city.tier == "small" else 5
        # ...and place the remaining hotels in areas that suit their star rating.
        area_idx = list(range(n_areas))
        for stars in star_list[n_areas:]:
            area_idx.append(_area_for(rng, city.areas, stars))

        used = (taken or {}).get(city.id, [])
        words = rng.sample([w for w in WORDS if not any(w in name for name in used)], n)
        used_types: set[str] = set()
        for stars, ai, word in zip(star_list, area_idx, words, strict=True):
            area = city.areas[ai]
            ptype = _property_type(rng, city, area, stars, used_types)
            used_types.add(ptype)
            area_mult = (1.15 if set(area.tags) & UPSCALE_TAGS else 1.0) * (
                0.85 if set(area.tags) & {"budget", "backpacker"} else 1.0)
            hotel_base = (BASE_NIGHTLY[stars] * city.cost_index * area_mult
                          * rng.uniform(0.85, 1.2))
            if ptype == "hostel":
                hotel_base *= 1.4
            rating = round(min(4.9, max(2.5, 2.9 + stars * 0.32 + rng.uniform(-0.35, 0.35))), 1)
            check_in = dt.time(13 if ptype == "hostel" else (12 if stars <= 2 else 14))
            check_out = dt.time(11 if stars <= 3 else 12)
            hotels.append({
                "id": hotel_id, "city_id": city.id, "area_id": area_ids[(city.id, area.name)],
                "name": _name(rng, ptype, stars, city, area, word), "property_type": ptype,
                "stars": stars, "rating": rating,
                "review_count": int(rng.uniform(40, 600) * (1 + stars * 0.8)),
                "lat": round(area.lat + rng.uniform(-0.006, 0.006), 5),
                "lon": round(area.lon + rng.uniform(-0.006, 0.006), 5),
                "amenities": _amenities(rng, city, area, stars, ptype),
                "check_in_time": check_in, "check_out_time": check_out,
                "description": f"{stars}-star {ptype.replace('_', ' ')} in {area.name}, "
                               f"{city.name}. Area: {', '.join(area.tags[:3])}.",
            })

            template_key = ptype if ptype in ROOM_TEMPLATES else (
                "hotel_low" if stars <= 2 else f"hotel_{stars}")
            lo, hi = ROOMS_RANGE[stars]
            if ptype == "houseboat":
                lo, hi = 4, 10
            total = rng.randint(lo, hi)
            free_hours = 24 if ptype in ("hostel", "guest_house") else rng.choice(
                [24, 48, 72] if stars < 5 else [48, 72])
            breakfast_p = {1: 0.1, 2: 0.2, 3: 0.3, 4: 0.5, 5: 0.6}[stars]
            for name, occ, mult, share in ROOM_TEMPLATES[template_key]:
                rooms.append({
                    "id": room_id, "hotel_id": hotel_id, "name": name, "max_occupancy": occ,
                    "total_rooms": max(1, round(total * share)),
                    "base_price": int(round(hotel_base * mult, -1) // 50 * 50 or 50),
                    "breakfast_included": rng.random() < breakfast_p,
                    "free_cancel_hours": free_hours,
                })
                room_id += 1
            hotel_id += 1
    return hotels, rooms

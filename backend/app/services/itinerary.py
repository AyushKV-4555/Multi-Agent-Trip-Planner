"""Inputs for the LLM itinerary writer, plus a no-LLM fallback so a plan never comes back empty."""

import datetime as dt

from app.knowledge import DAYS, Passage, attractions
from app.schemas import Activity, DayPlan, HotelOption, Itinerary, TransportOption, TripDetails, Weather
from app.services.cities import City


def facts(d: TripDetails, origin: City, dest: City, outbound: TransportOption, inbound: TransportOption,
          hotel: HotelOption, weather: Weather, notes: list[Passage], feedback: str = "") -> dict:
    """Everything the prompt needs, as plain text."""
    if weather.available:
        weather_text = "\n".join(f"- {w.date:%a %d %b}: {w.summary}, {w.temp_min_c:.0f}–{w.temp_max_c:.0f}°C, "
                                 f"rain chance {w.rain_chance:.0%}" for w in weather.days)
    else:
        weather_text = "Not available."
    sights = []
    for a in attractions(dest.id):
        closed = ", ".join(DAYS[i] for i in a.get("closed_days") or [])
        sights.append(f"- {a['name']} ({a['category']}, {'indoor' if a['indoor'] else 'outdoor'}): "
                      f"{a['open']}–{a['close']}{', closed ' + closed if closed else ''}, "
                      f"₹{a['fee']}, ~{a['duration_min']} min, best {a['best_time']}")
    return {
        "travellers": d.travellers, "origin": origin.name, "destination": dest.name,
        "start": d.start_date.isoformat(), "end": d.end_date.isoformat(), "days": d.nights + 1,
        "arrival": f"{outbound.arrive:%a %d %b %H:%M} at {outbound.to_point}",
        "departure": f"{inbound.depart:%a %d %b %H:%M} from {inbound.from_point}",
        "hotel": f"{hotel.name}, {hotel.area}",
        "interests": ", ".join(d.interests) or "general sightseeing",
        "preferences": ", ".join(d.preferences) or "none",
        "weather": weather_text,
        "sights": "\n".join(sights) or "No curated list: rely on the guide notes.",
        "notes": "\n\n".join(p.text for p in notes) or "None.",
        "feedback": f"\nA previous draft had problems. Fix these:\n{feedback}" if feedback else "",
    }


def _fits(a: dict, date: dt.date, slot: str) -> bool:
    """Open that weekday, and open from the slot until the visit is over."""
    start = dt.datetime.strptime(slot, "%H:%M")
    end = (start + dt.timedelta(minutes=min(a["duration_min"], 180))).strftime("%H:%M")
    return date.weekday() not in (a.get("closed_days") or []) and a["open"] <= slot and end <= a["close"]


def fallback(d: TripDetails, dest: City, outbound: TransportOption, inbound: TransportOption) -> Itinerary:
    """Simple plan from the curated sights when the model is unavailable: must-sees first,
    two or three a day, never on a closing day, lighter first and last days."""
    pool = sorted(attractions(dest.id), key=lambda a: (not a.get("must_see"), a["name"]))
    days = []
    for i in range(d.nights + 1):
        date = d.start_date + dt.timedelta(days=i)
        first, last = i == 0, i == d.nights
        slots = ["17:00"] if first and outbound.arrive.hour >= 12 else ["10:00", "14:30", "17:30"]
        if last:
            slots = ["09:30"] if inbound.depart.hour >= 13 else []
        acts = []
        for slot in slots:
            pick = next((a for a in pool if _fits(a, date, slot)), None)
            if pick is None:
                break
            pool.remove(pick)
            acts.append(Activity(time=slot, title=pick["name"],
                                 details=f"{pick['category'].title()}, about {pick['duration_min']} min."
                                         + (f" Entry ₹{pick['fee']}." if pick["fee"] else "")))
        if first:
            acts.insert(0, Activity(time=f"{outbound.arrive:%H:%M}", title=f"Arrive at {outbound.to_point}",
                                    details="Check in and settle down."))
        if last:
            acts.append(Activity(time=f"{inbound.depart:%H:%M}", title=f"Depart from {inbound.from_point}",
                                 details="Reach 1–2 hours early."))
        days.append(DayPlan(day=i + 1, date=date, title="Arrival" if first else "Departure" if last else
                            f"Exploring {dest.name}", activities=acts,
                            meals=["Breakfast at the hotel", "Lunch near the sights", "Dinner at a local favourite"],
                            tip="Carry water and keep some cash for small shops."))
    return Itinerary(days=days, tips=["Itinerary drafted from the curated sights list (AI writer unavailable)."])

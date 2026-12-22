"""Developer CLI.

    python -m app.cli seed [--if-empty]         # (re)generate and load the dataset
    python -m app.cli fetch-climate             # refresh climate normals (network, slow)
    python -m app.cli resolve "banglore"
    python -m app.cli gateways manali
    python -m app.cli flights DEL GOI 2027-01-15 [-p 2]
    python -m app.cli trains NDLS MAO 2027-01-15
    python -m app.cli buses delhi manali 2027-01-15
    python -m app.cli hotels goa 2027-01-15 2027-01-18 [--tags beach] [--max 6000]
    python -m app.cli weather goa 2027-01-15 2027-01-18
    python -m app.cli fetch-guides              # refresh Wikivoyage guides (network)
    python -m app.cli index-guides              # chunk + embed guides into pgvector
    python -m app.cli kb-search "permit for nathu la" --city gangtok
    python -m app.cli chat                      # talk to the planner (needs GROQ_API_KEY)
    python -m app.cli plan "4 days in Goa from Lucknow from 15 Jan, 2 adults, 40k" -a "1"

Add --today YYYY-MM-DD to pin "today" (prices and availability depend on it).
"""

import argparse
import asyncio
import datetime as dt
import sys

import httpx

from app.config import get_settings
from app.db.session import make_engine, make_sessionmaker
from app.domain.stay import HotelSearchQuery, HotelSort
from app.domain.transport import BusSearchQuery, FlightSearchQuery, TrainSearchQuery
from app.providers.registry import build_providers
from app.services.clock import IST, Clock, FixedClock, SystemClock


def _date(s: str) -> dt.date:
    return dt.date.fromisoformat(s)


def _hm(t: dt.datetime) -> str:
    return t.strftime("%d %b %H:%M")


def _dur(minutes: int) -> str:
    return f"{minutes // 60}h{minutes % 60:02d}m"


def _print_notes(result) -> None:
    for n in result.notes:
        print(f"  note: {n}")


async def _run(args: argparse.Namespace) -> int:
    settings = get_settings()
    engine = make_engine()
    try:
        if args.cmd == "seed":
            from sqlalchemy import text

            from app.data.seed import seed_database
            if args.if_empty:  # container start-up: keep existing data (and its bookings)
                async with engine.connect() as conn:
                    fp = (await conn.execute(text(
                        "select value from dataset_meta where key = 'fingerprint'"))).scalar()
                if fp:
                    print(f"Dataset already loaded (fingerprint={fp}); skipping seed")
                    return 0
            data = await seed_database(engine, args.seed or settings.data_seed)
            print(f"Seeded dataset (seed={data.seed}, fingerprint={data.fingerprint()})")
            for k, v in data.counts().items():
                print(f"  {k:12} {v:>6}")
            if not data.climate:
                print("  warning: no climate normals; run `python -m app.cli fetch-climate`")
            return 0
        if args.cmd == "fetch-guides":
            from app.knowledge.fetch import build_guides
            print(f"Wrote {await build_guides()}")
            return 0
        if args.cmd in ("index-guides", "kb-search"):
            return await _knowledge(args, settings, make_sessionmaker(engine))
        if args.cmd == "fetch-climate":
            from app.data.climate import build_climate_normals
            print(f"Wrote {await build_climate_normals()}")
            return 0

        clock: Clock = (FixedClock(dt.datetime.combine(args.today, dt.time(9, 0), tzinfo=IST))
                        if args.today else SystemClock())
        async with httpx.AsyncClient(timeout=settings.http_timeout_seconds) as http:
            if args.cmd == "forget-profile":
                return await _forget(settings, make_sessionmaker(engine), args.user)
            if args.cmd in ("chat", "plan", "disrupt"):
                if getattr(args, "fault", None):
                    settings = settings.model_copy(update={"booking_faults": ",".join(args.fault)})
                return await _converse(args, settings, make_sessionmaker(engine), clock, http)
            if args.cmd == "trip-status":
                return await _trip_status(make_sessionmaker(engine), args.thread)
            p = await build_providers(settings, make_sessionmaker(engine), clock, http)
            return await _query(args, p)
    finally:
        await engine.dispose()


async def _query(args: argparse.Namespace, p) -> int:
    if args.cmd == "resolve":
        r = p.places.resolve_city(args.text)
        if not r.best:
            print("No match")
            return 1
        print(f"{r.best.city.name} ({r.best.city.id}) score={r.best.score} "
              f"via {r.best.matched_on!r}{'  [AMBIGUOUS]' if r.ambiguous else ''}")
        for a in r.alternatives:
            print(f"  alt: {a.city.name} score={a.score}")
        return 0

    if args.cmd == "gateways":
        for g in p.places.gateways_for(args.city):
            own = "own" if g.is_own else f"{g.road_km} km / {_dur(g.drive_minutes)} by road"
            print(f"  {g.kind:8} {g.code:5} {g.name:45} {own}")
        return 0

    if args.cmd == "flights":
        r = await p.flights.search(FlightSearchQuery(
            origin=args.origin.upper(), destination=args.dest.upper(), date=args.date,
            passengers=args.passengers))
        for it in r.items[:args.limit]:
            legs = " + ".join(f"{s.flight_no} {s.origin}-{s.destination}" for s in it.segments)
            saver = it.fares[0]
            flag = " SELF-TRANSFER" if it.self_transfer else ""
            print(f"  {legs:32} {_hm(it.departure)} -> {_hm(it.arrival)} "
                  f"{_dur(it.total_duration_minutes):>7}  ₹{saver.total_price:>7,}  "
                  f"seats {it.seats_left:>3}{flag}")
        print(f"  {len(r.items)} itineraries, {r.sold_out} sold out")
        _print_notes(r)
        return 0

    if args.cmd == "trains":
        r = await p.trains.search(TrainSearchQuery(
            origin=args.origin.upper(), destination=args.dest.upper(), date=args.date,
            passengers=args.passengers))
        for t in r.items:
            cls = "  ".join(
                f"{c.travel_class}:{c.status.value[:5]} {c.count} ₹{c.fare_per_person:,}"
                for c in t.classes)
            print(f"  {t.train_no} {t.train_name[:34]:34} {_hm(t.departure)} "
                  f"{_dur(t.duration_minutes):>7}  {cls}")
        _print_notes(r)
        return 0

    if args.cmd == "buses":
        r = await p.buses.search(BusSearchQuery(
            origin_city=args.origin, destination_city=args.dest, date=args.date,
            passengers=args.passengers))
        for b in r.items:
            print(f"  {b.operator:24} {b.bus_type.value:15} {_hm(b.departure)} "
                  f"{_dur(b.duration_minutes):>7}  ₹{b.total_price:>6,}  seats {b.seats_left}")
        _print_notes(r)
        return 0

    if args.cmd == "hotels":
        r = await p.hotels.search(HotelSearchQuery(
            city_id=args.city, check_in=args.check_in, check_out=args.check_out,
            guests=args.guests, rooms=args.rooms, max_price_per_night=args.max,
            area_tags=tuple(args.tags or ()), min_stars=args.stars, sort=HotelSort(args.sort)))
        for o in r.items:
            h, best = o.hotel, o.rooms_offers[0]
            print(f"  {h.name[:30]:30} {h.stars}* {h.rating:.1f}  {h.area_name[:18]:18} "
                  f"{best.room_name[:16]:16} ₹{best.total_price:>7,} "
                  f"{'refundable' if best.refundable else 'non-refundable'}")
        _print_notes(r)
        return 0

    if args.cmd == "weather":
        city = p.places.city(args.city)
        if city is None:
            print(f"Unknown city {args.city!r}")
            return 1
        r = await p.weather.daily(city, args.start, args.end)
        for d in r.items:
            print(f"  {d.date} {d.condition.value:14} {d.temp_min_c:>5.1f}-{d.temp_max_c:<5.1f}C "
                  f"rain {d.rain_probability:>4.0%} {d.precipitation_mm:>5.1f}mm  [{d.source.value}]")
        _print_notes(r)
        return 0
    return 2


async def _knowledge(args, settings, sessions) -> int:
    from app.knowledge.embeddings import make_embedder
    from app.knowledge.index import index_guides
    from app.knowledge.retriever import KnowledgeBase

    embedder = make_embedder(settings)
    if args.cmd == "index-guides":
        def progress(done, total):
            print(f"\r  embedded {done}/{total}", end="", flush=True)
        n = await index_guides(sessions, embedder, force=args.force, progress=progress)
        print(f"\nIndexed {n} chunks" if n else "Index already up to date (use --force)")
        return 0
    kb = KnowledgeBase(sessions, embedder, settings.kb_min_similarity)
    for p in await kb.search(args.query, [args.city] if args.city else None, k=args.k):
        flag = ("kw " if p.keyword_hit else "   ") + (f"sim {p.similarity:.2f}" if p.similarity else "")
        print(f"\n[{p.score:.4f} {flag}] {p.label}  ({'ok' if kb.relevant(p) else 'weak'})")
        print("   " + p.content[:300].replace("\n", " ") + ("…" if len(p.content) > 300 else ""))
    return 0


async def _converse(args, settings, sessions, clock, http) -> int:
    from app.graph.checkpoint import open_checkpointer
    from app.graph.context import build_context
    from app.graph.planner import STATE_TYPES, TripPlanner

    ctx = await build_context(settings, sessions, clock, http, narrate=not args.no_summary)
    async with open_checkpointer(settings, STATE_TYPES) as saver:
        planner = TripPlanner(ctx, saver)
        thread = args.thread
        if args.cmd == "disrupt":
            from app.domain.booking import Disruption
            result = await planner.notify(thread, Disruption(
                kind=args.kind, component=args.component, delay_minutes=args.delay))
            if args.trace:
                for e in result.events:
                    print(f"  · {e}")
            print(f"\nplanner>\n{result.reply}\n\n(continue with --thread {thread})")
            return 0

        async def turn(text: str) -> None:
            nonlocal thread
            result = await planner.chat(text, thread, user_id=args.user)
            thread = result.thread_id
            if args.trace:
                for e in result.events:
                    print(f"  · {e}")
            print(f"\nplanner>\n{result.reply}")

        if args.cmd == "plan":
            for text in [args.message, *args.answer]:
                print(f"\nyou> {text}")
                await turn(text)
            print(f"\n(thread {thread}; continue with --thread {thread})")
            return 0
        print("Trip planner. Type your trip; 'quit' to exit."
              + (f" Resuming thread {thread}." if thread else ""))
        while True:
            try:
                text = (await asyncio.to_thread(input, "\nyou> ")).strip()
            except (EOFError, KeyboardInterrupt):
                break
            if text.lower() in ("quit", "exit", "q"):
                break
            if text:
                await turn(text)
        print(f"(thread {thread})")
        return 0


async def _trip_status(sessions, thread: str) -> int:
    from app.booking.repository import BookingRepository
    from app.db.repositories import TripRepository
    trip = await TripRepository(sessions).by_thread(thread)
    if trip is None:
        print("No trip on that thread.")
        return 1
    repo = BookingRepository(sessions)
    print(f"Trip {trip.id}: {trip.status} (plan v{trip.current_version})")
    for b in await repo.active(trip.id):
        print(f"  {b.component:8} {b.pnr:12} {b.ticket_status or '':8} ₹{b.amount:>8,}  {b.description}")
    for p in await repo.payment_for(trip.id):
        print(f"  payment {p.id}: ₹{p.amount:,} {p.status} (refunded ₹{p.refunded:,})")
    print("Audit trail:")
    for t, d in await repo.events(trip.id):
        detail = ", ".join(f"{k}={v}" for k, v in d.items() if k != "compensations")
        print(f"  {t:22} {detail}")
    return 0


async def _forget(settings, sessions, user: str) -> int:
    from app.db.repositories import ProfileRepository
    gone = await ProfileRepository(sessions).forget(user)
    print("Deleted saved preferences." if gone else "No saved preferences for that user.")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(prog="python -m app.cli")
    parser.add_argument("--today", type=_date, help="Pin today's date (YYYY-MM-DD)")
    sub = parser.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("seed")
    s.add_argument("--seed", type=int)
    s.add_argument("--if-empty", action="store_true", help="only if no dataset is loaded yet")
    sub.add_parser("fetch-climate")
    sub.add_parser("resolve").add_argument("text")
    sub.add_parser("gateways").add_argument("city")

    for name in ("flights", "trains", "buses"):
        q = sub.add_parser(name)
        q.add_argument("origin")
        q.add_argument("dest")
        q.add_argument("date", type=_date)
        q.add_argument("-p", "--passengers", type=int, default=1)
        q.add_argument("--limit", type=int, default=15)

    h = sub.add_parser("hotels")
    h.add_argument("city")
    h.add_argument("check_in", type=_date)
    h.add_argument("check_out", type=_date)
    h.add_argument("--guests", type=int, default=2)
    h.add_argument("--rooms", type=int, default=1)
    h.add_argument("--max", type=int, help="Max price per room per night")
    h.add_argument("--stars", type=int)
    h.add_argument("--tags", nargs="*")
    h.add_argument("--sort", default="price", choices=[x.value for x in HotelSort])

    w = sub.add_parser("weather")
    w.add_argument("city")
    w.add_argument("start", type=_date)
    w.add_argument("end", type=_date)

    sub.add_parser("fetch-guides")
    sub.add_parser("index-guides").add_argument("--force", action="store_true")
    k = sub.add_parser("kb-search")
    k.add_argument("query")
    k.add_argument("--city")
    k.add_argument("-k", type=int, default=5)

    for name in ("chat", "plan"):
        c = sub.add_parser(name)
        if name == "plan":
            c.add_argument("message")
            c.add_argument("-a", "--answer", action="append", default=[],
                           help="Follow-up message(s), sent in order")
        c.add_argument("--trace", action="store_true", help="Show what each agent did")
        c.add_argument("--no-summary", action="store_true", help="Skip the LLM summary")
        c.add_argument("--thread", help="Continue an earlier conversation (survives restarts)")
        c.add_argument("--user", help="User id for saved preferences (long-term memory)")
        c.add_argument("--fault", action="append", default=[], metavar="RULE",
                       help="Inject a supplier/payment fault, e.g. payment=declined, "
                            "price:outbound=+15%%, requote:stay=sold_out, confirm:stay=error")
    sub.add_parser("forget-profile").add_argument("user")
    d = sub.add_parser("disrupt", help="Simulate a supplier event on a booked trip")
    d.add_argument("--thread", required=True)
    d.add_argument("kind", choices=["cancelled", "delayed", "waitlist_not_confirmed",
                                    "hotel_overbooked"])
    d.add_argument("component", choices=["outbound", "return", "stay"])
    d.add_argument("--delay", type=int, default=0, help="Minutes, for 'delayed'")
    d.add_argument("--trace", action="store_true")
    d.add_argument("--no-summary", action="store_true")
    sub.add_parser("trip-status", help="Bookings, payments and audit trail").add_argument(
        "--thread", required=True)

    args = parser.parse_args()
    if sys.stdout.encoding and sys.stdout.encoding.lower() != "utf-8":
        sys.stdout.reconfigure(encoding="utf-8")  # ₹ on Windows consoles
    # psycopg (Postgres checkpointer) can't use Windows' default Proactor loop.
    loop_factory = asyncio.SelectorEventLoop if sys.platform == "win32" else None
    return asyncio.run(_run(args), loop_factory=loop_factory)


if __name__ == "__main__":
    raise SystemExit(main())

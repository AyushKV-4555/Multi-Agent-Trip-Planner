"""Fetch travel guides from Wikivoyage (CC BY-SA 4.0) into data/reference/guides.json.

Run once (`python -m app.cli fetch-guides`); the JSON is committed so indexing works offline.
Only advice-type sections are kept (getting in/around, safety, health, etiquette, food,
sights, climate). Listings-heavy sections (Sleep, Drink, Buy) are dropped: the planner has
its own inventory for those. Each page records its revision id for attribution.
"""

import asyncio
import datetime as dt
import json
import re
from importlib import resources
from pathlib import Path

import httpx

from app.data.generator.reference import load_reference

API = "https://en.wikivoyage.org/w/api.php"
# Wikimedia asks automated clients to identify themselves; no personal contact details here.
USER_AGENT = "TripPlannerKB/0.1 (educational project; https://github.com/)"
LICENSE = "CC BY-SA 4.0 (https://creativecommons.org/licenses/by-sa/4.0/)"

KEEP_SECTIONS = {
    "understand", "climate", "get in", "get around", "see", "do", "eat", "stay safe",
    "stay healthy", "respect", "cope", "connect", "permits", "fees and permits", "go next",
}
DROP_SECTIONS = {"sleep", "buy", "drink", "learn", "work", "talk", "regions", "cities",
                 "other destinations", "districts"}
MAX_SECTION_CHARS = 6000
TOPIC_MAX_SECTION_CHARS = 10000
# Region and topic pages: permits, rail travel, food, general safety.
GENERAL_PAGES = ["India", "Rail travel in India", "Indian cuisine",
                 "Ladakh", "Sikkim",
                 "Andaman and Nicobar Islands", "Himachal Pradesh", "Kerala"]

_HEADING = re.compile(r"^(={2,4})\s*(.+?)\s*\1\s*$", re.MULTILINE)


def split_sections(text: str, topic: bool = False) -> list[dict]:
    """Split a plain-text extract on '== Heading ==' lines, keeping level-2 sections we want.
    Subsections are folded into their parent; the intro is kept as 'Overview'. City pages keep
    a whitelist; topic pages (rail travel, permits...) keep everything but listings."""
    limit = TOPIC_MAX_SECTION_CHARS if topic else MAX_SECTION_CHARS

    def wanted(h: str) -> bool:
        return h == "overview" or (h not in DROP_SECTIONS if topic else h in KEEP_SECTIONS)

    out: list[dict] = []
    pos, current, level2 = 0, "Overview", "overview"
    buf: list[str] = []

    def flush():
        body = "\n".join(x for x in buf if x.strip()).strip()
        if body and wanted(level2):
            out.append({"heading": current, "text": body[:limit]})

    for m in _HEADING.finditer(text):
        buf.append(text[pos:m.start()])
        level, title = len(m.group(1)), m.group(2).strip()
        if level == 2:
            flush()
            buf, current, level2 = [], title, title.lower()
        else:
            buf.append(f"\n{title}:")
        pos = m.end()
    buf.append(text[pos:])
    flush()
    return out


async def _page(client: httpx.AsyncClient, title: str, topic: bool) -> dict | None:
    params = {"action": "query", "prop": "extracts|info|revisions", "explaintext": 1,
              "exsectionformat": "wiki", "rvprop": "ids", "inprop": "url", "titles": title,
              "redirects": 1, "format": "json", "formatversion": 2}
    for attempt in range(4):
        try:
            r = await client.get(API, params=params)
            r.raise_for_status()
            page = r.json()["query"]["pages"][0]
            if page.get("missing"):
                return None
            return {"title": page["title"], "url": page["fullurl"],
                    "revid": page["revisions"][0]["revid"],
                    "sections": split_sections(page.get("extract", ""), topic)}
        except (httpx.HTTPError, KeyError, IndexError):
            if attempt == 3:
                raise
            await asyncio.sleep(2 ** attempt)
    return None


async def build_guides(out: Path | None = None) -> Path:
    ref = load_reference()
    targets = [(c.id, c.name) for c in ref.cities] + [(None, t) for t in GENERAL_PAGES]
    pages = []
    async with httpx.AsyncClient(headers={"User-Agent": USER_AGENT}, timeout=30) as client:
        for city_id, title in targets:
            page = await _page(client, title, topic=city_id is None)
            if page is None:
                print(f"  missing: {title}")
                continue
            page["city_id"] = city_id
            pages.append(page)
            chars = sum(len(s["text"]) for s in page["sections"])
            print(f"  {title:28} -> {page['title']:28} {len(page['sections']):>2} sections {chars:>6} chars")
            await asyncio.sleep(1)  # be polite
    data = {"source": "Wikivoyage", "license": LICENSE, "fetched": dt.date.today().isoformat(),
            "note": "Text adapted from Wikivoyage contributors; see each page's url and revid.",
            "pages": pages}
    path = out or Path(str(resources.files("app.data.reference") / "guides.json"))
    path.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    return path

"""Chunk the guides and load them into pgvector (`python -m app.cli index-guides`).

Chunking: one guide section at a time, packing whole paragraphs (long ones split on sentence
boundaries) into ~900-character passages. Each passage is embedded with a context header
("Manali › Stay safe") so a bare paragraph about "the pass" still knows where it belongs.
"""

import hashlib
import json
import re
from dataclasses import dataclass
from importlib import resources

from sqlalchemy import delete, insert, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db import models as m
from app.knowledge.embeddings import Embedder

# Region pages apply to their cities only; other topic pages (India, rail travel, cuisine) are
# India-wide (city_id NULL). A region is stored as city_id "region:<name>".
REGION_PAGES = {
    "Ladakh": ("region:ladakh", ("leh",)),
    "Sikkim": ("region:sikkim", ("gangtok", "darjeeling")),
    "Himachal Pradesh": ("region:himachal", ("manali", "shimla")),
    "Kerala": ("region:kerala", ("kochi", "thiruvananthapuram", "munnar", "alleppey")),
    "Andaman and Nicobar Islands": ("region:andaman", ("port_blair",)),
}
CITY_REGIONS: dict[str, list[str]] = {}
for _key, _cities in REGION_PAGES.values():
    for _c in _cities:
        CITY_REGIONS.setdefault(_c, []).append(_key)


def scope_ids(city_ids: list[str]) -> list[str]:
    """City ids plus the region keys that cover them."""
    return list(dict.fromkeys([*city_ids, *(r for c in city_ids for r in CITY_REGIONS.get(c, []))]))


TARGET_CHARS = 900
MIN_CHARS = 120
_SENTENCE = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9\"'(])")


@dataclass(frozen=True)
class Chunk:
    doc_title: str
    city_id: str | None
    section: str
    chunk_index: int
    content: str
    url: str
    revid: int

    @property
    def embed_text(self) -> str:
        return f"{self.doc_title} › {self.section}: {self.content}"


def load_guides() -> dict:
    path = resources.files("app.data.reference") / "guides.json"
    return json.loads(path.read_text(encoding="utf-8"))


def guides_fingerprint(guides: dict) -> str:
    key = "|".join(f"{p['title']}:{p['revid']}" for p in guides["pages"])
    return hashlib.sha256(key.encode()).hexdigest()[:16]


def _pieces(text: str) -> list[str]:
    out: list[str] = []
    for para in (p.strip() for p in text.split("\n")):
        if not para:
            continue
        if len(para) <= TARGET_CHARS:
            out.append(para)
            continue
        buf = ""
        for sent in _SENTENCE.split(para):
            if buf and len(buf) + len(sent) + 1 > TARGET_CHARS:
                out.append(buf)
                buf = sent
            else:
                buf = f"{buf} {sent}".strip()
        if buf:
            out.append(buf)
    return out


def chunk_section(text: str) -> list[str]:
    chunks: list[str] = []
    buf = ""
    for piece in _pieces(text):
        if buf and len(buf) + len(piece) + 1 > TARGET_CHARS:
            chunks.append(buf)
            buf = piece
        else:
            buf = f"{buf}\n{piece}".strip()
    if buf:
        if chunks and len(buf) < MIN_CHARS:
            chunks[-1] = f"{chunks[-1]}\n{buf}"
        else:
            chunks.append(buf)
    return [c for c in chunks if len(c) >= 40]


def build_chunks(guides: dict, city_ids: set[str] | None = None) -> list[Chunk]:
    out: list[Chunk] = []
    for page in guides["pages"]:
        scope = page["city_id"] or REGION_PAGES.get(page["title"], (None,))[0]
        if city_ids is not None and scope is not None and scope not in scope_ids(sorted(city_ids)):
            continue
        for section in page["sections"]:
            anchor = section["heading"].replace(" ", "_")
            url = page["url"] + ("" if section["heading"] == "Overview" else f"#{anchor}")
            for i, text in enumerate(chunk_section(section["text"])):
                out.append(Chunk(doc_title=page["title"], city_id=scope,
                                 section=section["heading"], chunk_index=i, content=text,
                                 url=url, revid=page["revid"]))
    return out


async def index_guides(sessions: async_sessionmaker[AsyncSession], embedder: Embedder, *,
                       city_ids: set[str] | None = None, force: bool = False,
                       batch: int = 64, progress=None) -> int:
    """(Re)build the index. Skips work when guides and model are unchanged, unless force."""
    guides = load_guides()
    fingerprint = f"v2:{guides_fingerprint(guides)}:{embedder.model_name}:{sorted(city_ids or [])}"
    async with sessions() as s:
        current = await s.scalar(select(m.KbMetaRow.value).where(m.KbMetaRow.key == "fingerprint"))
        if current == fingerprint and not force:
            return 0

    chunks = build_chunks(guides, city_ids)
    rows = []
    for i in range(0, len(chunks), batch):
        part = chunks[i:i + batch]
        vectors = await embedder.embed_documents([c.embed_text for c in part])
        rows += [{"doc_title": c.doc_title, "city_id": c.city_id, "section": c.section[:80],
                  "chunk_index": c.chunk_index, "content": c.content, "url": c.url,
                  "revid": c.revid, "embedding": v} for c, v in zip(part, vectors, strict=True)]
        if progress:
            progress(min(i + batch, len(chunks)), len(chunks))

    async with sessions.begin() as s:
        await s.execute(delete(m.KbChunkRow))
        await s.execute(delete(m.KbMetaRow))
        for i in range(0, len(rows), 500):
            await s.execute(insert(m.KbChunkRow), rows[i:i + 500])
        await s.execute(insert(m.KbMetaRow), [
            {"key": "fingerprint", "value": fingerprint},
            {"key": "model", "value": embedder.model_name},
            {"key": "chunks", "value": str(len(rows))},
            {"key": "license", "value": guides["license"]},
        ])
    return len(rows)

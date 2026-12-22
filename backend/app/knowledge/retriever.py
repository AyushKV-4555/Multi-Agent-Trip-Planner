"""Hybrid retrieval: pgvector similarity + Postgres full-text, fused with Reciprocal Rank Fusion.

Why hybrid: embeddings catch paraphrase ("is it safe at night" ~ "Stay safe"), keywords catch
exact names an embedding model may blur ("Nathu La", "Rohtang", "ILP"). RRF merges the two
rankings without having to calibrate their very different scores.
"""

import re
from dataclasses import dataclass

from sqlalchemy import func, or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.db import models as m
from app.knowledge.embeddings import Embedder
from app.knowledge.index import scope_ids

RRF_K = 60
CANDIDATES = 30
_WORD = re.compile(r"[A-Za-z0-9]+")


@dataclass(frozen=True)
class Passage:
    id: int
    doc_title: str
    city_id: str | None
    section: str
    content: str
    url: str
    score: float                 # fused RRF score
    similarity: float | None     # cosine similarity if it was a vector hit
    keyword_hit: bool

    @property
    def label(self) -> str:
        return f"{self.doc_title} › {self.section}"


def or_tsquery(question: str) -> str | None:
    """'Do I need a permit for Nathu La?' -> 'need | permit | nathu | la' (stopwords are dropped
    by Postgres). OR semantics: ranking rewards passages that match more terms."""
    words = [w.lower() for w in _WORD.findall(question) if len(w) > 1]
    return " | ".join(dict.fromkeys(words)) or None


class KnowledgeBase:
    def __init__(self, sessions: async_sessionmaker[AsyncSession], embedder: Embedder,
                 min_similarity: float = 0.55) -> None:
        self._sessions = sessions
        self._embedder = embedder
        self.min_similarity = min_similarity

    async def search(self, query: str, city_ids: list[str] | None = None, k: int = 5,
                     include_general: bool = True) -> list[Passage]:
        qvec = await self._embedder.embed_query(query)
        where = []
        if city_ids:
            cond = m.KbChunkRow.city_id.in_(scope_ids(city_ids))
            where.append(or_(cond, m.KbChunkRow.city_id.is_(None)) if include_general else cond)

        distance = m.KbChunkRow.embedding.cosine_distance(qvec)
        vec_q = select(m.KbChunkRow, distance.label("d")).where(*where).order_by(distance).limit(CANDIDATES)

        tsq_text = or_tsquery(query)
        async with self._sessions() as s:
            await s.execute(text("SET LOCAL hnsw.ef_search = 80"))
            vec_rows = (await s.execute(vec_q)).all()
            kw_rows = []
            if tsq_text:
                tsq = func.to_tsquery("english", tsq_text)
                rank = func.ts_rank_cd(m.KbChunkRow.tsv, tsq)
                kw_q = (select(m.KbChunkRow, rank.label("r"))
                        .where(m.KbChunkRow.tsv.op("@@")(tsq), *where)
                        .order_by(rank.desc()).limit(CANDIDATES))
                kw_rows = (await s.execute(kw_q)).all()

        fused: dict[int, dict] = {}
        for rank_i, (row, d) in enumerate(vec_rows):
            e = fused.setdefault(row.id, {"row": row, "score": 0.0, "sim": None, "kw": False})
            e["score"] += 1 / (RRF_K + rank_i + 1)
            e["sim"] = 1 - float(d)
        for rank_i, (row, _r) in enumerate(kw_rows):
            e = fused.setdefault(row.id, {"row": row, "score": 0.0, "sim": None, "kw": False})
            e["score"] += 1 / (RRF_K + rank_i + 1)
            e["kw"] = True

        ranked = sorted(fused.values(), key=lambda e: -e["score"])[:k]
        return [Passage(id=e["row"].id, doc_title=e["row"].doc_title, city_id=e["row"].city_id,
                        section=e["row"].section, content=e["row"].content, url=e["row"].url,
                        score=round(e["score"], 5),
                        similarity=None if e["sim"] is None else round(e["sim"], 3),
                        keyword_hit=e["kw"]) for e in ranked]

    def relevant(self, p: Passage) -> bool:
        """A passage counts as evidence if it matched keywords or is semantically close."""
        return p.keyword_hit or (p.similarity is not None and p.similarity >= self.min_similarity)

    async def chunk_count(self) -> int:
        async with self._sessions() as s:
            return await s.scalar(select(func.count()).select_from(m.KbChunkRow)) or 0

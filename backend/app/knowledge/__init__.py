"""Basic RAG over a small curated knowledge base.

Sources (in `data/`):
- guides.json: Wikivoyage city guides (CC BY-SA 4.0), the useful sections only;
- attractions.json: hand-curated sights with hours, fees and closing days (all 56 cities).

LangChain documents -> text splitter -> local FastEmbed embeddings -> FAISS, saved to disk
and rebuilt only when the data or the model changes.
"""

import hashlib
import json
import logging
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from langchain_community.vectorstores import FAISS
from langchain_core.documents import Document
from langchain_core.embeddings import Embeddings
from langchain_text_splitters import RecursiveCharacterTextSplitter

DATA = Path(__file__).resolve().parent / "data"
GUIDE_SECTIONS = {"Overview", "Understand", "See", "Do", "Eat", "Get around", "Stay safe", "Respect",
                  "Cope", "Stay healthy"}
CHUNK_SIZE, CHUNK_OVERLAP = 900, 120
DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]

log = logging.getLogger(__name__)


@lru_cache
def _attractions() -> dict[str, list[dict]]:
    data = json.loads((DATA / "attractions.json").read_text(encoding="utf-8"))
    cols = data["_columns"]
    return {city: [dict(zip(cols, row, strict=False)) for row in rows] for city, rows in data["cities"].items()}


def attractions(city_id: str) -> list[dict]:
    """Structured sights for one city (name, category, hours, fee, closed days, best time)."""
    return _attractions().get(city_id, [])


def describe_attraction(a: dict, city_name: str) -> str:
    closed = ", ".join(DAYS[d] for d in a.get("closed_days") or [])
    parts = [f"{a['name']} ({city_name}): {a['category']}",
             f"open {a['open']}–{a['close']}" + (f", closed {closed}" if closed else ""),
             f"entry ₹{a['fee']}" if a["fee"] else "free entry",
             f"allow about {a['duration_min'] // 60 or 1} h" if a["duration_min"] >= 60 else
             f"allow about {a['duration_min']} min",
             f"best time: {a['best_time']}", "indoor" if a["indoor"] else "outdoor"]
    if a.get("must_see"):
        parts.append("a must-see")
    return "; ".join(parts) + "."


def build_documents() -> list[Document]:
    from app.services.cities import get_cities  # local import: cities also reads data/

    cities = get_cities()
    splitter = RecursiveCharacterTextSplitter(chunk_size=CHUNK_SIZE, chunk_overlap=CHUNK_OVERLAP)
    guides = json.loads((DATA / "guides.json").read_text(encoding="utf-8"))
    docs: list[Document] = []
    for page in guides["pages"]:
        city = cities.get(page.get("city_id"))
        if not city:
            continue
        for section in page["sections"]:
            if section["heading"] not in GUIDE_SECTIONS:
                continue
            for chunk in splitter.split_text(section["text"]):
                docs.append(Document(
                    page_content=f"{city.name} — {section['heading']}\n{chunk}",
                    metadata={"city": city.id, "section": section["heading"], "source": page["url"]}))
    for city_id, items in _attractions().items():
        city = cities.get(city_id)
        if not city:
            continue
        for a in items:
            docs.append(Document(page_content=describe_attraction(a, city.name),
                                 metadata={"city": city_id, "section": "Attractions",
                                           "source": "curated attractions list"}))
    return docs


@dataclass
class Passage:
    text: str
    section: str
    source: str
    score: float  # cosine similarity, 0..1


class KnowledgeBase:
    def __init__(self, store: FAISS, min_score: float) -> None:
        self.store = store
        self.min_score = min_score

    @classmethod
    def load_or_build(cls, embeddings: Embeddings, index_dir: Path, model_name: str,
                      min_score: float) -> "KnowledgeBase":
        digest = hashlib.sha256(model_name.encode())
        for name in ("guides.json", "attractions.json", "cities.json", "cities_added.json"):
            digest.update((DATA / name).read_bytes())
        digest.update(f"{CHUNK_SIZE}/{CHUNK_OVERLAP}/{sorted(GUIDE_SECTIONS)}".encode())
        path = index_dir / digest.hexdigest()[:16]
        if (path / "index.faiss").exists():
            store = FAISS.load_local(str(path), embeddings, allow_dangerous_deserialization=True)
        else:
            docs = build_documents()
            log.info("Building the knowledge index: %d passages (one-off)", len(docs))
            store = FAISS.from_documents(docs, embeddings, normalize_L2=True)
            path.mkdir(parents=True, exist_ok=True)
            store.save_local(str(path))
        return cls(store, min_score)

    def search(self, city_id: str, query: str, k: int = 4) -> list[Passage]:
        """Top passages for one city, above the relevance threshold (may be empty)."""
        hits = self.store.similarity_search_with_score(
            query, k=k, filter={"city": city_id}, fetch_k=self.store.index.ntotal)
        # Vectors are L2-normalised, so FAISS's squared L2 distance d gives cosine = 1 - d/2.
        passages = [Passage(doc.page_content, doc.metadata["section"], doc.metadata["source"],
                            round(1 - float(d) / 2, 3)) for doc, d in hits]
        return [p for p in passages if p.score >= self.min_score]


class FastEmbed(Embeddings):
    """LangChain embeddings backed by fastembed: a small ONNX model on CPU, no API key.

    (langchain-community's wrapper rejects fastembed 0.10 because it compares versions as text.)
    """

    def __init__(self, model_name: str, cache_dir: Path) -> None:
        from fastembed import TextEmbedding

        self._model = TextEmbedding(model_name, cache_dir=str(cache_dir))

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return [v.tolist() for v in self._model.embed(texts, batch_size=64)]

    def embed_query(self, text: str) -> list[float]:
        return next(iter(self._model.query_embed(text))).tolist()

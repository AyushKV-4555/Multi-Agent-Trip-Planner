"""Record/replay LLM cache, usage accounting, and the eval grid."""

import pytest
from pydantic import BaseModel

from app.evals.planner_eval import grid
from app.llm.base import LLMError
from app.llm.cache import CachingLLM, ReplayMiss
from app.llm.fake import ScriptedLLM
from app.llm.usage import Call, record, track


class Answer(BaseModel):
    value: int


async def test_records_then_replays_without_the_model(tmp_path):
    path = tmp_path / "suite.jsonl"
    inner = ScriptedLLM(text_reply="hello").script(Answer, Answer(value=7))
    rec = CachingLLM(inner, path, "m")
    assert (await rec.structured(Answer, "sys", [("user", "q")])).value == 7
    assert await rec.text("sys", [("user", "hi")]) == "hello"
    assert len(inner.calls) == 2 and rec.misses == 2

    replay = CachingLLM(None, path, "m", replay_only=True)
    with track() as usage:
        assert (await replay.structured(Answer, "sys", [("user", "q")])).value == 7
        assert await replay.text("sys", [("user", "hi")]) == "hello"
    assert replay.hits == 2 and usage.live_calls == 0 and usage.tokens == 0


async def test_replay_miss_is_loud_when_a_prompt_changes(tmp_path):
    path = tmp_path / "suite.jsonl"
    await CachingLLM(ScriptedLLM().script(Answer, Answer(value=1)), path).structured(
        Answer, "sys v1", [("user", "q")])
    replay = CachingLLM(None, path, replay_only=True)
    with pytest.raises(ReplayMiss):
        await replay.structured(Answer, "sys v2", [("user", "q")])
    assert isinstance(ReplayMiss("x"), LLMError)  # agents degrade on it like any model failure


async def test_model_tag_is_part_of_the_key(tmp_path):
    path = tmp_path / "suite.jsonl"
    await CachingLLM(ScriptedLLM().script(Answer, Answer(value=1)), path, "model-a").structured(
        Answer, "s", [("user", "q")])
    with pytest.raises(ReplayMiss):
        await CachingLLM(None, path, "model-b", replay_only=True).structured(Answer, "s", [("user", "q")])


async def test_volatile_ids_are_masked_in_the_key_only(tmp_path):
    path = tmp_path / "suite.jsonl"
    inner = ScriptedLLM().script(Answer, Answer(value=3))
    booked = "Booked! Trip **TRP-AB12CD**: PNR `4821937465`, hotel `HB-1F2E3D`, PAY-0A1B2C3D4E5F"
    await CachingLLM(inner, path).structured(Answer, "s", [("assistant", booked), ("user", "cancel")])
    assert "TRP-AB12CD" in inner.calls[0][2][0][1]  # the model saw the real ids
    rerun = "Booked! Trip **TRP-ZZ99YY**: PNR `1112223334`, hotel `HB-AAAAAA`, PAY-FFFFFFFFFFFF"
    out = await CachingLLM(None, path, replay_only=True).structured(
        Answer, "s", [("assistant", rerun), ("user", "cancel")])
    assert out.value == 3


async def test_prune_keeps_only_what_the_run_used(tmp_path):
    path = tmp_path / "suite.jsonl"
    rec = CachingLLM(ScriptedLLM().script(Answer, Answer(value=1)), path)
    await rec.structured(Answer, "old prompt", [("user", "q")])
    await rec.structured(Answer, "new prompt", [("user", "q")])
    rerun = CachingLLM(ScriptedLLM(), path)
    await rerun.structured(Answer, "new prompt", [("user", "q")])
    assert rerun.prune() == 1
    assert len(path.read_text(encoding="utf-8").splitlines()) == 1


def test_recording_needs_a_model(tmp_path):
    with pytest.raises(ValueError):
        CachingLLM(None, tmp_path / "x.jsonl")


def test_nested_trackers_report_to_the_enclosing_one():
    with track() as outer:
        record(Call(model="m", kind="a", prompt_tokens=10, completion_tokens=5))
        with track() as inner:
            record(Call(model="m", kind="b", prompt_tokens=1, completion_tokens=1, ok=False))
        assert inner.summary() == {"calls": 1, "live_calls": 1, "tokens": 2, "llm_ms": 0, "failed": 1}
    assert outer.summary()["calls"] == 2 and outer.tokens == 17
    record(Call(model="m", kind="c"))  # outside any tracker: ignored, no error


def test_planner_grid_is_deterministic_and_varied():
    a, b = grid(40), grid(40)
    assert a == b and len(a) == 40
    assert all(c["origin"] != c["destination"] for c in a)
    assert any(c.get("avoid_modes") for c in a) and any(c.get("min_hotel_stars") for c in a)
    assert any(c["budget_total"] is None for c in a) and any(c["budget_total"] for c in a)
    assert len({c["destination"] for c in a}) >= 15


def test_tracing_is_off_without_keys_and_never_breaks_planning(monkeypatch):
    import builtins

    from app.config import Settings
    from app.observability import langchain_callbacks, trace_metadata

    assert langchain_callbacks(Settings(_env_file=None)) == []
    real_import = builtins.__import__

    def no_langfuse(name, *a, **kw):
        if name.startswith("langfuse"):
            raise ImportError("not installed")
        return real_import(name, *a, **kw)

    monkeypatch.setattr(builtins, "__import__", no_langfuse)
    keyed = Settings(_env_file=None, langfuse_public_key="pk-lf-x", langfuse_secret_key="sk-lf-x")
    assert langchain_callbacks(keyed) == []  # logged, tracing off, planning unaffected
    assert trace_metadata("t1", "u1") == {"langfuse_session_id": "t1", "langfuse_user_id": "u1"}


async def test_snapshot_kb_replays_retrieval_exactly(tmp_path):
    from app.evals.harness import SnapshotKB
    from app.knowledge.retriever import Passage

    class LiveKB:
        min_similarity = 0.55
        calls = 0

        async def search(self, query, city_ids=None, k=5, include_general=True):
            LiveKB.calls += 1
            return [Passage(id=1, doc_title="Goa", city_id="goa", section="Stay safe", content="Swim "
                            "only at flagged beaches.", url="https://x", score=0.03, similarity=0.7,
                            keyword_hit=False)]

    path = tmp_path / "passages.json"
    recorded = await SnapshotKB(LiveKB(), path, "record").search("safe to swim?", ["goa"], k=6)
    replay = SnapshotKB(LiveKB(), path, "replay")
    assert await replay.search("safe to swim?", ["goa"], k=6) == recorded
    assert LiveKB.calls == 1 and replay.relevant(recorded[0])
    with pytest.raises(LookupError):
        await replay.search("a question never recorded", ["goa"], k=6)

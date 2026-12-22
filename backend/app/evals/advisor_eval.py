"""Advisor: retrieval quality, and grounded answers (cite the guides, or say "I don't know").

Two stages, measured separately because they reproduce differently:

  retrieval   live against whatever index is loaded. pgvector's HNSW index is approximate and
              its graph is built randomly, so two builds can order near-ties differently; the
              metric is tolerant: does an expected guide section appear among the relevant top 5?
  generation  on a frozen snapshot of the retrieved passages (recorded with the answers), so
              the model sees byte-identical prompts on any machine and replays exactly.

Answerable questions must get a grounded answer that cites real passages and mentions what
the question is about; questions the guides can't answer (or that aren't travel questions)
must get an honest "I don't know", never a confident invention.
"""

from app.agents.advisor import Advisor
from app.evals.harness import RECORDINGS, Report, SnapshotKB, load_cases, rate, world
from app.knowledge.retriever import Passage
from app.llm.base import LLM, LLMError
from app.llm.usage import track


async def run(llm: LLM, mode: str) -> Report:
    report = Report("advisor", mode)
    cases = load_cases("advisor")
    async with world(llm) as w:
        kb = w.ctx.kb
        # Stage 1: retrieval, live.
        live: dict[str, list[Passage]] = {}
        for case in cases:
            live[case["question"]] = await kb.search(case["question"], case["cities"], k=6)
        advisor = Advisor(llm, SnapshotKB(kb, RECORDINGS / "advisor_passages.json", mode))

        # Stage 2: generation, on the frozen passages.
        with track() as usage:
            for case in cases:
                row = dict(id=case["id"], problems=[], expected="answer" if case["answerable"] else "refuse")
                if case["answerable"]:
                    labels = [p.label for p in live[case["question"]] if kb.relevant(p)][:5]
                    row["retrieved"] = any(s.lower() in lb.lower() for lb in labels for s in case["sections"])
                    if not row["retrieved"]:
                        row["problems"].append(f"retrieval: none of {case['sections']} in {labels}")
                try:
                    advice = await advisor.answer(case["question"], case["cities"])
                except (LLMError, LookupError) as e:
                    row.update(ok=False, problems=[f"{type(e).__name__}: {e}"])
                    report.cases.append(row)
                    continue
                row["grounded"] = advice.grounded and bool(advice.sources)
                row["answer"] = advice.text[:240]
                if case["answerable"]:
                    if not row["grounded"]:
                        row["problems"].append("refused a question the guides answer")
                    elif not any(k.lower() in advice.text.lower() for k in case.get("any_of", [])):
                        row["problems"].append(f"answer mentions none of {case['any_of']}")
                    row["citations_valid"] = all(s.url for s in advice.sources)
                elif row["grounded"]:
                    row["problems"].append("answered a question the guides don't cover")
                row["answer_ok"] = not [p for p in row["problems"] if not p.startswith("retrieval")]
                row["ok"] = not row["problems"]
                report.cases.append(row)
        report.usage = usage.summary()
    answerable = [c for c in report.cases if c.get("expected") == "answer"]
    refusals = [c for c in report.cases if c.get("expected") == "refuse"]
    report.add("retrieval: an expected guide section in the relevant top 5",
               rate([c.get("retrieved", False) for c in answerable]), 0.8)
    report.add("answerable: grounded, cited and on-topic",
               rate([c.get("answer_ok", False) for c in answerable]), 0.8)
    report.add("unanswerable: refused (no invention)", rate([c["ok"] for c in refusals]), 1.0)
    report.add("citations point at real sources",
               rate([c.get("citations_valid", True) for c in answerable]), 1.0)
    return report

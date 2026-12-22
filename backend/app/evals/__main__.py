"""Run evals:  python -m app.evals [suites...] [--mode replay|record] [--out reports]

    planner   offline, no LLM: planning quality over a grid of requests (always runs locally)
    intake    language understanding: phrasing in, structured trip fields out
    advisor   grounded answers: answers with citations, refuses what the guides don't cover
    e2e       multi-turn conversations through the whole graph (plan, change, book, cancel)

The LLM suites run on recordings (app/evals/recordings/*.jsonl): `--mode replay` (default, no
API key, no network) or `--mode record` (calls Groq for prompts not yet recorded). Exit code 1
if any gated metric is below its threshold, so CI can block a regression.
"""

import argparse
import asyncio
import json
import sys
from pathlib import Path

SUITES = ("planner", "intake", "advisor", "e2e")


async def _run(suite: str, mode: str, prune: bool):
    if suite == "planner":
        from app.evals.planner_eval import run
        return await run()
    from app.evals.harness import recorded_llm
    llm = recorded_llm(suite, mode)
    module = __import__(f"app.evals.{suite}_eval", fromlist=["run"])
    report = await module.run(llm, mode)
    if prune and mode == "record" and (stale := llm.prune()):
        report.notes.append(f"pruned {stale} stale recording(s)")
    if mode == "replay":
        # Agents degrade gracefully when the model fails, and a replay miss is a model failure:
        # without this gate a stale recording could pass as a (degraded) answer.
        report.add("recordings matched (no replay misses)",
                   llm.hits / max(llm.hits + llm.misses, 1), 1.0)
    report.notes.append(f"recordings: {llm.hits} replayed, {llm.misses} "
                        f"{'recorded now' if mode == 'record' else 'missing'}")
    return report


def main() -> int:
    ap = argparse.ArgumentParser(prog="python -m app.evals", description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("suites", nargs="*", default=list(SUITES), 
                    help=f"any of {', '.join(SUITES)} (default: all)")
    ap.add_argument("--mode", choices=("replay", "record"), default="replay")
    ap.add_argument("--out", type=Path, default=Path("reports"))
    ap.add_argument("--prune", action="store_true", help="with --mode record: drop unused recordings")
    args = ap.parse_args()
    if bad := set(args.suites) - set(SUITES):
        ap.error(f"unknown suite(s): {', '.join(sorted(bad))}")

    # Windows' default Proactor loop doesn't suit psycopg; same choice as the API and CLI.
    loop_factory = asyncio.SelectorEventLoop if sys.platform == "win32" else None
    if hasattr(sys.stdout, "reconfigure"):  # Windows consoles default to cp1252
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    args.out.mkdir(parents=True, exist_ok=True)
    ok = True
    summary = []
    for suite in args.suites:
        report = asyncio.run(_run(suite, args.mode, args.prune), loop_factory=loop_factory)
        (args.out / f"{suite}.json").write_text(json.dumps(report.to_json(), indent=2, default=str),
                                                encoding="utf-8")
        md = report.markdown()
        (args.out / f"{suite}.md").write_text(md, encoding="utf-8")
        print(md)
        summary.append(md)
        ok &= report.ok
    (args.out / "summary.md").write_text("# Eval results\n\n" + "\n".join(summary), encoding="utf-8")
    print("ALL GATES PASS" if ok else "SOME GATES FAILED")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())

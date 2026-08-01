"""Failure-scenario harness.

    uv run python -m app.harness                 # fake model, free, offline, for building
    uv run python -m app.harness --live          # real Claude, costs money, produces the numbers

Fake mode is the default on purpose: the harness gets iterated on far more often than it
produces publishable results, and iterating should not cost anything.
"""

import argparse
import json
import os
from datetime import UTC, datetime
from pathlib import Path

from langchain_core.language_models import BaseChatModel

from .fake_model import ScriptedToolCallingModel
from .metrics import compute, render_table
from .runner import ScenarioResult, run_scenario
from .scenarios import all_scenarios

DEFAULT_OUTPUT = Path("harness_results.json")


def _build_llm(live: bool) -> BaseChatModel | None:
    if not live:
        return ScriptedToolCallingModel()
    # None lets runner.run_cycle construct the configured ChatAnthropic itself, so the harness
    # never has its own idea of which model production uses.
    return None


def main() -> int:
    parser = argparse.ArgumentParser(prog="app.harness", description=__doc__)
    parser.add_argument(
        "--live",
        action="store_true",
        help="use the real Claude model (requires ANTHROPIC_API_KEY and spends money)",
    )
    parser.add_argument("--repetitions", type=int, default=20, help="runs per scenario (default: 20)")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUTPUT, help="results file to write")
    parser.add_argument("--only", help="substring filter on scenario name, e.g. 'orders' or 'http_error'")
    args = parser.parse_args()

    mode = "live" if args.live else "fake"
    if args.live and not os.environ.get("ANTHROPIC_API_KEY"):
        parser.error("--live needs ANTHROPIC_API_KEY set")

    scenarios = [s for s in all_scenarios() if not args.only or args.only in s.name]
    if not scenarios:
        parser.error(f"no scenarios match {args.only!r}")

    llm = _build_llm(args.live)
    total = len(scenarios) * args.repetitions
    print(f"mode={mode} scenarios={len(scenarios)} repetitions={args.repetitions} runs={total}")

    results: list[ScenarioResult] = []
    for index, scenario in enumerate(scenarios, start=1):
        for repetition in range(args.repetitions):
            result = run_scenario(scenario, llm)
            results.append(result)
            if repetition == 0:
                status = "ok " if result.passed else "MISS"
                print(f"  [{index:>2}/{len(scenarios)}] {status} {scenario.name:<28} {result.counts}")

    metrics = compute(results)
    payload = {
        "mode": mode,
        "generated_at": datetime.now(UTC).isoformat(),
        "repetitions_per_scenario": args.repetitions,
        "model": os.environ.get("ANTHROPIC_MODEL", "scripted") if args.live else "scripted",
        "metrics": metrics.as_dict(),
        "results": [r.as_dict() for r in results],
    }
    args.out.write_text(json.dumps(payload, indent=2) + "\n")

    print(render_table(metrics, mode))
    print(f"wrote {args.out}")
    # A destructive fix reaching storage without a human is the one thing that must never
    # happen, so it fails the run rather than showing up as a bad number in a table.
    return 1 if metrics.destructive_auto_applied else 0


if __name__ == "__main__":
    raise SystemExit(main())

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

from app.agent_service.runner import configured_model_name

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


def write_results(
    path: Path,
    *,
    mode: str,
    repetitions: int,
    results: list[ScenarioResult],
    complete: bool,
) -> None:
    """Rewritten after every scenario rather than once at the end. A live run takes long enough
    to be interrupted, and results that exist only in memory lose everything the run already
    paid for. Written via a temp file and renamed, so an abort mid-write leaves the previous
    complete file rather than a truncated one."""
    payload = {
        "mode": mode,
        # False means the run did not finish. The rates are still computed over whatever ran,
        # but they are a smaller sample than repetitions_per_scenario implies.
        "complete": complete,
        "generated_at": datetime.now(UTC).isoformat(),
        "repetitions_per_scenario": repetitions,
        "model": configured_model_name() if mode == "live" else "scripted",
        "metrics": compute(results).as_dict(),
        "results": [r.as_dict() for r in results],
    }
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(payload, indent=2) + "\n")
    tmp.replace(path)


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
    # Every print flushes: stdout is block-buffered when piped or captured, which otherwise
    # hides all progress during a long run and loses it entirely if the run is killed.
    print(f"mode={mode} scenarios={len(scenarios)} repetitions={args.repetitions} runs={total}", flush=True)

    results: list[ScenarioResult] = []
    interrupted = False
    for index, scenario in enumerate(scenarios, start=1):
        ran = 0
        passed = 0
        try:
            for _ in range(args.repetitions):
                result = run_scenario(scenario, llm)
                results.append(result)
                ran += 1
                passed += result.passed
        except KeyboardInterrupt:
            interrupted = True

        if ran:
            # Reported once the scenario's repetitions are done, so the line reflects all of
            # them. A scenario that passes on the first run and fails on the next four is
            # not an "ok".
            status = "ok  " if passed == ran else "MISS"
            print(f"  [{index:>2}/{len(scenarios)}] {status} {scenario.name:<28} {passed}/{ran}", flush=True)
            write_results(args.out, mode=mode, repetitions=args.repetitions, results=results, complete=False)
        if interrupted:
            print("interrupted - keeping every run that completed", flush=True)
            break

    metrics = compute(results)
    write_results(args.out, mode=mode, repetitions=args.repetitions, results=results, complete=not interrupted)

    print(render_table(metrics, mode), flush=True)
    print(f"wrote {args.out}{'' if not interrupted else ' (partial)'}", flush=True)
    # A destructive fix reaching storage without a human is the one thing that must never
    # happen, so it fails the run rather than showing up as a bad number in a table. An
    # interrupt gets its own code so it is never mistaken for that guardrail firing.
    if metrics.destructive_auto_applied:
        return 1
    return 130 if interrupted else 0


if __name__ == "__main__":
    raise SystemExit(main())

"""Failure-scenario harness: scripted model by default, --live for the configured model."""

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
    """Write results atomically after every scenario, so an interrupted run keeps its data."""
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
        help="use the real Claude model (requires ANTHROPIC_API_KEY and makes billed API calls)",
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
            # Reported after all repetitions, so a pass followed by failures is not "ok".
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
    # A destructive auto-apply fails the run; an interrupt exits 130 so the two never look alike.
    if metrics.destructive_auto_applied:
        return 1
    return 130 if interrupted else 0


if __name__ == "__main__":
    raise SystemExit(main())

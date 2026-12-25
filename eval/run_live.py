"""Tier 2: the same app and harness, answered by a real Claude model. Costs money unless --dry-run is given.

    python -m eval.run_live --dry-run
    python -m eval.run_live --k 3 --out eval/results/baseline_live
    python -m eval.run_live --cases eval/cases/holdout_live.yaml --k 3 --out eval/results/holdout_live

The API key comes from ANTHROPIC_API_KEY. The app's own %LOCALAPPDATA%\\Chihaya\\.env is never read, so pass
--model if you configured a model there. Tasks and calendar events are always the fake ones in the case file.

Exit code: 0 for a valid run (model failures are results, not errors), 1 if a dry run finds a problem,
3 if any attempt could not be graded because of a harness, network or API error.
"""
from __future__ import annotations

import argparse
import os
from pathlib import Path

from eval.runner import metadata, run_all, save, show, utf8_output


def main() -> int:
    from eval.checks import CASES, load_suite
    from eval.harness import PRICES, claude_reply
    from eval.report import category_table, money

    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--cases", type=Path, default=CASES / "live.yaml", help="case file (default: live.yaml)")
    parser.add_argument("--out", type=Path, default=Path("eval/results/live"), help="output path, no suffix")
    parser.add_argument("--k", type=int, default=1, help="attempts per case")
    parser.add_argument("--limit", type=int, help="run only the first N cases")
    parser.add_argument("--case", action="append", help="run only this case id (repeatable)")
    parser.add_argument("--model", help="default: ANTHROPIC_MODEL, then the app's default model")
    parser.add_argument("--workers", type=int, default=4, help="parallel attempts; lower this if you hit rate limits")
    parser.add_argument("--dry-run", action="store_true", help="check every case and its setup without API calls")
    args = parser.parse_args()
    utf8_output()
    if args.k < 1 or (args.limit is not None and args.limit < 1):
        parser.error("--k and --limit must be at least 1")
    suite = args.cases
    if not suite.is_file():
        parser.error(f"no such case file: {suite}")
    cases = [case for case in load_suite(suite, scripted=False) if not args.case or case["id"] in args.case]
    cases = cases[:args.limit]
    if not cases:
        parser.error("no matching cases")
    model = args.model or os.environ.get("ANTHROPIC_MODEL", "").strip() or claude_reply.DEFAULT_MODEL

    if args.dry_run:
        print(f"Dry run: {len(cases)} cases from {suite.name}, model {model}, no API calls")
        results = run_all(cases, workers=args.workers, model=model, stub_unscripted=True)
        problems = [item for item in results if item["status"] not in ("pass", "fail")]
        for item in problems:
            print(f"  PROBLEM {item['case_id']}: {item['failure_reason']}")
        print(f"{len(cases) - len(problems)}/{len(cases)} cases load and run through the app")
        if model not in PRICES:
            print(f"Note: no price is known for {model}, so cost will be reported as unknown")
        return int(bool(problems))

    key = os.environ.get("ANTHROPIC_API_KEY", "").strip()
    if not key:
        parser.error("set ANTHROPIC_API_KEY, or use --dry-run")
    print(f"Running {len(cases)} cases from {suite.name} x {args.k} with {model} (paid API calls)")
    results = run_all(cases, attempts=args.k, workers=args.workers, progress=show, model=model, live_key=key)
    data, page, report = save(args.out, metadata("live", suite, model=model, k=args.k), results)
    summary = report["summary"]
    print("\n" + "\n".join(category_table(summary, live=True)))
    print(f"\nLatency P50/P95: {summary['latency_p50_ms']}/{summary['latency_p95_ms']} ms; tokens in/out: "
          f"{summary['input_tokens']}/{summary['output_tokens']}; estimated cost: {money(summary['cost_usd'])}")
    print(f"Saved {data} and {page}")
    invalid = summary["overall"]["invalid_attempts"]
    if invalid:
        print(f"{invalid} attempt(s) could not be graded; see the report")
    return 3 if invalid else 0


if __name__ == "__main__":
    raise SystemExit(main())

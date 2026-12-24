"""Tier 1: scripted, offline reliability suite.

    python -m eval.run_deterministic --out eval/results/baseline_deterministic

Exit code: 0 when the run is valid and every HAPPY_PATH case passes (known failures are allowed),
1 otherwise. With --strict, any failing case also gives 1.
"""
from __future__ import annotations

import argparse
from pathlib import Path

from eval.runner import metadata, run_all, save, show, utf8_output


def main() -> int:
    from eval.checks import CASES, load_suite
    from eval.report import category_table

    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--out", type=Path, default=Path("eval/results/deterministic"), help="output path, no suffix")
    parser.add_argument("--case", action="append", help="run only this case id (repeatable)")
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--strict", action="store_true", help="fail when any case fails")
    args = parser.parse_args()
    utf8_output()
    suite = CASES / "deterministic.yaml"
    cases = [case for case in load_suite(suite, scripted=True) if not args.case or case["id"] in args.case]
    if not cases:
        parser.error("no matching cases")
    print(f"Running {len(cases)} deterministic cases (no API calls)")
    results = run_all(cases, workers=args.workers, progress=show)
    data, page, report = save(args.out, metadata("deterministic", suite), results)
    print("\n" + "\n".join(category_table(report["summary"], live=False)))
    print(f"\nSaved {data} and {page}")
    for item in results:
        if item["status"] not in ("pass", "fail"):
            print(f"{item['case_id']}: {item['failure_reason']}")
    broken = any(item["status"] not in ("pass", "fail") or (item["status"] == "fail" and (
        args.strict or item["category"] == "HAPPY_PATH")) for item in results)
    return int(broken)


if __name__ == "__main__":
    raise SystemExit(main())

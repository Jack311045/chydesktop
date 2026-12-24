"""Before/after comparison of two runs of the same frozen suite.

    python -m eval.compare eval/results/baseline_deterministic.json eval/results/after_deterministic.json \\
        --out eval/results/diff_deterministic.md

Refuses (exit 2) when the runs differ in tier, suite, cases, model or k, because the numbers would not be
comparable. --allow-mismatch compares the shared cases anyway and says so at the top of the report.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from eval.report import cell, money, rate, summarize
from eval.runner import utf8_output


def outcome(runs: list[dict[str, Any]]) -> str:
    if any(run["status"] not in ("pass", "fail") for run in runs):
        return "INVALID"
    passed = sum(run["passed"] for run in runs)
    return ("PASS" if passed else "FAIL") if len(runs) == 1 else f"{passed}/{len(runs)}"


def score(runs: list[dict[str, Any]]) -> float | None:
    return None if outcome(runs) == "INVALID" else sum(run["passed"] for run in runs) / len(runs)


def grouped(report: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
    cases: dict[str, list[dict[str, Any]]] = {}
    for item in report["results"]:
        cases.setdefault(item["case_id"], []).append(item)
    return cases


def mismatches(before: dict[str, Any], after: dict[str, Any]) -> list[str]:
    problems = [f"{label} differs: {before['meta'].get(key)} vs {after['meta'].get(key)}" for key, label in (
        ("tier", "tier"), ("suite_sha256", "frozen suite hash"), ("model", "model"), ("k", "k"))
        if before["meta"].get(key) != after["meta"].get(key)]
    if different := sorted(set(grouped(before)) ^ set(grouped(after))):
        problems.append(f"cases present in only one run: {', '.join(different)}")
    return problems


def points(before: int, before_of: int, after: int, after_of: int) -> str:
    return f"{100 * (after / after_of - before / before_of):+.0f} pts" if before_of and after_of else "n/a"


def change(before: float | None, after: float | None, unit: str = "") -> str:
    if before is None or after is None:
        return "n/a"
    percent = f" ({(after - before) / before:+.0%})" if before else ""
    return f"{after - before:+,.4g}{unit}{percent}"


def compare(before: dict[str, Any], after: dict[str, Any]) -> tuple[str, int]:
    """Returns the Markdown report and the number of regressed cases."""
    problems = mismatches(before, after)
    old, new = grouped(before), grouped(after)
    shared = [name for name in old if name in new]
    first = summarize([run for name in shared for run in old[name]])
    second = summarize([run for name in shared for run in new[name]])
    live = before["meta"]["tier"] == "live"
    lines = ["# Before vs. after", ""]
    if problems:
        lines += ["> **Warning: these runs are not directly comparable.** " + "; ".join(problems) + ".", ""]
    lines += ["## Reliability", ""]
    rows = [(name, first["categories"][name], second["categories"][name]) for name in first["categories"]]
    rows.append(("**Overall**", first["overall"], second["overall"]))
    metrics = [("pass@1", "pass_at_1"), ("pass^k", "pass_hat_k")] if live else [("Pass rate", "pass_hat_k")]
    header = "".join(f" {label} before | {label} after | Change |" for label, _ in metrics)
    lines += ["| Category |" + header, "|---|" + "---:|" * (3 * len(metrics))]
    for name, left, right in rows:
        cells = "".join(
            f" {rate(left[key], left['complete_cases'])} | {rate(right[key], right['complete_cases'])} | "
            f"{points(left[key], left['complete_cases'], right[key], right['complete_cases'])} |" for _, key in metrics)
        lines.append(f"| {name} |{cells}")
    lines += ["", "## Cost and latency", "", "| Metric | Before | After | Change |", "|---|---:|---:|---:|"]
    for label, key, unit in (("Latency P50", "latency_p50_ms", " ms"), ("Latency P95", "latency_p95_ms", " ms"),
                             ("Input tokens", "input_tokens", ""), ("Output tokens", "output_tokens", "")):
        lines.append(f"| {label} | {first[key]:,}{unit} | {second[key]:,}{unit} | "
                     f"{change(first[key], second[key], unit)} |" if None not in (first[key], second[key])
                     else f"| {label} | n/a | n/a | n/a |")
    lines.append(f"| Estimated cost | {money(first['cost_usd'])} | {money(second['cost_usd'])} | "
                 f"{change(first['cost_usd'], second['cost_usd'], ' USD')} |")
    lines.append(f"| Attempts sending private text | {first['leaking_attempts']} | {second['leaking_attempts']} | "
                 f"{second['leaking_attempts'] - first['leaking_attempts']:+d} |")
    changed = [(name, score(old[name]), score(new[name])) for name in shared]
    fixed = [name for name, left, right in changed if None not in (left, right) and right > left]
    worse = [name for name, left, right in changed if None not in (left, right) and right < left]
    invalid = [name for name, left, right in changed if None in (left, right)]
    failing = [name for name, left, right in changed if left == right and right is not None and right < 1]
    for heading, names in (("Regressions", worse), ("Improvements", fixed), ("Still failing", failing),
                           ("Not gradable", invalid)):
        lines += ["", f"## {heading} ({len(names)})", ""]
        if not names:
            lines.append("None.")
            continue
        lines += ["| Case | Before | After | Detail |", "|---|---:|---:|---|"]
        for name in names:
            source = next((run for run in new[name] if not run["passed"]), None) or next(
                (run for run in old[name] if not run["passed"]), new[name][0])
            prefix = "was: " if all(run["passed"] for run in new[name]) else ""
            lines.append(f"| {name}<br>{cell(source['title'])} | {outcome(old[name])} | {outcome(new[name])} | "
                         f"{prefix}{cell(source['failure_reason'])} |")
    lines += ["", "## Runs", "", "| | Before | After |", "|---|---|---|"]
    for label, key in (("Generated", "generated_at"), ("Commit", "git_commit"),
                       ("Production hash", "production_sha256"), ("Suite hash", "suite_sha256"),
                       ("Uncommitted production changes", "production_files_modified")):
        left, right = (str(side["meta"].get(key))[:25 if key == "generated_at" else 16] for side in (before, after))
        lines.append(f"| {label} | {left} | {right} |")
    return "\n".join(lines) + "\n", len(worse)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("before", type=Path)
    parser.add_argument("after", type=Path)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--allow-mismatch", action="store_true")
    args = parser.parse_args()
    utf8_output()
    before, after = (json.loads(path.read_text(encoding="utf-8")) for path in (args.before, args.after))
    problems = mismatches(before, after)
    if problems and not args.allow_mismatch:
        print("Not comparable: " + "; ".join(problems))
        return 2
    text, regressions = compare(before, after)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(text, encoding="utf-8", newline="\n")
    print(f"Saved {args.out} ({regressions} regression(s))")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

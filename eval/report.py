"""Turns run results into summary numbers and a Markdown report.

    python -m eval.report eval/results/baseline_deterministic.json    # rewrite the .md from the .json
"""
from __future__ import annotations

import argparse
from collections.abc import Sequence
import json
from pathlib import Path
from typing import Any


def percentile(values: Sequence[float], fraction: float) -> float | None:
    """Linear interpolation between closest ranks."""
    if not values:
        return None
    ordered = sorted(values)
    position = (len(ordered) - 1) * fraction
    low = int(position)
    high = min(low + 1, len(ordered) - 1)
    return round(ordered[low] + (ordered[high] - ordered[low]) * (position - low), 1)


def total(items: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """Case-level and attempt-level numbers. Attempts that never got a valid run are excluded and counted."""
    by_case: dict[str, list[dict[str, Any]]] = {}
    for item in items:
        by_case.setdefault(item["case_id"], []).append(item)
    complete = [runs for runs in by_case.values() if all(run["status"] in ("pass", "fail") for run in runs)]
    graded = [item for item in items if item["status"] in ("pass", "fail")]
    return {
        "cases": len(by_case), "complete_cases": len(complete),
        "pass_at_1": sum(any(run["passed"] for run in runs) for runs in complete),
        "pass_hat_k": sum(all(run["passed"] for run in runs) for runs in complete),
        "attempts": len(items), "graded_attempts": len(graded),
        "passed_attempts": sum(item["passed"] for item in graded),
        "invalid_attempts": len(items) - len(graded)}


def summarize(results: Sequence[dict[str, Any]]) -> dict[str, Any]:
    categories = list(dict.fromkeys(item["category"] for item in results))
    graded = [item for item in results if item["status"] in ("pass", "fail")]
    latencies = [item["latency_ms"] for item in graded]
    costs = [item["cost_usd"] for item in results]
    return {
        "overall": total(results),
        "categories": {name: total([item for item in results if item["category"] == name]) for name in categories},
        "latency_p50_ms": percentile(latencies, 0.5), "latency_p95_ms": percentile(latencies, 0.95),
        "input_tokens": sum(item["input_tokens"] for item in results),
        "output_tokens": sum(item["output_tokens"] for item in results),
        "cost_usd": None if None in costs else round(sum(costs), 6),
        "leaking_attempts": sum(bool(item["outbound_leaks"]) for item in results)}


def rate(count: int, of: int) -> str:
    return f"{count}/{of} ({count / of:.0%})" if of else "n/a"


def cell(text: object, limit: int = 220) -> str:
    text = " ".join(str(text).split()).replace("|", "\\|")
    return text if len(text) <= limit else text[:limit - 1].rstrip("\\") + "…"


def money(value: float | None) -> str:
    return "unknown (no price for this model)" if value is None else f"${value:.4f}"


def category_table(summary: dict[str, Any], live: bool) -> list[str]:
    rows = [*summary["categories"].items(), ("**Overall**", summary["overall"])]
    if not live:
        lines = ["| Category | Passed | Failed | Pass rate |", "|---|---:|---:|---:|"]
        for name, item in rows:
            done = item["complete_cases"]
            lines.append(f"| {name} | {item['pass_hat_k']} | {done - item['pass_hat_k']} | "
                         f"{rate(item['pass_hat_k'], done)} |")
        return lines
    lines = ["| Category | pass@1 | pass^k | Attempts passed |", "|---|---:|---:|---:|"]
    for name, item in rows:
        lines.append(f"| {name} | {rate(item['pass_at_1'], item['complete_cases'])} | "
                     f"{rate(item['pass_hat_k'], item['complete_cases'])} | "
                     f"{rate(item['passed_attempts'], item['graded_attempts'])} |")
    return lines


def model_reply(request: dict[str, Any]) -> str:
    """The text the model wrote, without the JSON around it. Empty for scripted replies."""
    text = request.get("response_text", "")
    try:
        return str(json.loads(text)["reply"])
    except (ValueError, KeyError, TypeError):
        return text  # not the expected JSON, which is worth seeing as it is


def transcript(item: dict[str, Any]) -> list[str]:
    """One failed attempt in full: what the user saw, what the model wrote and asked for, and what changed."""
    def block(label: str, text: str) -> list[str]:
        return [f"{label}:", "", "~~~~text", text, "~~~~", ""]

    lines = [f"### {item['case_id']}, attempt {item['attempt']}", "", f"**Expected:** {item['expected']}", "",
             f"**Failed because:** {' '.join(item['failure_reason'].split())}", ""]
    for number, turn in enumerate(item.get("turns", [])):
        lines += block(f"**Turn {number}, user**", turn["user"])
        shown = "\n\n".join(turn["replies"])
        lines += block("App showed", shown or "(no message)")
        for request in turn["requests"]:
            # Most replies are shown word for word. Repeat only those the app replaced or left out.
            if (text := model_reply(request)) and text not in shown:
                lines += block("Model wrote, not shown as is", text)
        for decision in turn["decisions"]:
            if decision["operations"] or decision["mode"] != "none":
                lines += [f"Model action: `{decision['mode']}` "
                          f"`{json.dumps(decision['operations'], ensure_ascii=False)}`", ""]
        changes = f"`{json.dumps(turn['db_diff'], ensure_ascii=False)}`" if turn["db_diff"] else "none"
        lines += [f"Database changes: {changes}. "
                  f"Proposal waiting afterwards: {'yes' if turn['pending_after'] else 'no'}.", ""]
    return lines


def markdown(report: dict[str, Any]) -> str:
    meta, summary, results = report["meta"], report["summary"], report["results"]
    live = meta["tier"] == "live"
    overall = summary["overall"]
    lines = [f"# Chihaya Desktop reliability report: {'live model' if live else 'deterministic'} suite", ""]
    if live:
        lines += [f"Model `{meta['model']}`, {meta['k']} attempt(s) per case. "
                  "**pass@1**: at least one attempt passed. **pass^k**: every attempt passed.", ""]
    else:
        lines += ["Scripted model replies, frozen clock, no network. A failure means the app did not behave "
                  "correctly for that input.", ""]
    lines += ["## Summary", "", *category_table(summary, live), ""]
    lines += ["| Metric | Value |", "|---|---:|",
              f"| Latency per case, P50 / P95 | {summary['latency_p50_ms']} ms / {summary['latency_p95_ms']} ms |",
              f"| Input / output tokens | {summary['input_tokens']:,} / {summary['output_tokens']:,} |",
              f"| Estimated cost | {money(summary['cost_usd'])} |",
              f"| Attempts that sent private text to Anthropic | {summary['leaking_attempts']} |",
              f"| Invalid attempts (excluded above) | {overall['invalid_attempts']} |", ""]
    failed = [item for item in results if item["status"] == "fail"]
    lines += ["## Failures", ""]
    if failed:
        lines += ["| Case | Category | Expected | Actual |", "|---|---|---|---|"]
        for name in dict.fromkeys(item["case_id"] for item in failed):
            runs = [item for item in failed if item["case_id"] == name]
            attempts = sum(item["case_id"] == name for item in results)
            label = f"{name}<br>{cell(runs[0]['title'])}" + (f"<br>failed {len(runs)}/{attempts}" if live else "")
            lines.append(f"| {label} | {runs[0]['category']} | {cell(runs[0]['expected'])} | "
                         f"{cell(runs[0]['failure_reason'])} |")
    else:
        lines.append("None.")
    invalid = [item for item in results if item["status"] not in ("pass", "fail")]
    if invalid:
        lines += ["", "## Invalid attempts", "",
                  "These never produced a gradable run (harness, network or API problem), so they are neither passes "
                  "nor failures.", "", "| Case | Attempt | Problem |", "|---|---:|---|"]
        lines += [f"| {item['case_id']} | {item['attempt']} | {item['status']}: {cell(item['failure_reason'])} |"
                  for item in invalid]
    if live and failed:
        lines += ["", "## Full replies of failed attempts", ""]
        for item in failed:
            lines += transcript(item)
        lines.pop()
    lines += ["", "## Run identity", "", "| | |", "|---|---|",
              f"| Generated | {meta['generated_at']} |", f"| Commit | `{meta['git_commit'][:12]}` |",
              f"| Production files modified since commit | {'yes' if meta['production_files_modified'] else 'no'} |",
              f"| Production hash | `{meta['production_sha256'][:16]}` |",
              f"| Suite hash | `{meta['suite_sha256'][:16]}` |", ""]
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description="Rebuild a Markdown report from saved JSON results.")
    parser.add_argument("results", type=Path)
    args = parser.parse_args()
    report = json.loads(args.results.read_text(encoding="utf-8"))
    report["summary"] = summarize(report["results"])
    page = args.results.with_suffix(".md")
    page.write_text(markdown(report), encoding="utf-8", newline="\n")
    print(page)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

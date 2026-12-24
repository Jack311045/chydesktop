"""Shared run logic: suite identity, parallel execution and saving. Used by both tiers."""
from __future__ import annotations

from collections.abc import Callable, Sequence
from concurrent.futures import ProcessPoolExecutor, as_completed
from datetime import UTC, datetime
import hashlib
import json
from multiprocessing import get_context
from pathlib import Path
import platform
import subprocess
import sys
from typing import Any

EVAL = Path(__file__).resolve().parent
ROOT = EVAL.parent
SCHEMA_VERSION = 1


def digest(paths: Sequence[Path]) -> str:
    """Content hash that ignores line-ending differences between checkouts."""
    total = hashlib.sha256()
    for path in paths:
        total.update(path.name.encode() + b"\0" + path.read_bytes().replace(b"\r\n", b"\n") + b"\0")
    return total.hexdigest()


def production_files() -> list[Path]:
    return sorted([*(path for path in ROOT.glob("*.py") if not path.name.startswith("test_")), ROOT / "persona.md"])


def git(*args: str) -> str:
    try:
        return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, encoding="utf-8",
                              check=True).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return ""


def metadata(tier: str, suite: Path, **extra: Any) -> dict[str, Any]:
    changed = git("status", "--porcelain", "--", *(path.name for path in production_files()))
    return {
        "schema_version": SCHEMA_VERSION, "tier": tier,
        "generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "git_commit": git("rev-parse", "HEAD"), "production_files_modified": bool(changed),
        "production_sha256": digest(production_files()),
        # The suite is the cases plus everything that decides how they run and pass.
        "suite_sha256": digest([suite, EVAL / "harness.py", EVAL / "checks.py"]),
        "python": platform.python_version(), **extra}


def _job(job: tuple[dict[str, Any], int, dict[str, Any]]) -> dict[str, Any]:
    from eval.harness import run_case
    case, attempt, options = job
    return run_case(case, attempt=attempt, **options)


def run_all(cases: Sequence[dict[str, Any]], *, attempts: int = 1, workers: int = 4,
            progress: Callable[[dict[str, Any]], None] = lambda result: None, **options: Any) -> list[dict[str, Any]]:
    """Run every case in worker processes (each has its own Qt app); results keep suite order."""
    jobs = [(case, attempt, options) for case in cases for attempt in range(1, attempts + 1)]
    results: list[dict[str, Any] | None] = [None] * len(jobs)
    with ProcessPoolExecutor(max(1, min(workers, len(jobs))), mp_context=get_context("spawn")) as pool:
        futures = {pool.submit(_job, job): index for index, job in enumerate(jobs)}
        for future in as_completed(futures):
            results[futures[future]] = result = future.result()
            progress(result)
    return [result for result in results if result is not None]


def show(result: dict[str, Any]) -> None:
    print(f"  {result['status'].upper():<13} {result['case_id']} (attempt {result['attempt']})", flush=True)


def save(out: Path, meta: dict[str, Any], results: list[dict[str, Any]]) -> tuple[Path, Path, dict[str, Any]]:
    from eval.report import markdown, summarize
    report = {"meta": meta, "summary": summarize(results), "results": results}
    out.parent.mkdir(parents=True, exist_ok=True)
    data, page = out.with_name(out.name + ".json"), out.with_name(out.name + ".md")
    data.write_text(json.dumps(report, ensure_ascii=False, indent=1) + "\n", encoding="utf-8", newline="\n")
    page.write_text(markdown(report), encoding="utf-8", newline="\n")
    return data, page, report


def utf8_output() -> None:
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8")

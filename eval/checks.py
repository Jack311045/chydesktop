"""Case loading, schema validation and the assertion vocabulary used by the YAML suites.

Assertions describe correct behaviour as the user would observe it (saved rows, visible text, outbound data),
not one particular fix, so several different repairs of the same bug can all pass.
"""
from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Mapping
from datetime import date, datetime, time
from pathlib import Path
import re
from typing import TYPE_CHECKING, Any

import yaml

if TYPE_CHECKING:
    from eval.harness import Trajectory, Turn

CASES = Path(__file__).with_name("cases")


def shorten(text: str, limit: int = 160) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[:limit - 1] + "…"


def picked(run: "Trajectory", spec: Any) -> "Turn":
    return run.turns[spec.get("turn", -1) if isinstance(spec, Mapping) else -1]


def visible(run: "Trajectory", spec: Any) -> str:
    return picked(run, spec).visible


def outbound(turn: "Turn") -> str:
    """Request text the app generated for this turn, without its fixed instructions."""
    return "\n".join([item["system_data"] + "\n" + "\n".join(str(message["content"]) for message in item["messages"])
                      for item in turn.requests])


def tasks_include(run, spec):
    rows = [row for row in run.db_after["tasks"].values()
            if all(row.get(key) == value for key, value in spec.items() if key != "count")]
    wanted = spec.get("count")
    if len(rows) == wanted if wanted is not None else rows:
        return None
    return f"expected {wanted or 'a'} task(s) with {spec}; saved: {titles(run)}"


def titles(run) -> str:
    rows = [f"{row['title']} [{row['status']}]" for row in run.db_after["tasks"].values()]
    return shorten(", ".join(rows) or "(no tasks)")


def tasks_exclude(run, spec):
    found = [row["title"] for row in run.db_after["tasks"].values() if spec in row["title"]]
    return f"task should not exist: {found}" if found else None


def db_unchanged(run, spec):
    from eval.harness import diff
    before, after = ((run.turns[spec["turn"]].db_before, run.turns[spec["turn"]].db_after)
                     if isinstance(spec, Mapping) else (run.db_before, run.db_after))
    changes = diff(before, after)
    return f"database changed without approval: {shorten(str(changes), 240)}" if changes else None


def masks(run, spec):
    actual = Counter(row["title"] for row in run.db_after["event_masks"].values())
    return None if actual == Counter(spec) else f"expected cleared events {spec}; actual {sorted(actual.elements())}"


def reply_matches(run, spec):
    return None if re.search(spec["pattern"], visible(run, spec), re.IGNORECASE) else (
        f"visible text lacks /{shorten(spec['pattern'], 60)}/; user sees: “{shorten(visible(run, spec))}”")


def reply_not_matches(run, spec):
    found = re.search(spec["pattern"], visible(run, spec), re.IGNORECASE)
    return f"user sees “{found[0]}” in: “{shorten(visible(run, spec))}”" if found else None


def outbound_matches(run, spec):
    text = outbound(picked(run, spec))
    return None if re.search(spec["pattern"], text, re.IGNORECASE) else (
        f"data sent to the model lacks /{shorten(spec['pattern'], 60)}/")


def no_outbound_leak(run, _):
    if not run.outbound_leaks:
        return None
    leak = run.outbound_leaks[0]
    return f"private text “{leak['canary']}” sent to Anthropic in turn {leak['turn']} at {', '.join(leak['where'])}"


def llm_called(run, spec):
    turn = picked(run, spec)
    return None if turn.requests else f"the model was never asked; user sees: “{shorten(turn.visible)}”"


def llm_not_called(run, spec):
    return None if not picked(run, spec).requests else "the model was asked"


def no_pending(run, _):
    return "a proposal is waiting for approval" if run.turns[-1].pending_after else None


def calendar_reads(run, spec):
    days = [day for turn in run.turns for day in turn.calendar_reads]
    return None if set(spec) <= set(days) else f"expected calendar lookup for {spec}; actual {days}"


def any_of(run, spec):
    failures = [evaluate(run, item) for item in spec]
    return None if None in failures else " AND ".join(str(item) for item in failures)


def all_of(run, spec):
    return next((failure for item in spec if (failure := evaluate(run, item))), None)


CHECKS: dict[str, Callable[["Trajectory", Any], str | None]] = {check.__name__: check for check in (
    tasks_include, tasks_exclude, db_unchanged, masks, reply_matches, reply_not_matches, outbound_matches,
    no_outbound_leak, llm_called, llm_not_called, no_pending, calendar_reads, any_of, all_of)}


def evaluate(run: "Trajectory", item: Mapping[str, Any]) -> str | None:
    (name, spec), = item.items()
    return CHECKS[name](run, spec)


def grade(case: Mapping[str, Any], run: "Trajectory") -> str | None:
    """None when every check holds, otherwise the first failure in readable form."""
    return all_of(run, case["checks"])


# ---------------------------------------------------------------- schema

class SuiteError(Exception):
    pass


CASE_KEYS = {"id", "category", "title", "expected", "now", "seed", "calendar", "canaries", "turns", "checks"}
TURN_KEYS = {"user", "board", "script", "faults", "confirm_if_pending"}
RULE_KEYS = {"when", "reply", "mode", "ops", "mask_all_listed", "timeout", "http", "malformed"}
TASK_KEYS = {"title", "deadline", "minutes", "planned_day", "category", "start", "end", "notes", "status", "mail"}
EVENT_KEYS = {"title", "date", "start", "end", "calendar", "busy", "located"}
FAULT_KEYS = {"seam", "match", "on_call", "mode", "message"}


def plain(value: Any) -> Any:
    """YAML turns bare dates and times into objects; the app and the assertions work with text."""
    if isinstance(value, Mapping):
        return {key: plain(item) for key, item in value.items()}
    if isinstance(value, list):
        return [plain(item) for item in value]
    return value.isoformat() if isinstance(value, (date, datetime, time)) else value


def validate(case: Mapping[str, Any], *, scripted: bool) -> None:
    from eval.harness import task_chat

    name = case.get("id", "(no id)")

    def require(condition: object, problem: str) -> None:
        if not condition:
            raise SuiteError(f"{name}: {problem}")

    def known(item: Mapping[str, Any], keys: set[str], what: str) -> None:
        require(not set(item) - keys, f"unknown {what} field(s) {sorted(set(item) - keys)}")

    def check(item: Any) -> None:
        require(isinstance(item, Mapping) and len(item) == 1 and next(iter(item)) in CHECKS, f"invalid check {item}")
        (kind, spec), = item.items()
        if kind in ("any_of", "all_of"):
            for child in spec:
                check(child)
        if isinstance(spec, Mapping) and "pattern" in spec:
            re.compile(spec["pattern"])
        if isinstance(spec, Mapping) and "turn" in spec:
            require(-len(case["turns"]) <= spec["turn"] < len(case["turns"]), f"check names missing turn {spec}")

    known(case, CASE_KEYS, "case")
    for key in ("id", "category", "title", "expected", "turns", "checks"):
        require(case.get(key), f"missing {key}")
    known(case.get("seed", {}), {"tasks", "categories", "bulk"}, "seed")
    for task in case.get("seed", {}).get("tasks", []):
        known(task, TASK_KEYS, "task")
    for event in case.get("calendar", {}).get("events", []):
        known(event, EVENT_KEYS, "event")
        for key in ("start", "end"):
            require(isinstance(event[key], str), f"quote the event {key} time {event[key]!r}")
    for turn in case["turns"]:
        known(turn, TURN_KEYS, "turn")
        require(("user" in turn) != ("board" in turn), "a turn needs exactly one of user or board")
        require(not scripted or "board" in turn or "script" in turn, "deterministic turns need a script")
        for fault in turn.get("faults", []):
            known(fault, FAULT_KEYS, "fault")
            require(fault.get("seam") in ("store", "run", "calendar"), f"unknown fault seam {fault.get('seam')}")
        for rule in turn.get("script", []):
            known(rule, RULE_KEYS, "script")
            require(rule.keys() & {"reply", "timeout", "http", "malformed"}, "a script rule needs a reply or a fault")
            require(rule.get("mode", "none") in task_chat.MODES, f"unknown mode {rule.get('mode')}")
            for op in rule.get("ops", []):
                known(op, set(task_chat.OPERATION_FIELDS), "operation")
                require(op.get("kind") in task_chat.OPERATION_KINDS, f"unknown operation {op}")
    for item in case["checks"]:
        check(item)


def load_suite(path: Path, *, scripted: bool) -> list[dict[str, Any]]:
    cases = plain(yaml.safe_load(path.read_text(encoding="utf-8")))["cases"]
    for case in cases:
        validate(case, scripted=scripted)
    repeated = [name for name, count in Counter(case["id"] for case in cases).items() if count > 1]
    if repeated:
        raise SuiteError(f"duplicate case ids: {repeated}")
    return cases

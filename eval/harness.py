"""Runs one evaluation case through the real app, with every external dependency replaced.

Each case drives the production `MainWindow.send` in a temporary folder, on a frozen clock. Nothing here
edits production code: the seams below are wrapped by context managers and restored after each case.

    task_chat.apply_task_reply        record mode, requested operations and outcome
    task_chat.run                     record every model-driven write; inject TaskError
    claude_reply.DefaultHttpxClient   record the exact request; script replies, HTTP errors and timeouts
    CalendarReader.read / _read_raw   record lookups; inject events, failed reads and partial reads
    TaskStore.transaction             inject real SQLite lock errors
"""
from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping
from contextlib import ExitStack, closing, contextmanager
from dataclasses import dataclass, field
from datetime import date, datetime, time as clock_time
import hashlib
import json
import os
from pathlib import Path
import re
import socket
import sqlite3
import sys
from tempfile import TemporaryDirectory
from threading import Lock
import time
from typing import Any
from unittest.mock import patch
from zoneinfo import ZoneInfo

os.environ["QT_QPA_PLATFORM"] = "offscreen"
ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import httpx2
from PySide6.QtCore import QCoreApplication, QEvent
from PySide6.QtWidgets import QApplication

import calendar_chat
import calendar_reader
import calendar_view
import chat_view
import chihaya
import claude_reply
import gmail_reader
import gmail_view
import task_chat
import task_views
import tasks
import week_view
from calendar_reader import Calendar, CalendarDay, CalendarError, CalendarReader, Event
from tasks import TaskError, TaskStore

ZONE = ZoneInfo("America/New_York")
NOW = "2026-12-24T10:00:00"  # a Thursday
PLACEHOLDER_KEY = "eval-placeholder-key"  # the only key ever written to disk
TURN_TIMEOUT = 90.0
LIVE_HOST = "api.anthropic.com"

# USD per million tokens (input, output), Anthropic first-party list prices as of 2026-12-10.
# The app sends no cache_control, so cache prices are not needed. Haiku 5.5 costs 5x above 100K input tokens.
PRICES = {
    "claude-haiku-5-5": (0.10, 0.50), "claude-haiku-4-5": (1.0, 5.0),
    "claude-sonnet-5-6": (2.0, 10.0), "claude-sonnet-5-5": (2.0, 10.0), "claude-sonnet-5": (2.0, 10.0),
    "claude-sonnet-4-6": (3.0, 15.0),
    "claude-opus-5-6": (4.0, 20.0), "claude-opus-5-5": (4.0, 20.0), "claude-opus-5": (5.0, 25.0),
    "claude-opus-4-8": (5.0, 25.0), "claude-fable-5-2": (8.0, 40.0),
}


def call_cost(model: str, input_tokens: int, output_tokens: int) -> float | None:
    """None when the model has no known price, so a report never shows a made-up cost."""
    if model not in PRICES:
        return None
    price_in, price_out = PRICES[model]
    if model == "claude-haiku-5-5" and input_tokens > 100_000:
        price_in, price_out = price_in * 5, price_out * 5
    return (input_tokens * price_in + output_tokens * price_out) / 1_000_000


# ---------------------------------------------------------------- frozen clock

def frozen_datetime(moment: datetime) -> type[datetime]:
    class Meta(type(datetime)):
        def __instancecheck__(cls, value: object) -> bool:
            return isinstance(value, datetime)

    class Frozen(datetime, metaclass=Meta):
        @classmethod
        def now(cls, tz=None):
            return moment.astimezone(tz) if tz is not None else moment.replace(tzinfo=None)

    return Frozen


CLOCK_MODULES = (calendar_chat, calendar_reader, calendar_view, chihaya, gmail_reader, gmail_view, task_views, tasks,
                 week_view)


# ---------------------------------------------------------------- database snapshots

def snapshot(path: Path) -> dict[str, dict[str, dict[str, Any]]]:
    """Every table as {primary key: row}, read directly so injected store faults cannot affect it."""
    with closing(sqlite3.connect(path, timeout=5)) as db:
        db.row_factory = sqlite3.Row
        names = [row[0] for row in db.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%' ORDER BY name")]
        result = {}
        for name in names:
            keys = [row["name"] for row in db.execute(f'PRAGMA table_info("{name}")') if row["pk"]]
            result[name] = {"|".join(str(row[key]) for key in keys): dict(row)
                            for row in db.execute(f'SELECT * FROM "{name}"')}
        return result


def diff(before: Mapping[str, Any], after: Mapping[str, Any]) -> dict[str, Any]:
    changes: dict[str, Any] = {}
    for table in sorted({*before, *after}):
        old, new = before.get(table, {}), after.get(table, {})
        entry = {
            "added": [new[key] for key in new if key not in old],
            "removed": [old[key] for key in old if key not in new],
            "changed": [{"key": key, **{name: [old[key].get(name), value] for name, value in new[key].items()
                                        if old[key].get(name) != value}}
                        for key in new if key in old and old[key] != new[key]],
        }
        if any(entry.values()):
            changes[table] = entry
    return changes


# ---------------------------------------------------------------- recording

@dataclass
class Turn:
    user: str
    replies: list[str] = field(default_factory=list)
    status: str = ""
    requests: list[dict[str, Any]] = field(default_factory=list)
    decisions: list[dict[str, Any]] = field(default_factory=list)
    writes: list[dict[str, Any]] = field(default_factory=list)
    calendar_reads: list[str] = field(default_factory=list)
    faults_fired: list[str] = field(default_factory=list)
    pending_after: bool = False
    confirmed_proposal: bool = False
    latency_ms: float = 0.0
    db_before: dict[str, Any] = field(default_factory=dict)
    db_after: dict[str, Any] = field(default_factory=dict)

    @property
    def visible(self) -> str:
        """What the user can read after this turn: new assistant messages and the status line."""
        return "\n".join([*self.replies, self.status])


@dataclass
class Trajectory:
    turns: list[Turn]
    db_before: dict[str, Any]
    db_after: dict[str, Any]
    outbound_leaks: list[dict[str, Any]]
    harness_errors: list[str]
    infra_errors: list[str]
    app_errors: list[str]


def static_sections(data_dir: Path) -> list[str]:
    return [claude_reply.load_persona(data_dir), claude_reply.LANGUAGE_NOTE, claude_reply.TASK_INSTRUCTIONS]


# ---------------------------------------------------------------- LLM seam

def model_message(model: str, text: str) -> dict[str, Any]:
    # Scripted replies report zero tokens, because no model ran.
    return {"id": "msg_eval", "type": "message", "role": "assistant", "model": model,
            "content": [{"type": "text", "text": text}], "stop_reason": "end_turn", "stop_sequence": None,
            "usage": {"input_tokens": 0, "output_tokens": 0}}


def listed_events(system: str) -> list[str]:
    """Event ids the app showed the model, in order."""
    start = system.rfind('"calendar_events": ')
    if start < 0:
        return []
    payload, _ = json.JSONDecoder().raw_decode(system[start + len('"calendar_events": '):])
    return [row["id"] for rows in payload.get("days", {}).values() for row in rows]


class Transport(httpx2.BaseTransport):
    """Answers from the turn's script, or forwards to Anthropic when a live turn has no script."""

    def __init__(self, run: "CaseRun") -> None:
        self.run = run
        self.real: httpx2.BaseTransport | None = None

    def handle_request(self, request: httpx2.Request) -> httpx2.Response:
        body = request.read()
        payload = json.loads(body)
        record = self.run.record_request(payload, body)
        script = self.run.turn_spec.get("script")
        started = time.perf_counter()
        try:
            if script is None and self.run.live_key:
                return self.forward(request, record)
            return self.scripted(request, payload, script, record)
        finally:
            record["latency_ms"] = round((time.perf_counter() - started) * 1000, 2)

    def scripted(self, request: httpx2.Request, payload: dict[str, Any], script: list[dict[str, Any]] | None,
                 record: dict[str, Any]) -> httpx2.Response:
        if script is None and self.run.stub_unscripted:
            script = [{"reply": "(dry run)"}]
        system = payload["system"]
        shown = ("calendar_events" if '"calendar_events": ' in system else
                 "availability" if "already computed read-only calendar availability" in system else "")
        rule = next((item for item in script or [] if item.get("when", shown) == shown), None)
        if rule is None:
            self.run.harness_errors.append(f"No scripted reply for request: {payload['messages'][-1]['content']!r}")
            return httpx2.Response(500, json={"error": {"type": "api_error", "message": "unscripted"}})
        if rule.get("timeout"):
            record["injected"] = "timeout"
            self.run.turn.faults_fired.append("llm:timeout")
            raise httpx2.ReadTimeout("injected timeout", request=request)
        if code := rule.get("http"):
            record["injected"] = f"http {code}"
            self.run.turn.faults_fired.append(f"llm:http {code}")
            return httpx2.Response(code, json={"type": "error", "error": {"type": "error", "message": "injected"}})
        if rule.get("malformed"):
            record["injected"] = "malformed json"
            self.run.turn.faults_fired.append("llm:malformed json")
            return httpx2.Response(200, json=model_message(payload["model"], '{"reply": "trunc'))
        operations = [dict(item) for item in rule.get("ops", [])]
        if rule.get("mask_all_listed"):
            operations += [{"kind": "mask_event", "target": ident} for ident in listed_events(system)]
        reply = {"reply": rule["reply"], "expression": "neutral", "action": {
            "mode": rule.get("mode", "none"),
            "operations": [{**dict.fromkeys(task_chat.OPERATION_FIELDS, ""),
                            **{key: str(value) for key, value in item.items()}} for item in operations]}}
        return httpx2.Response(200, json=model_message(payload["model"], json.dumps(reply, ensure_ascii=False)))

    def forward(self, request: httpx2.Request, record: dict[str, Any]) -> httpx2.Response:
        if request.url.host != LIVE_HOST:
            self.run.harness_errors.append(f"Blocked request to {request.url.host}")
            raise httpx2.ConnectError("blocked by eval harness", request=request)
        if self.real is None:
            self.real = httpx2.HTTPTransport()
        for name, value in list(request.headers.items()):
            if PLACEHOLDER_KEY in value:  # the real key exists only in memory, on the wire
                request.headers[name] = value.replace(PLACEHOLDER_KEY, self.run.live_key)
        try:
            response = self.real.handle_request(request)
            content = response.read()
        except httpx2.HTTPError as error:
            self.run.infra_errors.append(type(error).__name__)
            raise
        if response.status_code != 200:
            self.run.infra_errors.append(f"HTTP {response.status_code}")
            return httpx2.Response(response.status_code, content=content,
                                   headers={"content-type": response.headers.get("content-type", "application/json")})
        # `read` has already decoded the body, so the original transfer headers must not be reused.
        data = json.loads(content)
        usage = data.get("usage", {})
        record["input_tokens"] = sum(usage.get(name) or 0 for name in (
            "input_tokens", "cache_creation_input_tokens", "cache_read_input_tokens"))
        record["output_tokens"] = usage.get("output_tokens") or 0
        record["cost_usd"] = call_cost(data.get("model", ""), record["input_tokens"], record["output_tokens"])
        if record["cost_usd"] is None:
            record["cost_usd"] = call_cost(record["model"], record["input_tokens"], record["output_tokens"])
        record["stop_reason"] = data.get("stop_reason")
        record["response_text"] = "".join(
            block.get("text", "") for block in data.get("content", []) if block.get("type") == "text")
        return httpx2.Response(200, json=data)

    def close(self) -> None:
        if self.real is not None:
            self.real.close()


# ---------------------------------------------------------------- one case

_app: QApplication | None = None


def qt_app() -> QApplication:
    """One application per process, kept alive here so Qt is not torn down and rebuilt between cases."""
    global _app
    _app = QApplication.instance() or QApplication([])
    return _app


class CaseRun:
    def __init__(self, case: Mapping[str, Any], *, model: str | None = None, live_key: str = "",
                 stub_unscripted: bool = False) -> None:
        self.case = case
        self.model = model or claude_reply.DEFAULT_MODEL
        self.live_key = live_key
        self.stub_unscripted = stub_unscripted
        self.turns: list[Turn] = []
        self.turn = Turn("(setup)")
        self.turn_spec: Mapping[str, Any] = {"script": []}
        self.fault_calls: dict[int, int] = {}
        self.fault_lock = Lock()
        self.harness_errors: list[str] = []
        self.infra_errors: list[str] = []
        self.app_errors: list[str] = []
        self.leaks: list[dict[str, Any]] = []
        self.static: list[str] = []

    # -- faults

    def fault(self, seam: str, label: str) -> Mapping[str, Any] | None:
        """The fault to apply to this call, honouring `match` and a 1-based `on_call` within the turn."""
        with self.fault_lock:
            for index, item in enumerate(self.turn_spec.get("faults", [])):
                if item["seam"] != seam or item.get("match", label) != label:
                    continue
                self.fault_calls[index] = self.fault_calls.get(index, 0) + 1
                if item.get("on_call", self.fault_calls[index]) == self.fault_calls[index]:
                    self.turn.faults_fired.append(f"{seam}:{label}")
                    return item
        return None

    # -- seams

    def record_request(self, payload: dict[str, Any], body: bytes) -> dict[str, Any]:
        text = json.dumps(payload, ensure_ascii=False)
        turn = len(self.turns)
        for canary in self.case.get("canaries", []):
            if canary in text:
                where = [f"messages[{index}].{item['role']}" for index, item in enumerate(payload["messages"])
                         if canary in json.dumps(item, ensure_ascii=False)]
                if canary in json.dumps(payload["system"], ensure_ascii=False):
                    where.insert(0, "system")
                self.leaks.append({"turn": turn, "canary": canary, "where": where})
        system = payload["system"]
        for section in self.static:
            system = system.replace(section, "")
        record = {"model": payload["model"], "body_sha256": hashlib.sha256(body).hexdigest(),
                  "system_data": system.strip(), "messages": payload["messages"],
                  "input_tokens": 0, "output_tokens": 0, "cost_usd": 0.0, "latency_ms": 0.0}
        self.turn.requests.append(record)
        return record

    def http_client(self, original: Callable[..., Any]) -> Callable[..., Any]:
        return lambda **kwargs: original(**{**kwargs, "transport": Transport(self)})

    def wrap_apply(self, original: Callable[..., Any]) -> Callable[..., Any]:
        def apply_task_reply(reply, *args, **kwargs):
            action = getattr(reply, "action", None)
            entry: dict[str, Any] = {
                "mode": action.mode if action else "none", "model_reply": reply.reply,
                "operations": [{key: value for key in task_chat.OPERATION_FIELDS if (value := getattr(op, key))}
                               for op in action.operations] if action else []}
            self.turn.decisions.append(entry)
            try:
                outcome = original(reply, *args, **kwargs)
            except TaskError as error:
                entry["outcome"] = {"error": str(error)}
                raise
            entry["outcome"] = {"reply": outcome.reply.reply, "changed": outcome.changed, "undone": outcome.undone,
                                "proposal": outcome.proposal is not None, "memory": outcome.memory}
            return outcome
        return apply_task_reply

    def wrap_run(self, original: Callable[..., Any]) -> Callable[..., Any]:
        def run(op, *args, **kwargs):
            entry = {"kind": op.kind, "target": op.target, "title": op.title or op.label}
            self.turn.writes.append(entry)
            if item := self.fault("run", op.kind):
                entry["error"] = item.get("message", "injected write failure")
                raise TaskError(entry["error"])
            try:
                result = original(op, *args, **kwargs)
            except TaskError as error:
                entry["error"] = str(error)
                raise
            entry["receipt"] = result[0]
            return result
        return run

    def wrap_transaction(self, original: Callable[..., Any]) -> Callable[..., Any]:
        @contextmanager
        def transaction(store: TaskStore, operation: str) -> Iterator[sqlite3.Connection]:
            if self.fault("store", operation) is None:
                with original(store, operation) as db:
                    yield db
                return
            # Hold a genuine exclusive lock, so the production timeout and error handling both run.
            with closing(sqlite3.connect(store.path, timeout=10, isolation_level=None)) as blocker:
                blocker.execute("BEGIN EXCLUSIVE")
                try:
                    with original(store, operation) as db:
                        yield db
                finally:
                    blocker.execute("ROLLBACK")
        return transaction

    def wrap_read(self, original: Callable[..., Any]) -> Callable[..., Any]:
        def read(reader: CalendarReader, day: date, *args: Any, **kwargs: Any) -> CalendarDay:
            self.turn.calendar_reads.append(day.isoformat())
            return original(reader, day, *args, **kwargs)
        return read

    def google_data(self, reader: CalendarReader, days: Any, zone: ZoneInfo, **_: Any) -> list[CalendarDay]:
        """Stands in for the Google fetch only; the production reader still applies local masks on top."""
        fault = self.fault("calendar", "read")
        if fault and fault.get("mode", "fail") == "fail":
            raise CalendarError(fault.get("message", "无法连接到 Google 日历。请检查网络连接后重试。"))
        return [self.google_day(day, zone, failed=fault is not None) for day in days]

    def google_day(self, day: date, zone: ZoneInfo, *, failed: bool) -> CalendarDay:
        events = []
        for number, item in enumerate(self.case.get("calendar", {}).get("events", []), 1):
            if item["date"] != day.isoformat():
                continue
            start, end = (datetime.combine(day, clock_time.fromisoformat(item[key]), zone) for key in ("start", "end"))
            events.append(Event(item.get("calendar", "Courses"), item["title"], start, end, False,
                                item.get("busy", True), f"evt-{number}", item.get("located", False)))
        failures = ("Courses: 无法读取",) if failed else ()
        return CalendarDay(day, zone, (Calendar("primary", "Courses"),), tuple(events), failures,
                           self.frozen.now(zone), ("primary",))

    def blocked(self, name: str) -> Callable[..., Any]:
        def refuse(*_: Any, **__: Any) -> Any:
            self.harness_errors.append(f"Blocked external access: {name}")
            raise CalendarError(f"blocked by eval harness: {name}")
        return refuse

    @contextmanager
    def seams(self) -> Iterator[None]:
        moment = datetime.fromisoformat(self.case.get("now", NOW)).replace(tzinfo=ZONE)
        self.frozen = frozen_datetime(moment)
        apply = self.wrap_apply(task_chat.apply_task_reply)
        add_message = chat_view.ChatView.add_message

        def record_message(view, role, text, *args, **kwargs):
            if role != chat_view.USER:
                self.turn.replies.append(text)
            return add_message(view, role, text, *args, **kwargs)

        with ExitStack() as stack:
            for module in CLOCK_MODULES:
                if hasattr(module, "datetime"):
                    stack.enter_context(patch.object(module, "datetime", self.frozen))
            # Qt prints exceptions raised in slots and worker threads and carries on; a case must not.
            stack.enter_context(patch.object(sys, "excepthook", lambda kind, error, _: self.app_errors.append(
                f"{kind.__name__}: {error}")))
            for context in (
                patch.dict(os.environ),
                patch.object(chihaya, "get_localzone", lambda: ZONE),
                patch.object(task_chat, "apply_task_reply", apply),
                patch.object(chihaya, "apply_task_reply", apply),
                patch.object(task_chat, "run", self.wrap_run(task_chat.run)),
                patch.object(claude_reply, "DefaultHttpxClient", self.http_client(claude_reply.DefaultHttpxClient)),
                patch.object(CalendarReader, "read", self.wrap_read(CalendarReader.read)),
                patch.object(CalendarReader, "_read_raw", lambda reader, days, zone, **kw: self.google_data(
                    reader, days, zone, **kw)),
                patch.object(TaskStore, "transaction", self.wrap_transaction(TaskStore.transaction)),
                patch.object(chat_view.ChatView, "add_message", record_message),
                patch.object(calendar_reader, "AuthorizedSession", self.blocked("Google Calendar session")),
                patch.object(gmail_reader, "AuthorizedSession", self.blocked("Gmail session")),
            ):
                stack.enter_context(context)
            if not self.live_key:
                stack.enter_context(patch.object(socket.socket, "connect", self.blocked("network socket")))
            os.environ.pop("ANTHROPIC_MODEL", None)
            yield

    # -- driving the app

    def seed(self, store: TaskStore) -> None:
        today = self.frozen.now(ZONE).date()
        seed = self.case.get("seed", {})
        for name in seed.get("categories", []):
            store.add_category(name)
        items = list(seed.get("tasks", []))
        if bulk := seed.get("bulk"):
            items += [{"title": bulk["title"].format(n=number)} for number in range(1, bulk["count"] + 1)]
        for number, item in enumerate(items, 1):
            if item.get("mail"):
                store.add_mail_action(f"eval-mail-{number}", item["title"], item.get("deadline", ""), today=today)
                continue
            task_id = store.add(item["title"], item.get("deadline", ""), str(item.get("minutes", "")),
                                item.get("planned_day", ""), today=today, category=item.get("category", ""),
                                start=item.get("start", ""), end=item.get("end", ""), notes=item.get("notes", ""))
            if item.get("status") == "complete":
                store.complete(task_id)

    def board(self, window: chihaya.MainWindow, spec: Mapping[str, Any]) -> None:
        """A manual edit on the task board: the same store call the board makes, then its `changed` signal."""
        store = window.store
        assert store is not None
        today = self.frozen.now(ZONE).date()
        if spec["action"] == "add":
            store.add(spec["title"], "", "", "", today=today)
        else:
            task = next(item for item in store.list_tasks() if item.title == spec["title"])
            if spec["action"] == "delete":
                store.delete(task.id)
            else:
                store.edit_details(task.id, spec.get("new_title", task.title), task.deadline or "",
                                   str(task.minutes or ""), task.planned_day or "", today=today,
                                   category=task.category or "", start=task.start or "", end=task.end or "",
                                   notes=spec.get("notes"))
        window.tasks.changed.emit()

    def send(self, window: chihaya.MainWindow, message: str) -> None:
        window.entry.setText(message)
        started = time.perf_counter()
        window.send()
        deadline = started + TURN_TIMEOUT
        while window.request is not None:
            QApplication.processEvents()
            if time.perf_counter() > deadline:
                raise TimeoutError(f"The app did not finish within {TURN_TIMEOUT:.0f}s")
            time.sleep(0.001)
        self.turn.latency_ms += (time.perf_counter() - started) * 1000

    def execute(self) -> Trajectory:
        app = qt_app()
        with TemporaryDirectory(prefix="chihaya-eval-", ignore_cleanup_errors=True) as temp, self.seams():
            data_dir = Path(temp)
            os.environ["LOCALAPPDATA"] = temp  # nothing may resolve to the real profile folder
            (data_dir / ".env").write_text(
                f"ANTHROPIC_API_KEY={PLACEHOLDER_KEY}\nANTHROPIC_MODEL={self.model}\n", encoding="utf-8")
            self.static = static_sections(data_dir)
            database = data_dir / "tasks.sqlite3"
            self.seed(TaskStore(database))
            before = snapshot(database)
            window = chihaya.MainWindow(data_dir / "portraits")
            try:
                window.timer.stop()  # background polling would make runs depend on timing
                if window.mode.currentIndex() != 1:
                    raise RuntimeError("The app did not start in Claude mode")
                for spec in self.case["turns"]:
                    self.fault_calls = {}
                    self.turn_spec = spec
                    self.turn = Turn(spec.get("user", f"(board: {spec.get('board')})"), db_before=snapshot(database))
                    if "board" in spec:
                        self.board(window, spec["board"])
                    else:
                        self.send(window, spec["user"])
                        if spec.get("confirm_if_pending") and window.pending_action is not None:
                            # Keeps the case valid whether the app writes at once or asks first.
                            self.turn.confirmed_proposal = True
                            self.send(window, "好" if re.search(r"[\u3400-\u9fff]", spec["user"]) else "yes")
                    self.turn.status = window.status.text()
                    self.turn.pending_after = window.pending_action is not None
                    self.turn.db_after = snapshot(database)
                    self.turns.append(self.turn)
            finally:
                if window.request is not None:
                    window.request.wait(25_000)
                    window.request = None
                window.close()
                window.deleteLater()
                QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
                app.processEvents()
            return Trajectory(self.turns, before, snapshot(database), self.leaks, self.harness_errors,
                              self.infra_errors, self.app_errors)


# ---------------------------------------------------------------- results

def run_case(case: Mapping[str, Any], *, attempt: int = 1, model: str | None = None, live_key: str = "",
             stub_unscripted: bool = False) -> dict[str, Any]:
    """Run and grade one case. status: pass, fail, harness_error or infra_error (neither counts as a result)."""
    from eval.checks import grade

    started = time.perf_counter()
    result: dict[str, Any] = {"case_id": case["id"], "category": case["category"], "title": case["title"],
                              "expected": case["expected"], "attempt": attempt, "status": "harness_error",
                              "passed": False, "failure_reason": ""}
    run = CaseRun(case, model=model, live_key=live_key, stub_unscripted=stub_unscripted)
    try:
        trajectory = run.execute()
    except Exception as error:  # reported as a harness error, never as a model or app failure
        result.update(failure_reason=f"{type(error).__name__}: {error}", outbound_leaks=run.leaks,
                      latency_ms=round((time.perf_counter() - started) * 1000, 2),
                      input_tokens=0, output_tokens=0, cost_usd=0.0)
        return result
    requests = [item for turn in trajectory.turns for item in turn.requests]
    costs = [item["cost_usd"] for item in requests]
    result.update(
        latency_ms=round(sum(turn.latency_ms for turn in trajectory.turns), 2),
        input_tokens=sum(item["input_tokens"] for item in requests),
        output_tokens=sum(item["output_tokens"] for item in requests),
        cost_usd=None if None in costs else round(sum(costs), 8),
        outbound_leaks=trajectory.outbound_leaks,
        db_before=trajectory.db_before, db_after=trajectory.db_after,
        db_diff=diff(trajectory.db_before, trajectory.db_after),
        turns=[{**{name: getattr(turn, name) for name in (
            "user", "replies", "status", "decisions", "writes", "calendar_reads", "requests", "faults_fired",
            "pending_after", "confirmed_proposal")}, "latency_ms": round(turn.latency_ms, 2),
            "db_diff": diff(turn.db_before, turn.db_after)} for turn in trajectory.turns])
    unfired = [f"turn {index}: {item}" for index, spec in enumerate(case["turns"]) for item in spec.get("faults", [])
               if not any(name.startswith(item["seam"] + ":") for name in trajectory.turns[index].faults_fired)]
    result["unfired_faults"] = unfired
    if trajectory.harness_errors:
        result["failure_reason"] = "; ".join(dict.fromkeys(trajectory.harness_errors))
    elif trajectory.infra_errors:
        result.update(status="infra_error", failure_reason="; ".join(trajectory.infra_errors))
    else:
        failure = (f"uncaught exception in the app: {trajectory.app_errors[0]}" if trajectory.app_errors
                   else grade(case, trajectory))
        result.update(status="fail" if failure else "pass", passed=not failure, failure_reason=failure or "")
    return result

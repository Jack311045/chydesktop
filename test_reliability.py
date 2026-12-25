"""Regression tests for silent data loss, unconfirmed writes, privacy of email titles, and undo safety."""
from collections.abc import Callable
from contextlib import closing
from datetime import date, datetime, time, timedelta
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from calendar_chat import CalendarQuery, calendar_answer, month_day
from calendar_masks import split_lookup
from calendar_reader import CalendarDay, CalendarError, Event
from chihaya import MainWindow
from claude_reply import ClaudeError, Reply
from task_chat import (
    MAIL_TITLE, Operation, Proposal, TaskAction, TaskOutcome, TaskReply, apply_task_reply, approve, correct_claim,
    requests_change, task_context, time_budget, unavailable_context,
)
from tasks import TaskError, TaskStore

NOW = datetime(2026, 12, 24, 10, 0)
TODAY = NOW.date()


def reply(mode: str, *operations: Operation, text: str = "OK.") -> TaskReply:
    return TaskReply(text, "neutral", TaskAction(mode, operations))


class StoreCase(unittest.TestCase):
    def setUp(self) -> None:
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "tasks.sqlite3"
        self.store = TaskStore(self.path)

    def add(self, title: str, **fields: str) -> int:
        return self.store.add(title, fields.pop("deadline", ""), fields.pop("minutes", ""),
                              fields.pop("planned", ""), today=TODAY, **fields)

    def titles(self) -> list[str]:
        return [task.title for task in self.store.open_tasks()]

    def apply(self, answer: Reply, message: str = "please", **options: object) -> TaskOutcome:
        return apply_task_reply(answer, message, self.store, NOW, **options)


class NothingIsDroppedTests(StoreCase):
    def test_changes_sent_with_mode_none_are_staged_and_the_success_claim_is_not_shown(self) -> None:
        outcome = self.apply(reply("none", Operation("add", title="Buy milk"), text="Done, I added it!"))
        self.assertFalse(outcome.changed)
        self.assertEqual(self.titles(), [])
        self.assertNotIn("Done", outcome.reply.reply)
        self.assertIn("Nothing was changed yet", outcome.reply.reply)
        assert outcome.proposal is not None
        approve(outcome.proposal, self.store, NOW, False)
        self.assertEqual(self.titles(), ["Buy milk"])

    def test_a_claim_without_operations_is_contradicted(self) -> None:
        for text in ("已经帮你加到待办了。", "我帮你记下了。", "I've added it to your list.", "It has been removed."):
            with self.subTest(text=text):
                self.assertNotEqual(correct_claim(text, True), text)
        for text in ("你已经很努力了。", "已经清楚了。", "要我帮你加到待办吗？", "Shall I add it?", "You have two tasks left."):
            with self.subTest(text=text):
                self.assertEqual(correct_claim(text, True), text)

    def test_an_extra_change_sent_with_an_approval_is_staged(self) -> None:
        pending = Proposal((Operation("add", title="First"),))
        outcome = self.apply(reply("approve_pending", Operation("add", title="First"), Operation("add", title="Second")),
                             pending=pending)
        self.assertEqual(self.titles(), ["First"])
        assert outcome.proposal is not None
        self.assertEqual([op.title for op in outcome.proposal.operations], ["Second"])

    def test_messages_that_ask_for_a_change_are_recognised(self) -> None:
        for message in ("下午有空吗？顺便把牙医加到待办", "取消明天的课，然后看看有没有空", "When am I free? Also add gym"):
            self.assertTrue(requests_change(message), message)
        for message in ("我今天下午还有哪些空档？", "When am I free tomorrow?", "帮我排一下投履历和复习"):
            self.assertFalse(requests_change(message), message)


class ConfirmationTests(StoreCase):
    def test_changes_decided_after_reading_events_wait(self) -> None:
        outcome = self.apply(reply("execute", Operation("add", title="Injected")), after_lookup=True)
        self.assertEqual(self.titles(), [])
        self.assertIsNotNone(outcome.proposal)

    def test_an_approval_decided_after_reading_events_keeps_the_proposal_waiting(self) -> None:
        pending = Proposal((Operation("add", title="Waiting"),))
        outcome = self.apply(reply("approve_pending"), pending=pending, after_lookup=True)
        self.assertEqual(self.titles(), [])
        self.assertIs(outcome.proposal, pending)

    def test_a_proposed_undo_waits_and_then_runs(self) -> None:
        done = self.apply(reply("execute", Operation("add", title="Keep")))
        staged = self.apply(reply("propose", Operation("undo"), text="Undo it?"), last_undo=done.undo)
        self.assertEqual(self.titles(), ["Keep"])
        assert staged.proposal is not None
        self.assertTrue(approve(staged.proposal, self.store, NOW, False).undone)
        self.assertEqual(self.titles(), [])

    def test_bulk_edits_and_replaced_notes_wait_but_a_single_edit_runs(self) -> None:
        first, second = self.add("One", notes="old notes"), self.add("Two")
        bulk = self.apply(reply("execute", Operation("complete", target=f"#{first}"),
                                Operation("complete", target=f"#{second}")))
        notes = self.apply(reply("execute", Operation("update", target=f"#{first}", notes="new")))
        self.assertTrue(bulk.proposal and notes.proposal)
        self.assertEqual(self.titles(), ["One", "Two"])
        self.assertTrue(self.apply(reply("execute", Operation("complete", target=f"#{second}"))).changed)


class MailTitleTests(StoreCase):
    SECRET = "Offer letter from Contoso"

    def test_email_titles_are_shown_locally_but_never_kept_for_the_model(self) -> None:
        self.store.add_mail_action("message-1", self.SECRET, "", today=TODAY)
        self.store.add_mail_action("message-2", self.SECRET + " (copy)", "", today=TODAY)
        self.assertNotIn(self.SECRET, task_context(self.store, NOW))
        answers = {
            "list": reply("none", Operation("list")),
            "plan": reply("none", Operation("plan", minutes="60")),
            "ambiguous": reply("execute", Operation("complete", target="Contoso")),
            "propose": reply("propose", Operation("complete", target="#1")),
            "execute": reply("execute", Operation("complete", target="#1")),
        }
        for name, answer in answers.items():
            with self.subTest(name):
                outcome = self.apply(answer)
                self.assertIn(self.SECRET, outcome.reply.reply)
                self.assertNotIn(self.SECRET, outcome.memory)
                self.assertIn(MAIL_TITLE, outcome.memory)
                if outcome.proposal is not None:
                    self.assertNotIn(self.SECRET, task_context(self.store, NOW, outcome.proposal))


class ContextTests(StoreCase):
    def test_the_newest_tasks_are_kept_and_the_omission_is_stated(self) -> None:
        for number in range(43):
            self.add(f"Task {number}")
        data = json.loads(task_context(self.store, NOW))
        self.assertEqual(len(data["open_tasks"]), 40)
        self.assertEqual(data["open_tasks"][-1]["title"], "Task 42")
        self.assertIn("40 of 43", data["open_tasks_note"])

    def test_an_unreadable_store_still_gives_the_date(self) -> None:
        data = json.loads(unavailable_context(NOW))
        self.assertIn("2026-12-24", data["today"])
        self.assertIn("unavailable", data["tasks_note"])
        self.assertNotIn("open_tasks", data)

    def test_lookup_days_that_are_left_out_are_returned(self) -> None:
        dates = [(TODAY + timedelta(days=offset)).isoformat() for offset in (0, 1, 2, 3, 4, 60)]
        days, skipped = split_lookup([*dates, "nonsense", dates[0]], TODAY)
        self.assertEqual([day.isoformat() for day in days], dates[:4])
        self.assertEqual([day.isoformat() for day in skipped], dates[4:])


class ParsingTests(StoreCase):
    def test_durations(self) -> None:
        cases = {
            "1.5 hours": 90, "I have 1.5 hours, what should I do?": 90, "0.5 hour": 30, "2 hours": 120, "2 hrs": 120,
            "2 hours 30 minutes": 150, "2 hours and 15 min": 135, "an hour": 60, "an hour and a half": 90,
            "one and a half hours": 90, "half an hour": 30, "45 minutes": 45, "90-minute": 90,
            "一个半小时": 90, "半小时": 30, "半个小时": 30, "一小时": 60, "两个小时": 120, "两个半小时": 150,
            "1小时30分钟": 90, "一小时二十分钟": 80, "十五分钟": 15, "四十五分钟": 45, "1.5小时": 90, "三小時": 180,
            "一百二十分钟": None, "今天做什么": None,
        }
        for text, minutes in cases.items():
            with self.subTest(text=text):
                self.assertEqual(time_budget(text), minutes)

    def test_month_and_day_roll_forward_only_when_long_past(self) -> None:
        self.assertEqual(month_day(1, 5, TODAY), date(2027, 1, 5))
        self.assertEqual(month_day(12, 20, TODAY), date(2026, 12, 20))
        self.assertEqual(month_day(12, 31, TODAY), date(2026, 12, 31))
        self.assertEqual(month_day(2, 29, date(2027, 12, 24)), date(2028, 2, 29))
        for month, day in ((2, 30), (13, 1), (2, 29)):
            with self.subTest(month=month, day=day), self.assertRaises(ValueError):
                month_day(month, day, TODAY)

    def test_the_add_receipt_shows_the_resolved_date(self) -> None:
        outcome = self.apply(reply("execute", Operation("add", title="Report", date="tomorrow", field="deadline")))
        self.assertIn("2026-12-25", outcome.reply.reply)


class UndoTests(StoreCase):
    def test_ids_are_never_reused(self) -> None:
        first = self.add("First")
        self.store.delete(first)
        self.assertGreater(self.add("Second"), first)
        reopened = TaskStore(self.path)
        last = max(task.id for task in reopened.list_tasks())
        reopened.delete(last)
        self.assertGreater(reopened.add("Third", "", "", "", today=TODAY), last)

    def test_undo_refuses_to_overwrite_a_later_manual_edit(self) -> None:
        task = self.add("Report")
        outcome = self.apply(reply("execute", Operation("update", target=f"#{task}", minutes="30")))
        self.store.edit_details(task, "Report v2", "", "45", "", today=TODAY)
        assert outcome.undo is not None
        with self.assertRaises(TaskError):
            outcome.undo.run(self.store)
        saved, = self.store.open_tasks()
        self.assertEqual((saved.title, saved.minutes), ("Report v2", 45))

    def test_undo_of_several_changes_is_all_or_nothing(self) -> None:
        outcome = self.apply(reply("execute", Operation("add", title="A"), Operation("add", title="B")))
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("CREATE TRIGGER fail_a BEFORE DELETE ON tasks WHEN old.title = 'A' "
                       "BEGIN SELECT RAISE(ABORT, 'no'); END")
        assert outcome.undo is not None
        with self.assertRaises(TaskError):
            outcome.undo.run(self.store)
        self.assertEqual(self.titles(), ["A", "B"])
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("DROP TRIGGER fail_a")
        outcome.undo.run(self.store)
        self.assertEqual(self.titles(), [])


class WindowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        folder = Path(directory.name)
        (folder / ".env").write_text("ANTHROPIC_API_KEY=fixture-only\n")
        self.window = MainWindow(folder / "portraits")
        self.addCleanup(self.window.quit_app)
        self.window.mode.setCurrentText("Claude")
        self.zone = self.window.calendar.zone
        self.today = datetime.now(self.zone).date()
        assert self.window.store is not None
        self.store = self.window.store

    def send(self, message: str, answer: Callable[..., Reply]) -> list[dict[str, object]]:
        """Send one message with `answer` in place of the API; returns the keyword arguments of each call."""
        calls: list[dict[str, object]] = []

        def fake(folder: Path, text: str, history: object, **options: object) -> Reply:
            calls.append(options)
            return answer(**options)

        with patch("chihaya.request_reply", side_effect=fake):
            self.window.entry.setText(message)
            self.window.send()
            for _ in range(300):
                if self.window.request is None:
                    return calls
                QTest.qWait(10)
        self.fail("request did not finish")

    def day(self, *events: Event) -> CalendarDay:
        return CalendarDay(self.today, self.zone, (), events, (), datetime.now(self.zone))

    def shown(self) -> str:
        return self.window.history.toPlainText()

    def test_a_failed_request_keeps_the_proposal_for_a_later_yes(self) -> None:
        self.send("I need to buy milk", lambda **_: reply("propose", Operation("add", title="Buy milk")))

        def fail(**_: object) -> Reply:
            raise ClaudeError("Timed out.")

        self.send("what do you think?", fail)
        self.assertIsNotNone(self.window.pending_action)
        self.assertEqual(self.send("好", fail), [])
        self.assertEqual([task.title for task in self.store.open_tasks()], ["Buy milk"])

    def test_yes_reaches_the_model_only_when_nothing_is_waiting(self) -> None:
        self.assertEqual(len(self.send("好", lambda **_: reply("none", text="那我们开始吧。"))), 1)
        self.assertIn("那我们开始吧。", self.shown())

    def test_a_question_that_also_asks_for_a_change_goes_to_the_model(self) -> None:
        calls = self.send("我今天下午有空吗？顺便把牙医加到待办",
                          lambda **_: reply("execute", Operation("add", title="牙医")))
        self.assertIn("task_context", calls[0])
        self.assertEqual([task.title for task in self.store.open_tasks()], ["牙医"])

    def test_a_change_sent_with_a_lookup_is_not_lost(self) -> None:
        start = datetime.combine(self.today, time(12), self.zone)
        lunch = Event("Courses", "Lunch", start, start + timedelta(hours=1), False, True, "lunch")

        def answer(task_context: str) -> Reply:
            if "calendar_events" in json.loads(task_context):
                return reply("none", text="中午有 Lunch。")
            return reply("execute", Operation("lookup_events", date=self.today.isoformat()),
                         Operation("add", title="牙医"))

        with patch.object(self.window.calendar.reader, "read", return_value=self.day(lunch)):
            calls = self.send("把牙医加到待办，再看看今天的课", answer)
        self.assertEqual(len(calls), 2)
        self.assertIn("中午有 Lunch。", self.shown())
        self.assertEqual(self.store.open_tasks(), [])
        assert self.window.pending_action is not None
        self.assertEqual([op.title for op in self.window.pending_action.operations], ["牙医"])

    def test_days_that_were_not_read_are_disclosed_to_the_model_and_the_user(self) -> None:
        dates = [(self.today + timedelta(days=offset)).isoformat() for offset in range(6)]

        def answer(task_context: str) -> Reply:
            if "calendar_events" in json.loads(task_context):
                return reply("none", text="看过了。")
            return reply("lookup", *(Operation("lookup_events", date=value) for value in dates))

        with patch.object(self.window.calendar.reader, "read", return_value=self.day()):
            calls = self.send("这周的课有哪些", answer)
        events = json.loads(str(calls[1]["task_context"]))["calendar_events"]
        self.assertEqual(events["days_not_read"], dates[4:])
        self.assertIn(dates[5], self.shown())

    def test_unreadable_tasks_are_disclosed(self) -> None:
        with patch("chihaya.task_context", side_effect=TaskError("Could not read tasks.")):
            calls = self.send("我该先做什么", lambda **_: reply("none", text="慢慢来。"))
        self.assertIn(self.today.isoformat(), str(calls[0]["task_context"]))
        self.assertIn("待办暂时无法读取", self.shown())

    def test_unreadable_saved_plans_are_not_shown_as_free_time(self) -> None:
        query = CalendarQuery(self.today, time(12), time(18), False, None, True)
        with patch.object(self.window.calendar.reader, "read", return_value=self.day()), \
                patch.object(self.store, "open_tasks", side_effect=TaskError("Could not read tasks.")):
            text, summary = calendar_answer(query, self.window.calendar.reader, self.zone, self.store)
        self.assertIsNone(summary)
        self.assertIn("无法读取", text)
        self.assertNotIn("18:00", text.split("\n", 1)[1])

    def test_a_failed_calendar_answer_keeps_the_proposal(self) -> None:
        self.send("I need to buy milk", lambda **_: reply("propose", Operation("add", title="Buy milk")))
        with patch.object(self.window.calendar.reader, "read", side_effect=CalendarError("Offline.")):
            self.send("我今天下午还有哪些空档？", lambda **_: reply("none"))
        self.assertIsNotNone(self.window.pending_action)


if __name__ == "__main__":
    unittest.main()

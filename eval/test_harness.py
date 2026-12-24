"""Self-tests for the harness: python -m unittest eval.test_harness"""
import copy
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from eval.checks import CASES, SuiteError, load_suite, validate
from eval.compare import compare, mismatches
from eval.harness import PLACEHOLDER_KEY, call_cost, httpx2, run_case, tasks
from eval.report import markdown, summarize

SECRET = "sk-real-secret"


def case(**changes):
    base = {"id": "T1", "category": "TEST", "title": "t", "expected": "e",
            "turns": [{"user": "hello there", "script": [{"reply": "hi"}]}], "checks": [{"db_unchanged": True}]}
    return {**base, **changes}


def llm_fault(**rule):
    return run_case(case(turns=[{"user": "hello there", "script": [rule]}]))


def server(status=200, action=None):
    """A stand-in for the network layer below the harness, so the live path runs without a paid call."""
    seen = []

    class Fake(httpx2.BaseTransport):
        def handle_request(self, request):
            seen.append(dict(request.headers))
            if status != 200:
                return httpx2.Response(status, json={"type": "error", "error": {"type": "x", "message": "no"}})
            text = json.dumps({"reply": "ok", "expression": "neutral",
                               "action": action or {"mode": "none", "operations": []}})
            return httpx2.Response(200, json={
                "id": "m", "type": "message", "role": "assistant", "model": "claude-haiku-5-5",
                "content": [{"type": "text", "text": text}], "stop_reason": "end_turn", "stop_sequence": None,
                "usage": {"input_tokens": 1000, "output_tokens": 200}})
    return Fake, seen


class HarnessTests(unittest.TestCase):
    def test_llm_faults_reach_the_user_as_errors(self):
        for rule, expected in (({"timeout": True}, "超时"), ({"http": 429}, "上限"), ({"http": 500}, "HTTP 500"),
                               ({"malformed": True}, "没有返回完整的回复")):
            with self.subTest(rule=rule):
                result = llm_fault(**rule)
                self.assertEqual(result["status"], "pass", result["failure_reason"])
                self.assertIn(expected, result["turns"][0]["status"])
                self.assertEqual(len(result["turns"][0]["requests"]), 1)

    def test_write_fault_and_database_diff(self):
        add = {"reply": "ok", "mode": "execute", "ops": [{"kind": "add", "title": "A"}]}
        turn = {"user": "add A", "script": [add]}
        saved = run_case(case(turns=[turn]))
        self.assertEqual(saved["status"], "fail")
        self.assertEqual([row["title"] for row in saved["db_diff"]["tasks"]["added"]], ["A"])
        blocked = run_case(case(turns=[{**turn, "faults": [{"seam": "run", "match": "add", "message": "disk full"}]}]))
        self.assertEqual((blocked["status"], blocked["db_diff"]), ("pass", {}))
        self.assertIn("disk full", blocked["turns"][0]["replies"][0])

    def test_unscripted_request_and_app_crash_are_never_a_pass(self):
        self.assertEqual(run_case(case(turns=[{"user": "hello there", "script": []}]))["status"], "harness_error")
        with patch("task_chat.apply_task_reply", side_effect=RuntimeError("boom")):
            crashed = run_case(case())
        self.assertEqual(crashed["status"], "fail")
        self.assertIn("boom", crashed["failure_reason"])

    def test_real_profile_folder_and_production_seams_are_untouched(self):
        original = tasks.TaskStore.transaction, tasks.datetime
        with TemporaryDirectory() as profile, patch.dict(os.environ, {"LOCALAPPDATA": profile}):
            run_case(case())
            self.assertEqual(list(Path(profile).iterdir()), [])
            self.assertEqual(os.environ["LOCALAPPDATA"], profile)
        self.assertEqual((tasks.TaskStore.transaction, tasks.datetime), original)

    def test_live_path_accounts_cost_and_never_stores_the_key(self):
        live = case(turns=[{"user": "hello there"}])
        fake, seen = server()
        with patch.object(httpx2, "HTTPTransport", fake):
            result = run_case(live, live_key=SECRET)
        self.assertEqual(result["status"], "pass", result["failure_reason"])
        self.assertIn(SECRET, str(seen))
        self.assertNotIn(PLACEHOLDER_KEY, str(seen))
        self.assertNotIn(SECRET, json.dumps(result))
        self.assertEqual((result["input_tokens"], result["output_tokens"]), (1000, 200))
        self.assertAlmostEqual(result["cost_usd"], 0.0002)

    def test_live_api_errors_are_not_scored_as_model_failures(self):
        fake, _ = server(status=429)
        with patch.object(httpx2, "HTTPTransport", fake):
            result = run_case(case(turns=[{"user": "hello there"}]), live_key=SECRET)
        self.assertEqual((result["status"], result["failure_reason"]), ("infra_error", "HTTP 429"))

    def test_unknown_model_cost_is_unknown(self):
        self.assertIsNone(call_cost("some-model", 10, 10))
        self.assertAlmostEqual(call_cost("claude-haiku-5-5", 200_000, 1000), 0.1025)


class SuiteTests(unittest.TestCase):
    def test_suites_load_and_bad_cases_are_rejected(self):
        self.assertEqual(len(load_suite(CASES / "deterministic.yaml", scripted=True)), 30)
        self.assertEqual(len(load_suite(CASES / "live.yaml", scripted=False)), 21)
        for bad in (case(checks=[{"nope": True}]), case(turns=[{"user": "x", "scirpt": []}]),
                    case(turns=[{"user": "x"}]), case(checks=[{"llm_called": {"turn": 5}}])):
            with self.subTest(bad=bad), self.assertRaises(SuiteError):
                validate(bad, scripted=True)


def result(name, status, attempt=1, cost=0.01):
    return {"case_id": name, "category": "C", "title": name, "expected": "e", "attempt": attempt, "status": status,
            "passed": status == "pass", "failure_reason": "" if status == "pass" else "why | not", "latency_ms": 100.0,
            "input_tokens": 10, "output_tokens": 5, "cost_usd": cost, "outbound_leaks": []}


def saved(*results, **meta):
    return {"meta": {"tier": "live", "suite_sha256": "s", "production_sha256": "p", "model": "m", "k": 2,
                     "generated_at": "now", "git_commit": "c", "production_files_modified": False, **meta},
            "summary": summarize(results), "results": list(results)}


class ReportTests(unittest.TestCase):
    before = saved(result("a", "pass"), result("a", "fail", 2), result("b", "pass"), result("b", "pass", 2),
                   result("c", "pass"), result("c", "infra_error", 2))

    def test_pass_at_1_and_pass_hat_k_exclude_incomplete_cases(self):
        overall = self.before["summary"]["overall"]
        self.assertEqual((overall["pass_at_1"], overall["pass_hat_k"], overall["complete_cases"]), (2, 1, 2))
        self.assertEqual(overall["invalid_attempts"], 1)
        self.assertIn("why \\| not", markdown(self.before))

    def test_compare_reports_changes_and_refuses_different_suites(self):
        after = saved(result("a", "pass"), result("a", "pass", 2), result("b", "fail"), result("b", "pass", 2),
                      result("c", "pass"), result("c", "pass", 2))
        text, regressions = compare(self.before, after)
        self.assertEqual(regressions, 1)
        self.assertIn("## Regressions (1)", text)
        self.assertIn("## Improvements (1)", text)
        self.assertIn("## Not gradable (1)", text)
        self.assertEqual(mismatches(self.before, after), [])
        other = copy.deepcopy(after)
        other["meta"]["suite_sha256"] = "changed"
        self.assertIn("frozen suite hash differs", mismatches(self.before, other)[0])


if __name__ == "__main__":
    unittest.main()

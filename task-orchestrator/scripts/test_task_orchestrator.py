#!/usr/bin/env python3
"""Behavior tests for the ledger CLI and the Stop hook, run end to end via subprocess."""

import json
import os
import shlex
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
SESSION = "test-session"


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env = {**os.environ, "TASK_ORCHESTRATOR_RUNS_DIR": self.tmp.name, "CLAUDE_CODE_SESSION_ID": SESSION}

    def tearDown(self):
        self.tmp.cleanup()

    def ledger(self, *args, ok=True):
        r = subprocess.run([sys.executable, HERE / "ledger.py", *args], env=self.env, capture_output=True, text=True)
        if ok:
            self.assertEqual(r.returncode, 0, r.stderr)
        else:
            self.assertNotEqual(r.returncode, 0, r.stdout)
        return r

    def stop(self, session=SESSION):
        r = subprocess.run(
            [sys.executable, HERE / "stop_guard.py"],
            env=self.env,
            input=json.dumps({"session_id": session, "hook_event_name": "Stop", "stop_hook_active": False}),
            capture_output=True,
            text=True,
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout) if r.stdout.strip() else {}

    def three_tasks(self):
        self.ledger("init", "--goal", "g")
        self.ledger("add", "T1", "--title", "one", "--acceptance", "a")
        self.ledger("add", "T2", "--title", "two", "--deps", "T1", "--acceptance", "a")
        self.ledger("add", "T3", "--title", "three", "--acceptance", "a")


class StopGuardTest(Base):
    def test_session_without_ledger_is_never_blocked(self):
        self.assertEqual(self.stop("other-session"), {})

    def test_ready_tasks_block_and_name_the_tasks(self):
        self.three_tasks()
        out = self.stop()
        self.assertEqual(out["decision"], "block")
        self.assertIn("T1", out["reason"])
        self.assertIn("T3", out["reason"])
        self.assertNotIn("T2 (", out["reason"])
        self.assertIn("Do NOT ask the user", out["reason"])
        self.assertIn(shlex.quote(str(HERE / "ledger.py")), out["reason"])

    def test_running_task_allows_stop_and_tells_the_user_what_it_waits_on(self):
        self.three_tasks()
        self.ledger("set", "T1", "--status", "running")
        out = self.stop()
        self.assertNotIn("decision", out)
        self.assertIn("T1", out["systemMessage"])

    def test_blocked_dependency_chain_propagates_so_the_run_can_close(self):
        self.ledger("init", "--goal", "g")
        self.ledger("add", "A", "--title", "a", "--acceptance", "x")
        self.ledger("add", "B", "--title", "b", "--deps", "A", "--acceptance", "x")
        self.ledger("add", "C", "--title", "c", "--deps", "B", "--acceptance", "x")
        self.ledger("set", "A", "--status", "blocked", "--note", "down")
        self.assertIn("close", self.stop()["reason"])
        self.ledger("close")
        board = self.ledger("status").stdout
        self.assertIn("C      blocked", board)

    def test_notes_and_decisions_do_not_count_as_progress(self):
        self.three_tasks()
        for i in range(3):
            self.ledger("decide", "T1", "--question", f"q{i}", "--choice", "x")
            self.assertEqual(self.stop()["decision"], "block")
        self.ledger("set", "T1", "--note", "still thinking")
        self.assertNotIn("decision", self.stop())

    def test_dependency_unlocks_after_done(self):
        self.three_tasks()
        self.ledger("set", "T1", "--status", "done")
        self.ledger("set", "T3", "--status", "done")
        self.assertIn("T2", self.stop()["reason"])

    def test_all_terminal_but_unclosed_demands_final_report(self):
        self.three_tasks()
        self.ledger("set", "T1", "--status", "done")
        self.ledger("gate", "T2", "--question", "merge?", "--default", "leave PR open", "--why-human", "merge is irreversible")
        self.ledger("set", "T3", "--status", "done")
        out = self.stop()
        self.assertEqual(out["decision"], "block")
        self.assertIn("close", out["reason"])
        self.ledger("close")
        self.assertEqual(self.stop(), {})

    def test_task_stuck_behind_blocked_dep_does_not_hold_the_session(self):
        self.three_tasks()
        self.ledger("set", "T1", "--status", "blocked", "--note", "upstream down")
        self.ledger("set", "T3", "--status", "done")
        self.assertIn("close", self.stop()["reason"])
        self.ledger("close")
        board = self.ledger("status").stdout
        self.assertIn("T2     blocked", board)

    def test_unchanged_ledger_stops_blocking_after_three_tries(self):
        self.three_tasks()
        for _ in range(3):
            self.assertEqual(self.stop()["decision"], "block")
        out = self.stop()
        self.assertNotIn("decision", out)
        self.assertIn("unchanged", out["systemMessage"])

    def test_progress_resets_the_idle_counter(self):
        self.three_tasks()
        for _ in range(3):
            self.stop()
        self.ledger("set", "T3", "--status", "done")
        self.assertEqual(self.stop()["decision"], "block")

    def test_corrupt_ledger_allows_stop(self):
        path = Path(self.tmp.name) / SESSION / "ledger.json"
        path.parent.mkdir(parents=True)
        path.write_text("{not json")
        r = subprocess.run(
            [sys.executable, HERE / "stop_guard.py"],
            env=self.env, input=json.dumps({"session_id": SESSION}), capture_output=True, text=True,
        )
        self.assertEqual(r.returncode, 0)
        self.assertEqual(r.stdout.strip(), "")


class LedgerCliTest(Base):
    def test_repeated_deps_flags_accumulate(self):
        self.ledger("init", "--goal", "g")
        self.ledger("add", "T1", "--title", "a", "--acceptance", "a")
        self.ledger("add", "T2", "--title", "b", "--acceptance", "a")
        self.ledger("add", "T3", "--title", "c", "--deps", "T1", "--deps", "T2", "--acceptance", "a")
        self.assertIn("deps=T1,T2", self.ledger("status").stdout)

    def test_gate_requires_a_reason_only_a_human_can_decide(self):
        self.three_tasks()
        self.ledger("gate", "T3", "--question", "continue?", "--default", "yes", ok=False)

    def test_decide_records_choice_and_keeps_task_dispatchable(self):
        self.three_tasks()
        self.ledger("decide", "T3", "--question", "naming?", "--choice", "FooRepo")
        board = self.ledger("status").stdout
        self.assertIn("decided T3: naming? -> FooRepo", board)
        self.assertIn("T3 (three)", self.stop()["reason"])

    def test_user_requested_pause_lets_the_session_stop_until_resumed(self):
        self.three_tasks()
        self.ledger("pause", "--user-quote", "pause after T1")
        self.assertEqual(self.stop(), {})
        self.ledger("resume")
        self.assertEqual(self.stop()["decision"], "block")

    def test_close_refuses_while_tasks_open(self):
        self.three_tasks()
        self.assertIn("T1", self.ledger("close", ok=False).stderr)

    def test_parking_states_require_a_reason(self):
        self.three_tasks()
        self.ledger("set", "T1", "--status", "blocked", ok=False)
        self.ledger("set", "T1", "--status", "blocked", "--note", "x")
        self.ledger("set", "T1", "--note", "", ok=False)
        self.ledger("set", "T1", "--status", "dropped", "--note", "user cancelled")

    def test_add_requires_known_deps_and_acceptance(self):
        self.ledger("init", "--goal", "g")
        self.ledger("add", "T1", "--title", "x", "--deps", "T9", "--acceptance", "a", ok=False)
        self.ledger("add", "T1", "--title", "x", ok=False)

    def test_init_and_add_are_idempotent(self):
        self.three_tasks()
        self.ledger("init", "--goal", "g")
        self.ledger("add", "T3", "--title", "three", "--acceptance", "a")
        self.ledger("add", "T3", "--title", "changed", "--acceptance", "a", ok=False)

    def test_new_run_after_close_archives_the_old_ledger(self):
        self.three_tasks()
        for goal in ("second", "third"):
            self.ledger("abort", "--reason", "restart")
            self.ledger("init", "--goal", goal)
        self.assertIn("third", self.ledger("status").stdout)
        self.assertEqual(len(list((Path(self.tmp.name) / SESSION).glob("ledger-*.json"))), 2)

    def test_missing_session_id_is_an_error(self):
        env = {k: v for k, v in self.env.items() if k != "CLAUDE_CODE_SESSION_ID"}
        r = subprocess.run([sys.executable, HERE / "ledger.py", "status"], env=env, capture_output=True, text=True)
        self.assertEqual(r.returncode, 2)


class LedgerHooksTest(Base):
    """Behaviors added after the first real runs (parking, gates, visibility, compaction, handoff)."""

    def path(self, session=SESSION):
        return Path(self.tmp.name) / session / "ledger.json"

    def age_running(self, task_id, hours):
        led = json.loads(self.path().read_text())
        for t in led["tasks"]:
            if t["id"] == task_id:
                t["started_at"] = int(time.time() - hours * 3600)
        self.path().write_text(json.dumps(led))

    def session_start(self, source, session=SESSION, cwd=None):
        payload = {"session_id": session, "hook_event_name": "SessionStart", "source": source,
                   "cwd": cwd or os.getcwd()}
        r = subprocess.run([sys.executable, HERE / "session_context.py"], env=self.env,
                           input=json.dumps(payload), capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        return json.loads(r.stdout)["hookSpecificOutput"]["additionalContext"] if r.stdout.strip() else ""

    def test_parked_task_needs_a_reason_lets_the_session_stop_and_keeps_the_run_open(self):
        self.ledger("init", "--goal", "g")
        self.ledger("add", "T1", "--title", "deploy", "--acceptance", "a")
        self.ledger("add", "T2", "--title", "verify", "--deps", "T1", "--acceptance", "a")
        self.ledger("set", "T1", "--status", "parked", ok=False)
        self.ledger("set", "T1", "--status", "parked", "--note", "waiting for the release pipeline")
        out = self.stop()
        self.assertNotIn("decision", out)
        self.assertIn("release pipeline", out["systemMessage"])
        self.assertIn("pipeline the wait", out["systemMessage"])
        self.assertIn("T1", self.ledger("close", ok=False).stderr)

    def test_stale_running_task_blocks_until_reconciled(self):
        self.ledger("init", "--goal", "g")
        self.ledger("add", "T1", "--title", "one", "--acceptance", "a")
        self.ledger("set", "T1", "--status", "running")
        self.assertNotIn("decision", self.stop())
        self.age_running("T1", 7)
        out = self.stop()
        self.assertEqual(out["decision"], "block")
        self.assertIn("parked", out["reason"])
        self.assertIn("STALE", self.ledger("status").stdout)
        self.ledger("set", "T1", "--status", "running")
        self.assertNotIn("decision", self.stop())

    def test_answer_reopens_a_gated_task_and_clears_its_gate(self):
        self.three_tasks()
        self.ledger("gate", "T3", "--question", "merge?", "--default", "no", "--why-human", "irreversible")
        self.ledger("answer", "T1", "--choice", "x", ok=False)
        self.ledger("answer", "T3", "--choice", "merge it")
        board = self.ledger("status").stdout
        self.assertNotIn("gate T3", board)
        self.assertIn("decided T3: merge? -> merge it", board)
        self.assertIn("T3 (three)", self.stop()["reason"])

    def test_leaving_needs_human_by_set_also_clears_the_gate(self):
        self.three_tasks()
        self.ledger("gate", "T3", "--question", "merge?", "--default", "no", "--why-human", "irreversible")
        self.ledger("set", "T3", "--status", "done")
        self.assertNotIn("gate T3", self.ledger("status").stdout)

    def test_allowed_stop_shows_the_board_once_until_it_changes(self):
        self.three_tasks()
        self.ledger("set", "T1", "--status", "running")
        first = self.stop()["systemMessage"]
        self.assertIn("0/3 done", first)
        self.assertEqual(self.stop(), {})
        self.ledger("set", "T3", "--status", "running")
        self.assertIn("running T1,T3", self.stop()["systemMessage"])

    def test_block_reason_carries_the_board(self):
        self.three_tasks()
        self.assertIn("[0/3 done · ready T1,T3]", self.stop()["reason"])

    def test_compaction_puts_the_ledger_back_into_context(self):
        self.three_tasks()
        text = self.session_start("compact")
        self.assertIn("goal: g", text)
        self.assertIn("T2", text)
        self.assertEqual(self.session_start("compact", session="unrelated"), "")

    def test_new_session_in_same_directory_learns_about_open_ledger(self):
        self.three_tasks()
        cwd = json.loads(self.path().read_text())["cwd"]
        self.assertIn(SESSION, self.session_start("startup", session="new", cwd=cwd))
        self.assertEqual(self.session_start("startup", session="new", cwd="/somewhere/else"), "")
        self.ledger("abort", "--reason", "done with it")
        self.assertEqual(self.session_start("startup", session="new", cwd=cwd), "")

    def test_adopt_moves_an_open_ledger_and_requeues_running_tasks(self):
        self.three_tasks()
        self.ledger("set", "T1", "--status", "running")
        env_new = {**self.env, "CLAUDE_CODE_SESSION_ID": "new"}
        r = subprocess.run([sys.executable, HERE / "ledger.py", "adopt", SESSION], env=env_new,
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("T1     pending", r.stdout)
        self.assertEqual(self.stop(), {})  # old session no longer has a ledger
        self.assertEqual(self.stop("new")["decision"], "block")
        r = subprocess.run([sys.executable, HERE / "ledger.py", "adopt", SESSION], env=env_new,
                           capture_output=True, text=True)
        self.assertNotEqual(r.returncode, 0)

    def test_list_shows_open_ledgers_across_sessions(self):
        self.three_tasks()
        out = self.ledger("list").stdout
        self.assertIn(SESSION, out)
        self.assertIn("0/3 done", out)
        self.ledger("abort", "--reason", "x")
        self.assertIn("no open ledgers", self.ledger("list").stdout)


if __name__ == "__main__":
    unittest.main()

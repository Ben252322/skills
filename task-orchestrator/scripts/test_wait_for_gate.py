#!/usr/bin/env python3
"""Tests for wait_for_gate.py: pure functions + main() flows with a scripted gh."""
import importlib.util
import json
import sys
import unittest
from pathlib import Path
from unittest import mock

spec = importlib.util.spec_from_file_location(
    "wfg", str(Path(__file__).resolve().with_name("wait_for_gate.py")))
wfg = importlib.util.module_from_spec(spec)
spec.loader.exec_module(wfg)

HEAD = "a" * 40
FRESH = "b" * 40
STALE = "c" * 40


def run_rec(rid, status, conclusion, sha=HEAD):
    return {"databaseId": rid, "status": status, "conclusion": conclusion,
            "headSha": sha, "createdAt": "2026-12-28T00:00:00Z"}


class PureFunctions(unittest.TestCase):
    def test_infra_classification(self):
        self.assertTrue(wfg.is_infra_failure("worker: Connection reset by peer"))
        self.assertTrue(wfg.is_infra_failure("clone of submodule ui failed"))
        self.assertTrue(wfg.is_infra_failure("The runner has received a shutdown signal"))
        self.assertFalse(wfg.is_infra_failure("AssertionError: expected 2 rows, got 3"))
        self.assertFalse(wfg.is_infra_failure(""))
        # PAT expiry is its own (non-retriable) class, deliberately not infra
        self.assertFalse(wfg.is_infra_failure("fatal: could not read Username for 'https://github.com'"))
        self.assertTrue(wfg.PAT_EXPIRY.search("fatal: could not read Username for 'https://github.com'"))

    def test_backoff(self):
        self.assertEqual(wfg.next_poll(10, 60), 60)      # floor
        self.assertEqual(wfg.next_poll(60, 60), 90)      # 1.5x
        self.assertEqual(wfg.next_poll(500, 60), wfg.POLL_CAP)  # cap

    def test_pick_run(self):
        runs = [run_rec(2, "completed", "success", sha="d" * 40), run_rec(1, "completed", "success")]
        picked = wfg.pick_run(json.dumps(runs), HEAD)
        self.assertEqual(picked["databaseId"], 1)
        self.assertIsNone(wfg.pick_run("not json", HEAD))


class Flows(unittest.TestCase):
    def scripted(self, responses, calls):
        """responses: list of (rc, stdout) consumed per gh call."""

        def fake_gh(args, timeout=60):
            calls.append(args)
            return responses.pop(0) if responses else (1, "exhausted")

        return fake_gh

    def run_main(self, argv, gh_impl, sleeps):
        with mock.patch.object(wfg, "gh", gh_impl), \
             mock.patch.object(wfg.time, "sleep", lambda s: sleeps.append(s)), \
             mock.patch.object(wfg.subprocess, "run", lambda cmd, shell=False: mock.Mock(returncode=0)) as pol:
            rc = wfg.main(argv)
        return rc, pol

    def base_pr_view(self):
        return (0, json.dumps({"headRefName": "task/x", "headRefOid": HEAD, "baseRefOid": STALE}))

    def test_green_but_drifted_exits_3(self):
        calls, sleeps = [], []
        responses = [
            self.base_pr_view(),
            (0, json.dumps([run_rec(10, "completed", "success")])),          # run list
            (0, FRESH),                                                      # branches --jq: plain sha
            self.base_pr_view(),                                             # pr_info re-read
        ]
        rc, _ = self.run_main(["--repo", "o/r", "--pr", "1"], self.scripted(responses, calls), sleeps)
        self.assertEqual(rc, 3)

    def test_green_fresh_exits_0(self):
        calls, sleeps = [], []
        responses = [
            (0, json.dumps({"headRefName": "task/x", "headRefOid": HEAD, "baseRefOid": FRESH})),
            (0, json.dumps([run_rec(11, "completed", "success")])),
            (0, FRESH),  # branches --jq: fake gh returns the plain sha
            (0, json.dumps({"headRefName": "task/x", "headRefOid": HEAD, "baseRefOid": FRESH})),
        ]
        with mock.patch.object(wfg, "gh", self.scripted(responses, calls)), \
             mock.patch.object(wfg.time, "sleep", lambda s: sleeps.append(s)):
            rc = wfg.main(["--repo", "o/r", "--pr", "1"])
        self.assertEqual(rc, 0)

    def test_infra_failure_reruns_once_then_green(self):
        calls, sleeps = [], []
        responses = [
            (0, json.dumps({"headRefName": "task/x", "headRefOid": HEAD, "baseRefOid": FRESH})),
            (0, json.dumps([run_rec(12, "completed", "failure")])),          # red
            (0, "error: clone of submodule ui failed"),                      # log-failed: infra (NOT PAT signature)
            (0, ""),                                                         # rerun ok
            (0, json.dumps([run_rec(12, "in_progress", None)])),             # rerunning
            (0, '{"jobs": []}'),                                             # jobs probe
            (0, json.dumps([run_rec(12, "completed", "success")])),          # green
            (0, FRESH),                                                      # branches --jq: plain sha
            (0, json.dumps({"headRefName": "task/x", "headRefOid": HEAD, "baseRefOid": FRESH})),
        ]
        with mock.patch.object(wfg, "gh", self.scripted(responses, calls)), \
             mock.patch.object(wfg.time, "sleep", lambda s: sleeps.append(s)):
            rc = wfg.main(["--repo", "o/r", "--pr", "1", "--rerun-infra"])
        self.assertEqual(rc, 0)
        reruns = [c for c in calls if c[:2] == ["run", "rerun"]]
        self.assertEqual(len(reruns), 1, "infrastructure rerun must happen exactly once")

    def test_pat_expiry_never_reruns(self):
        calls, sleeps = [], []
        responses = [
            (0, json.dumps({"headRefName": "task/x", "headRefOid": HEAD, "baseRefOid": FRESH})),
            (0, json.dumps([run_rec(16, "completed", "failure")])),
            (0, "fatal: could not read Username for 'https://github.com'"),  # PAT signature
        ]
        rc, _ = self.run_main(["--repo", "o/r", "--pr", "1", "--rerun-infra"],
                              self.scripted(responses, calls), sleeps)
        self.assertEqual(rc, 2)
        self.assertFalse([c for c in calls if c[:2] == ["run", "rerun"]],
                         "PAT expiry must not trigger a rerun")

    def test_cancelled_twice_exits_2(self):
        calls, sleeps = [], []
        responses = [
            (0, json.dumps({"headRefName": "task/x", "headRefOid": HEAD, "baseRefOid": FRESH})),
            (0, json.dumps([run_rec(17, "completed", "cancelled")])),
            (0, json.dumps([run_rec(17, "completed", "cancelled")])),        # same run again
        ]
        rc, _ = self.run_main(["--repo", "o/r", "--pr", "1"],
                              self.scripted(responses, calls), sleeps)
        self.assertEqual(rc, 2)

    def test_action_required_exits_2(self):
        calls, sleeps = [], []
        responses = [
            (0, json.dumps({"headRefName": "task/x", "headRefOid": HEAD, "baseRefOid": FRESH})),
            (0, json.dumps([run_rec(18, "completed", "action_required")])),
        ]
        rc, _ = self.run_main(["--repo", "o/r", "--pr", "1"],
                              self.scripted(responses, calls), sleeps)
        self.assertEqual(rc, 2)

    def test_unclassified_failure_exits_2(self):
        calls, sleeps = [], []
        responses = [
            (0, json.dumps({"headRefName": "task/x", "headRefOid": HEAD, "baseRefOid": FRESH})),
            (0, json.dumps([run_rec(13, "completed", "failure")])),
            (0, "AssertionError: expected 2 rows, got 3"),                   # not infra
        ]
        rc, _ = self.run_main(["--repo", "o/r", "--pr", "1", "--rerun-infra"],
                              self.scripted(responses, calls), sleeps)
        self.assertEqual(rc, 2)

    def test_timeout_exits_4(self):
        calls, sleeps = [], []
        responses = [
            (0, json.dumps({"headRefName": "task/x", "headRefOid": HEAD, "baseRefOid": FRESH})),
            (0, json.dumps([run_rec(14, "in_progress", None)])),
            (0, '{"jobs": []}'),
        ]
        rc, _ = self.run_main(["--repo", "o/r", "--pr", "1", "--max-wait", "0", "--poll", "1"],
                              self.scripted(responses, calls), sleeps)
        self.assertEqual(rc, 4)

    def test_once_pending_exits_1(self):
        calls, sleeps = [], []
        responses = [
            (0, json.dumps({"headRefName": "task/x", "headRefOid": HEAD, "baseRefOid": FRESH})),
            (0, json.dumps([run_rec(15, "in_progress", None)])),
            (0, '{"jobs": []}'),
        ]
        rc, _ = self.run_main(["--repo", "o/r", "--pr", "1", "--once"],
                              self.scripted(responses, calls), sleeps)
        self.assertEqual(rc, 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)

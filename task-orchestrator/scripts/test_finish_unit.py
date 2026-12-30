#!/usr/bin/env python3
"""Tests for finish_unit.py with mocked gh/run — phase order and abort rules."""
import importlib.util
import unittest
from pathlib import Path
from unittest import mock

spec = importlib.util.spec_from_file_location(
    "fu", str(Path(__file__).resolve().with_name("finish_unit.py")))
fu = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fu)


class FinishUnit(unittest.TestCase):
    def test_dry_run_executes_nothing(self):
        with mock.patch.object(fu, "gh", side_effect=AssertionError("dry-run must not call gh")), \
             mock.patch.object(fu, "run", side_effect=AssertionError("dry-run must not run commands")):
            rc = fu.main(["--repo", "o/r", "--pr", "1", "--issues", "2,3",
                          "--worktree", "w", "--dry-run"])
        self.assertEqual(rc, 0)

    def test_policy_failure_aborts_before_merged_check(self):
        calls = []

        def fake_run(cmd, cwd=None):
            calls.append(cmd)
            return (3, "BLOCKED")

        with mock.patch.object(fu, "run", fake_run), \
             mock.patch.object(fu, "gh", side_effect=AssertionError("must not reach gh")):
            rc = fu.main(["--repo", "o/r", "--pr", "1", "--policy-cmd", "node policy.mjs"])
        self.assertEqual(rc, 1)
        self.assertEqual(calls[0], ["sh", "-c", "node policy.mjs"])

    def test_unmerged_pr_aborts(self):
        with mock.patch.object(fu, "run", lambda cmd, cwd=None: (0, "")), \
             mock.patch.object(fu, "pr_state", return_value=(None, "gh error")):
            rc = fu.main(["--repo", "o/r", "--pr", "1"])
        self.assertEqual(rc, 1)

    def test_open_issue_closed_then_verified(self):
        states = iter(["OPEN", "CLOSED"])
        gh_calls = []

        def fake_gh(args):
            gh_calls.append(args)
            if args[:2] == ["issue", "view"]:
                return (0, f'{{"state": "{next(states)}"}}')
            return (0, "")

        with mock.patch.object(fu, "run", lambda cmd, cwd=None: (0, "")), \
             mock.patch.object(fu, "pr_state", return_value=("MERGED", "")), \
             mock.patch.object(fu, "gh", fake_gh):
            rc = fu.main(["--repo", "o/r", "--pr", "1", "--issues", "7"])
        self.assertEqual(rc, 0)
        self.assertIn(["issue", "close", "7", "--repo", "o/r", "--comment", "fixed in #1"], gh_calls)

    def test_issue_not_closed_aborts(self):
        with mock.patch.object(fu, "run", lambda cmd, cwd=None: (0, "")), \
             mock.patch.object(fu, "pr_state", return_value=("MERGED", "")), \
             mock.patch.object(fu, "issue_state", return_value="OPEN"):
            rc = fu.main(["--repo", "o/r", "--pr", "1", "--issues", "7"])
        self.assertEqual(rc, 1)

    def test_bad_issues_exit_5(self):
        with mock.patch.object(fu, "gh", side_effect=AssertionError("must not reach gh")):
            rc = fu.main(["--repo", "o/r", "--pr", "1", "--issues", "7,abc"])
        self.assertEqual(rc, 5)

    def test_post_merge_failure_aborts_before_worktree_done(self):
        ws_calls = []

        def fake_run(cmd, cwd=None):
            if cmd[:1] == ["sh"] and "git -C ui" in cmd[-1]:
                return (2, "conflict")
            if cmd[:3] == ["python3", fu.TASK_WORKSPACE, "done"]:
                ws_calls.append(cmd)
            return (0, "")

        with mock.patch.object(fu, "run", fake_run), \
             mock.patch.object(fu, "pr_state", return_value=("MERGED", "")):
            rc = fu.main(["--repo", "o/r", "--pr", "1", "--cwd", "/tmp",
                          "--post-merge-cmd", "git -C ui fetch origin",
                          "--worktree", "w"])
        self.assertEqual(rc, 1)
        self.assertEqual(ws_calls, [], "worktree cleanup must not run after a failed post-merge step")

    def test_phase_order_policy_merged_issues_postmerge(self):
        seq = []

        def fake_gh(args):
            seq.append("gh:" + " ".join(args[:2]))
            if args[:2] == ["pr", "view"]:
                return (0, '{"state": "MERGED"}')
            if args[:2] == ["issue", "view"]:
                return (0, '{"state": "CLOSED"}')
            return (0, "")

        def fake_run(cmd, cwd=None):
            seq.append("sh:" + cmd[-1][:20])
            return (0, "")

        with mock.patch.object(fu, "gh", fake_gh), \
             mock.patch.object(fu, "run", fake_run):
            rc = fu.main(["--repo", "o/r", "--pr", "1", "--issues", "7",
                          "--policy-cmd", "node policy.mjs",
                          "--post-merge-cmd", "git -C ui fetch"])
        self.assertEqual(rc, 0)
        # real phase order observable through the mocks:
        # policy(sh) → merged check(gh) → issue view(gh) → post-merge(sh)
        self.assertEqual(seq[0], "sh:node policy.mjs")
        self.assertEqual(seq[1], "gh:pr view")
        self.assertEqual(seq[2], "gh:issue view")
        self.assertEqual(seq[-1], "sh:git -C ui fetch")

    def test_happy_path_with_worktree_and_post_merge(self):
        ws_calls = []

        def fake_run(cmd, cwd=None):
            if cmd[:3] == ["python3", fu.TASK_WORKSPACE, "done"]:
                ws_calls.append(cmd)
            return (0, "")

        with mock.patch.object(fu, "run", fake_run), \
             mock.patch.object(fu, "pr_state", return_value=("MERGED", "")):
            rc = fu.main(["--repo", "o/r", "--pr", "1", "--cwd", "/tmp",
                          "--post-merge-cmd", "git -C ui fetch origin",
                          "--worktree", "w", "--delete-branch"])
        self.assertEqual(rc, 0)
        self.assertEqual(ws_calls, [["python3", fu.TASK_WORKSPACE, "done", "w",
                                     "--repo", str(fu.Path("/tmp").resolve()), "--delete-branch"]])


if __name__ == "__main__":
    unittest.main(verbosity=2)

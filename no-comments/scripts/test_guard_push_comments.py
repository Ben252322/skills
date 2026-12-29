#!/usr/bin/env python3
"""guard_push_comments.py 的 CASES 矩阵：stdin JSON -> 期望退出码（fail-open 契约在内）。
运行: python3 -I test_guard_push_comments.py"""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import guard_push_comments as guard  # noqa: E402
from test_check_comments import make_repo  # noqa: E402

GUARD = Path(__file__).resolve().with_name("guard_push_comments.py")


def payload(cmd: str, cwd: Path) -> dict:
    return {"tool_input": {"command": cmd}, "cwd": str(cwd)}


class GuardEvaluateTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.base = {"app.py": "x = 1\n"}
        self.dirty = {"app.py": "x = 1\n# do not remove this line\n"}
        self.clean = {"app.py": "x = 1\ny = 2\n"}

    def tearDown(self):
        self._tmp.cleanup()

    def test_non_push_command_passes(self):
        repo = make_repo(self.tmp, self.base, self.dirty)
        code, _ = guard.evaluate(payload("git status && ls", repo))
        self.assertEqual(code, 0)

    def test_dirty_push_denied_with_findings(self):
        repo = make_repo(self.tmp, self.base, self.dirty)
        code, msg = guard.evaluate(payload("git push origin feat/unit", repo))
        self.assertEqual(code, 2)
        self.assertIn("注释卫生门禁", msg)
        self.assertIn("constraint", msg)
        self.assertIn("app.py:2", msg)

    def test_clean_push_passes(self):
        repo = make_repo(self.tmp, self.base, self.clean)
        code, _ = guard.evaluate(payload("git push origin feat/unit", repo))
        self.assertEqual(code, 0)

    def test_force_push_not_our_business(self):
        # guard_git_push 的管辖范围：跳过扫描，由它拦
        repo = make_repo(self.tmp, self.base, self.dirty)
        code, _ = guard.evaluate(payload("git push --force origin feat/unit", repo))
        self.assertEqual(code, 0)

    def test_cd_target_resolves_repo(self):
        repo = make_repo(self.tmp, self.base, self.dirty)
        code, msg = guard.evaluate(payload(f"cd {repo} && git push origin feat/unit", self.tmp))
        self.assertEqual(code, 2)
        self.assertIn("app.py:2", msg)

    def test_git_dash_C_resolves_repo(self):
        repo = make_repo(self.tmp, self.base, self.dirty)
        code, _ = guard.evaluate(payload(f"git -C {repo} push origin feat/unit", self.tmp))
        self.assertEqual(code, 2)

    def test_report_only_config_warns_but_allows(self):
        repo = make_repo(self.tmp, self.base, self.dirty, cfg={"report_only": True})
        code, msg = guard.evaluate(payload("git push origin feat/unit", repo))
        self.assertEqual(code, 0)
        self.assertIn("report-only", msg)

    def test_broken_checker_fails_open(self):
        repo = make_repo(self.tmp, self.base, self.dirty)
        saved, guard.CHECKER = guard.CHECKER, Path("/nonexistent/check_comments.py")
        try:
            code, msg = guard.evaluate(payload("git push origin feat/unit", repo))
        finally:
            guard.CHECKER = saved
        self.assertEqual(code, 0)
        self.assertIn("fail-open", msg)

    def test_non_git_dir_skips(self):
        code, msg = guard.evaluate(payload("git push origin feat/unit", self.tmp))
        self.assertEqual(code, 0)
        self.assertIn("非 git 仓库", msg)

    def test_churn_push_passes(self):
        repo = make_repo(self.tmp, self.base, self.dirty,
                         extra_commit=({"app.py": "x = 1\ny = 3\n"}, "cleanup"))
        code, _ = guard.evaluate(payload("git push origin feat/unit", repo))
        self.assertEqual(code, 0)


class GuardMainContractTest(unittest.TestCase):
    """stdin JSON 契约：exit 2 = deny（stderr 有理由），其余一律 0（fail-open）。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def run_guard(self, stdin_text: str):
        return subprocess.run([sys.executable, "-I", str(GUARD)], input=stdin_text,
                              capture_output=True, text=True)

    def test_deny_exit_2(self):
        repo = make_repo(self.tmp, {"app.py": "x = 1\n"},
                         {"app.py": "x = 1\n# 别删\n"})
        p = self.run_guard(json.dumps(payload("git push origin feat/unit", repo)))
        self.assertEqual(p.returncode, 2)
        self.assertIn("constraint", p.stderr)

    def test_broken_json_fails_open(self):
        p = self.run_guard("not json at all")
        self.assertEqual(p.returncode, 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)

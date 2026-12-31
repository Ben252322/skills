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
from test_check_comments import make_repo, run_checker  # noqa: E402

GUARD = Path(__file__).resolve().with_name("guard_push_comments.py")


def payload(cmd: str, cwd: Path) -> dict:
    return {"tool_input": {"command": cmd}, "cwd": str(cwd)}


def sh(repo: Path, *args: str) -> str:
    p = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True)
    if p.returncode != 0:
        raise RuntimeError(f"git {args}: {p.stderr}")
    return p.stdout


def make_stale_head_repo(tmp: Path) -> Path:
    """wms_arco_ui 形态（#43）：远端默认分支 master 陈旧（origin/HEAD 指着它），
    开发线 develop 已合入约束注释；feat/unit 从 develop 切出、只加干净代码、
    已推送过（follow-up 态）。"""
    origin = tmp / "origin.git"
    origin.mkdir()
    sh(origin, "init", "--bare", "-b", "master")
    repo = tmp / "repo"
    repo.mkdir()
    sh(repo, "init")
    sh(repo, "checkout", "-b", "master")
    sh(repo, "config", "user.email", "t@example.com")
    sh(repo, "config", "user.name", "t")
    (repo / "app.py").write_text("x = 1\n", encoding="utf-8")
    sh(repo, "add", "-A")
    sh(repo, "commit", "-m", "base")
    sh(repo, "remote", "add", "origin", str(origin))
    sh(repo, "push", "origin", "master")
    sh(repo, "checkout", "-b", "develop")
    (repo / "app.py").write_text("x = 1\n# do not remove this line\n", encoding="utf-8")
    sh(repo, "add", "-A")
    sh(repo, "commit", "-m", "develop preexisting")
    sh(repo, "push", "origin", "develop")
    sh(repo, "checkout", "-b", "feat/unit")
    (repo / "app.py").write_text("x = 1\n# do not remove this line\ny = 2\n", encoding="utf-8")
    sh(repo, "add", "-A")
    sh(repo, "commit", "-m", "feat clean")
    sh(repo, "push", "origin", "feat/unit")
    sh(repo, "remote", "set-head", "origin", "master")  # 复现陈旧 origin/HEAD
    return repo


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

    def test_checker_rc2_note_carries_stderr(self):
        # M3：checker rc 2（坏基线配置）fail-open 放行，note 带 stderr 原因不静默
        repo = make_repo(self.tmp, self.base, self.dirty, cfg={"base": "no/such/ref"})
        code, msg = guard.evaluate(payload("git push origin feat/unit", repo))
        self.assertEqual(code, 0)
        self.assertIn("rc 2", msg)
        self.assertIn("no-comments", msg)


class PushBaseTest(unittest.TestCase):
    """_push_base 的 refspec 解析矩阵（#43 处方 1）。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.repo = make_stale_head_repo(self.tmp)

    def tearDown(self):
        self._tmp.cleanup()

    def test_refspec_resolves_remote_tracking_ref(self):
        base = guard._push_base(self.repo, ["git", "push", "origin", "feat/unit"])
        self.assertEqual(base, "refs/remotes/origin/feat/unit")

    def test_head_refspec_resolves_current_branch(self):
        base = guard._push_base(self.repo, ["git", "push", "origin", "HEAD"])
        self.assertEqual(base, "refs/remotes/origin/feat/unit")

    def test_full_ref_dst_resolves(self):
        base = guard._push_base(self.repo, ["git", "push", "origin", "HEAD:refs/heads/feat/unit"])
        self.assertEqual(base, "refs/remotes/origin/feat/unit")

    def test_force_marker_stripped(self):
        base = guard._push_base(self.repo, ["git", "push", "origin", "+feat/unit"])
        self.assertEqual(base, "refs/remotes/origin/feat/unit")

    def test_first_push_falls_back(self):
        # 远端跟踪 ref 缺失（首推）-> None，回退 checker 默认探测
        self.assertIsNone(guard._push_base(self.repo, ["git", "push", "origin", "feat/other"]))

    def test_delete_refspec_falls_back(self):
        self.assertIsNone(guard._push_base(self.repo, ["git", "push", "origin", ":feat/unit"]))

    def test_multi_refspec_distinct_targets_fall_back(self):
        # 多 refspec 落到不同分支 -> 无单一切实基线，回退
        self.assertIsNone(guard._push_base(
            self.repo, ["git", "push", "origin", "feat/unit", "develop"]))

    def test_bare_push_uses_upstream(self):
        sh(self.repo, "branch", "--set-upstream-to=origin/feat/unit")
        self.assertEqual(guard._push_base(self.repo, ["git", "push"]),
                         "refs/remotes/origin/feat/unit")

    def test_bare_push_without_upstream_falls_back(self):
        repo = make_repo(self.tmp / "plain", {"app.py": "x = 1\n"}, {"app.py": "y = 2\n"})
        self.assertIsNone(guard._push_base(repo, ["git", "push"]))


class GuardBaselineTest(unittest.TestCase):
    """#43 误拦场景回归：基线选择对 evaluate 行为的影响。"""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def test_followup_push_uses_remote_tracking_baseline(self):
        # 误拦场景回归：陈旧 origin/HEAD(master) + develop 已合入内容，follow-up
        # push 的自身 diff（基线 = refs/remotes/origin/feat/unit）应 0 finding。
        # 对照组：checker 按默认探测（origin/HEAD -> master）确实误拦，证明测试有效。
        repo = make_stale_head_repo(self.tmp)
        rc, data, _ = run_checker(repo)
        self.assertEqual(data["blocking"], 1)  # 缺陷复现：默认探测把已合入内容算新增
        code, msg = guard.evaluate(payload("git push origin feat/unit", repo))
        self.assertEqual(code, 0)

    def test_followup_push_new_finding_still_denied(self):
        # 基线正确化不是放行：follow-up push 新增的违例注释仍拦
        repo = make_stale_head_repo(self.tmp)
        (repo / "app.py").write_text(
            "x = 1\n# do not remove this line\ny = 2\nz = 3\n# 别删\n", encoding="utf-8")
        sh(repo, "add", "-A")
        sh(repo, "commit", "-m", "feat dirty")
        code, msg = guard.evaluate(payload("git push origin feat/unit", repo))
        self.assertEqual(code, 2)
        self.assertIn("constraint", msg)
        self.assertIn("refs/remotes/origin/feat/unit", msg)  # deny 信息里的 base 可核对

    def test_chain_push_distinct_targets_scans_each(self):
        # 审查 B1 回归：链式双目标 push 各自取各自基线扫描——按 root 去重会把
        # 第二条的基线吞掉使其免检。场景复刻 reviewer 实证：a 已同步违例 HEAD
        # （扫描干净），b 落后干净基线（diff 含新增违例），第二条必须仍被拦。
        repo = make_stale_head_repo(self.tmp)
        sh(repo, "push", "origin", "HEAD:feat/unit-b")  # b = 干净基线
        (repo / "app.py").write_text(
            "x = 1\n# do not remove this line\ny = 2\n# 别删\n", encoding="utf-8")
        sh(repo, "add", "-A")
        sh(repo, "commit", "-m", "dirty")
        sh(repo, "push", "origin", "HEAD:feat/unit-a")  # a 同步到违例 HEAD
        code, msg = guard.evaluate(payload(
            "git push origin HEAD:feat/unit-a && git push origin HEAD:feat/unit-b", repo))
        self.assertEqual(code, 2)
        self.assertIn("constraint", msg)
        self.assertIn("refs/remotes/origin/feat/unit-b", msg)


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

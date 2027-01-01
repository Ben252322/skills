"""Tests for task_workspace.py — run with: python3 -m unittest test_task_workspace.py -v"""

import contextlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import task_workspace as tw  # noqa: E402

GIT = shutil.which("git") or "/usr/bin/git"


def run_git(args, cwd, check=True):
    proc = subprocess.run([GIT] + args, cwd=str(cwd), capture_output=True, text=True)
    if check and proc.returncode != 0:
        raise AssertionError("git %s failed: %s" % (" ".join(args), proc.stderr))
    return proc


def commit_file(repo, name="a.txt", message="init", branch=None):
    (Path(repo) / name).write_text("content\n")
    run_git(["add", "."], repo)
    run_git(["commit", "-m", message], repo)


class TaskWorkspaceTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="task-ws-test-"))
        self.repo = self.tmp / "demo"
        self.repo.mkdir()
        run_git(["init", "-b", "main"], self.repo)
        run_git(["config", "user.email", "t@example.com"], self.repo)
        run_git(["config", "user.name", "t"], self.repo)
        commit_file(self.repo)
        self.workspaces = self.tmp / "demo-workspaces"

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def main(self, argv):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = tw.main(argv)
        return code, out.getvalue()

    # --- new ---

    def test_new_creates_worktree_and_branch(self):
        code, out = self.main(["new", "fix-order", "--repo", str(self.repo)])
        self.assertEqual(code, 0)
        wt = self.workspaces / "fix-order"
        self.assertTrue((wt / "a.txt").exists())
        self.assertEqual(tw.current_branch(wt), "task/fix-order")
        self.assertIn("task/fix-order（基于 main）", out)

    def test_new_same_name_is_idempotent(self):
        self.main(["new", "dup", "--repo", str(self.repo)])
        code, out = self.main(["new", "dup", "--repo", str(self.repo)])
        self.assertEqual(code, 0)
        self.assertIn("直接复用", out)
        self.assertFalse((self.workspaces / "dup-2").exists())
        self.assertEqual(tw.current_branch(self.workspaces / "dup"), "task/dup")

    def test_new_suffix_when_branch_absent_but_dir_occupied(self):
        self.workspaces.mkdir(parents=True)
        (self.workspaces / "taken").mkdir()
        (self.workspaces / "taken" / "junk.txt").write_text("junk\n")
        code, out = self.main(["new", "taken", "--repo", str(self.repo)])
        self.assertEqual(code, 0)
        self.assertTrue((self.workspaces / "taken-2").is_dir())
        self.assertEqual(tw.current_branch(self.workspaces / "taken-2"), "task/taken-2")

    def test_new_rejects_invalid_name(self):
        code, _ = self.main(["new", "Bad Name", "--repo", str(self.repo)])
        self.assertEqual(code, 2)
        self.assertFalse(self.workspaces.exists())

    def test_new_rejects_base_dir_inside_repo(self):
        code, _ = self.main(
            ["new", "x", "--repo", str(self.repo), "--base-dir", str(self.repo / "ws")]
        )
        self.assertEqual(code, 2)

    def test_new_reuses_existing_unmerged_branch(self):
        run_git(["branch", "task/solo", "main"], self.repo)
        code, _ = self.main(["new", "solo", "--repo", str(self.repo)])
        self.assertEqual(code, 0)
        self.assertEqual(tw.current_branch(self.workspaces / "solo"), "task/solo")

    def test_new_branch_prefix(self):
        code, out = self.main(
            ["new", "card", "--repo", str(self.repo), "--branch-prefix", "feat"]
        )
        self.assertEqual(code, 0)
        wt = self.workspaces / "card"
        self.assertEqual(tw.current_branch(wt), "feat/card")
        self.assertIn("feat/card（基于 main）", out)

    def test_new_rejects_invalid_branch_prefix(self):
        code, _ = self.main(
            ["new", "x", "--repo", str(self.repo), "--branch-prefix", "Bad Prefix"]
        )
        self.assertEqual(code, 2)
        self.assertFalse(self.workspaces.exists())

    def test_new_reuses_existing_branch_under_prefix(self):
        run_git(["branch", "feat/solo", "main"], self.repo)
        code, out = self.main(
            ["new", "solo", "--repo", str(self.repo), "--branch-prefix", "feat"]
        )
        self.assertEqual(code, 0)
        self.assertIn("复用已保留分支: feat/solo", out)
        self.assertEqual(tw.current_branch(self.workspaces / "solo"), "feat/solo")

    def test_after_new_runs_inside_tree(self):
        code, out = self.main(
            [
                "new",
                "hooked",
                "--repo",
                str(self.repo),
                "--after-new",
                "echo tree-at-$(pwd) > marker.txt && echo after-new-ok",
            ]
        )
        self.assertEqual(code, 0)
        marker = (self.workspaces / "hooked" / "marker.txt").read_text()
        # sh 的 $(pwd) 输出物理路径；macOS 上 /tmp、/var 是 /private/... 的符号链接
        self.assertIn("tree-at-%s" % (self.workspaces / "hooked").resolve(), marker)
        self.assertIn("--after-new 输出尾部", out)

    def test_after_new_failure_keeps_tree(self):
        code, out = self.main(
            ["new", "broken", "--repo", str(self.repo), "--after-new", "echo boom >&2; exit 7"]
        )
        self.assertEqual(code, 3)
        self.assertTrue((self.workspaces / "broken").is_dir())
        self.assertIn("--after-new 失败（exit 7）", out)
        self.assertIn("boom", out)

    # --- hook 目录传播（#54）---

    def test_new_propagates_untracked_hook_dirs(self):
        (self.repo / ".claude" / "hooks").mkdir(parents=True)
        (self.repo / ".claude" / "hooks" / "gate.py").write_text("print(1)\n")
        (self.repo / ".agents" / "hooks").mkdir(parents=True)
        (self.repo / ".agents" / "hooks" / "review-gate.js").write_text("module.exports = () => 1\n")
        settings = {
            "hooks": {
                "Stop": [
                    {
                        "hooks": [
                            {
                                "type": "command",
                                "command": "node $CLAUDE_PROJECT_DIR/.agents/hooks/review-gate.js",
                            }
                        ]
                    }
                ]
            }
        }
        (self.repo / ".claude" / "settings.json").write_text(json.dumps(settings))
        run_git(["add", ".claude/settings.json"], self.repo)
        run_git(["commit", "-m", "register hook"], self.repo)
        code, out = self.main(["new", "hooked", "--repo", str(self.repo)])
        self.assertEqual(code, 0)
        wt = self.workspaces / "hooked"
        self.assertTrue((wt / ".claude" / "settings.json").is_file())
        self.assertTrue((wt / ".agents" / "hooks" / "review-gate.js").is_file())
        self.assertIn("+ .agents/hooks/review-gate.js", out)
        self.assertIn("Hook 目标核对: 无缺失", out)
        self.assertEqual(tw.is_clean(wt), True)
        code, out = self.main(
            ["done", "hooked", "--repo", str(self.repo), "--delete-branch"]
        )
        self.assertEqual(code, 0)
        self.assertFalse(wt.exists())

    def test_new_warns_missing_hook_targets(self):
        settings = {
            "hooks": {
                "Stop": [
                    {
                        "hooks": [
                            {
                                "type": "command",
                                "command": "node $CLAUDE_PROJECT_DIR/.agents/hooks/review-gate.js",
                            }
                        ]
                    }
                ]
            }
        }
        (self.repo / ".claude").mkdir()
        (self.repo / ".claude" / "settings.json").write_text(json.dumps(settings))
        run_git(["add", ".claude/settings.json"], self.repo)
        run_git(["commit", "-m", "register hook"], self.repo)
        code, out = self.main(["new", "missing-target", "--repo", str(self.repo)])
        self.assertEqual(code, 0)
        self.assertIn("WARN", out)
        self.assertIn(".agents/hooks/review-gate.js", out)

    def test_is_clean_exempt_only_manifest_files(self):
        (self.repo / ".agents" / "hooks").mkdir(parents=True)
        (self.repo / ".agents" / "hooks" / "review-gate.js").write_text("gate\n")
        settings = {
            "hooks": {
                "Stop": [
                    {
                        "hooks": [
                            {
                                "type": "command",
                                "command": "node $CLAUDE_PROJECT_DIR/.agents/hooks/review-gate.js",
                            }
                        ]
                    }
                ]
            }
        }
        (self.repo / ".claude").mkdir()
        (self.repo / ".claude" / "settings.json").write_text(json.dumps(settings))
        run_git(["add", ".claude/settings.json"], self.repo)
        run_git(["commit", "-m", "register hook"], self.repo)
        code, out = self.main(["new", "guarded", "--repo", str(self.repo)])
        self.assertEqual(code, 0)
        wt = self.workspaces / "guarded"
        self.assertEqual(tw.is_clean(wt), True)
        (wt / ".agents" / "hooks" / "scratch.sh").write_text("wip\n")
        self.assertEqual(tw.is_clean(wt), False)
        (wt / ".agents" / "new-work").mkdir()
        (wt / ".agents" / "new-work" / "notes.md").write_text("notes\n")
        self.assertEqual(tw.is_clean(wt), False)
        code, out = self.main(
            ["done", "guarded", "--repo", str(self.repo), "--delete-branch"]
        )
        self.assertEqual(code, 1)
        self.assertIn("拒绝清理", out)
        self.assertTrue(wt.exists())
        (wt / ".agents" / "hooks" / "scratch.sh").unlink()
        (wt / ".agents" / "new-work" / "notes.md").unlink()
        (wt / ".agents" / "new-work").rmdir()
        self.assertEqual(tw.is_clean(wt), True)
        code, out = self.main(
            ["done", "guarded", "--repo", str(self.repo), "--delete-branch"]
        )
        self.assertEqual(code, 0)
        self.assertFalse(wt.exists())

    # --- 基线分支探测 ---

    def test_base_detection_prefers_origin_head(self):
        run_git(["branch", "develop", "main"], self.repo)
        run_git(
            ["symbolic-ref", "refs/remotes/origin/HEAD", "refs/heads/develop"],
            self.repo,
        )
        code, out = self.main(["new", "from-origin", "--repo", str(self.repo)])
        self.assertEqual(code, 0)
        self.assertIn("基于 develop", out)

    def test_base_detection_prefers_develop_over_main(self):
        run_git(["branch", "develop", "main"], self.repo)
        code, out = self.main(["new", "from-develop", "--repo", str(self.repo)])
        self.assertEqual(code, 0)
        self.assertIn("基于 develop", out)

    # --- list ---

    def test_list_reports_state(self):
        # 零提交的任务分支与基线同点，git 语义下即「已合并」（可安全删）；
        # 产生新提交后才显示「未合并」。
        self.main(["new", "fresh", "--repo", str(self.repo)])
        code, out = self.main(["list", "--repo", str(self.repo)])
        self.assertEqual(code, 0)
        self.assertIn("task/fresh（干净，已合并）", out)

        self.main(["new", "listed", "--repo", str(self.repo)])
        (self.workspaces / "listed" / "b.txt").write_text("new\n")
        run_git(["add", "."], self.workspaces / "listed")
        run_git(["commit", "-m", "work"], self.workspaces / "listed")
        code, out = self.main(["list", "--repo", str(self.repo)])
        self.assertEqual(code, 0)
        self.assertIn("task/listed（干净，未合并）", out)

    # --- done ---

    def test_done_refuses_dirty_tree(self):
        self.main(["new", "dirty", "--repo", str(self.repo)])
        (self.workspaces / "dirty" / "b.txt").write_text("wip\n")
        code, out = self.main(["done", "dirty", "--repo", str(self.repo)])
        self.assertEqual(code, 1)
        self.assertIn("拒绝清理", out)
        self.assertTrue((self.workspaces / "dirty").is_dir())

    def test_done_removes_clean_worktree_keeps_unmerged_branch(self):
        self.main(["new", "wip-task", "--repo", str(self.repo)])
        wt = self.workspaces / "wip-task"
        (wt / "b.txt").write_text("work\n")
        run_git(["add", "."], wt)
        run_git(["commit", "-m", "work"], wt)
        code, out = self.main(["done", "wip-task", "--repo", str(self.repo)])
        self.assertEqual(code, 0)
        self.assertFalse((self.workspaces / "wip-task").exists())
        self.assertIn("未合并，已保留", out)
        run_git(["rev-parse", "--verify", "refs/heads/task/wip-task"], self.repo)

    def test_done_delete_branch_removes_unmerged_branch(self):
        # squash 合入后的形态：内容已在主干，但本地分支不会被 git 判为 merged
        self.main(["new", "squashed", "--repo", str(self.repo)])
        wt = self.workspaces / "squashed"
        (wt / "b.txt").write_text("work\n")
        run_git(["add", "."], wt)
        run_git(["commit", "-m", "work"], wt)
        code, out = self.main(
            ["done", "squashed", "--repo", str(self.repo), "--delete-branch"]
        )
        self.assertEqual(code, 0)
        self.assertFalse((self.workspaces / "squashed").exists())
        self.assertIn("worktree 与分支 task/squashed 已删除", out)
        proc = run_git(
            ["rev-parse", "--verify", "refs/heads/task/squashed"],
            self.repo,
            check=False,
        )
        self.assertNotEqual(proc.returncode, 0)

    # --- clean ---

    def test_clean_removes_merged_only(self):
        self.main(["new", "gone", "--repo", str(self.repo)])
        self.main(["new", "stay", "--repo", str(self.repo)])
        stay = self.workspaces / "stay"
        (stay / "b.txt").write_text("work\n")
        run_git(["add", "."], stay)
        run_git(["commit", "-m", "work"], stay)
        run_git(["merge", "--no-ff", "-m", "merge", "task/gone"], self.repo)
        code, out = self.main(["clean", "--repo", str(self.repo)])
        self.assertEqual(code, 0)
        self.assertFalse((self.workspaces / "gone").exists())
        self.assertTrue((self.workspaces / "stay").is_dir())
        self.assertIn("已合并分支 task/gone 已删除", out)
        self.assertIn("task/stay 未合并", out)

    def test_clean_all_removes_tree_but_keeps_unmerged_branch(self):
        self.main(["new", "partial", "--repo", str(self.repo)])
        wt = self.workspaces / "partial"
        (wt / "b.txt").write_text("work\n")
        run_git(["add", "."], wt)
        run_git(["commit", "-m", "work"], wt)
        code, out = self.main(["clean", "--all", "--repo", str(self.repo)])
        self.assertEqual(code, 0)
        self.assertFalse((self.workspaces / "partial").exists())
        self.assertIn("分支 task/partial 未合并，已保留", out)

    def test_clean_skips_dirty_tree(self):
        self.main(["new", "messy", "--repo", str(self.repo)])
        (self.workspaces / "messy" / "c.txt").write_text("wip\n")
        run_git(["merge", "--no-ff", "-m", "merge", "task/messy"], self.repo)
        code, out = self.main(["clean", "--repo", str(self.repo)])
        self.assertEqual(code, 0)
        self.assertTrue((self.workspaces / "messy").is_dir())
        self.assertIn("有未提交改动", out)


class SubmoduleTest(unittest.TestCase):
    """Submodules initialize from the superproject's local object store."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="task-ws-sub-"))
        run_git(["init", "-b", "main"], self.tmp)
        run_git(["config", "user.email", "t@example.com"], self.tmp)
        run_git(["config", "user.name", "t"], self.tmp)
        (self.tmp / "seed.txt").write_text("seed\n")
        run_git(["add", "."], self.tmp)
        run_git(["commit", "-m", "seed"], self.tmp)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def main(self, argv):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = tw.main(argv)
        return code, out.getvalue()

    def test_submodule_init_from_local_store(self):
        up = self.tmp / "up"
        up.mkdir()
        run_git(["init", "-b", "main"], up)
        run_git(["config", "user.email", "t@example.com"], up)
        run_git(["config", "user.name", "t"], up)
        (up / "lib.txt").write_text("lib\n")
        run_git(["add", "."], up)
        run_git(["commit", "-m", "lib init"], up)

        super_repo = self.tmp / "super"
        super_repo.mkdir()
        run_git(["init", "-b", "main"], super_repo)
        run_git(["config", "user.email", "t@example.com"], super_repo)
        run_git(["config", "user.name", "t"], super_repo)
        (super_repo / "a.txt").write_text("a\n")
        run_git(["add", "."], super_repo)
        run_git(["commit", "-m", "init"], super_repo)
        run_git(
            ["-c", "protocol.file.allow=always", "submodule", "add", str(up), "libs/mod"],
            super_repo,
        )
        run_git(["commit", "-m", "add submodule"], super_repo)

        store = super_repo / ".git" / "modules" / "libs" / "mod"
        self.assertTrue(store.is_dir(), "主仓库应已有本地对象库")

        code, out = self.main(["new", "sub-task", "--repo", str(super_repo)])
        self.assertEqual(code, 0)
        # git 以路径作子模块名，这里即 libs/mod
        self.assertIn("已从本地对象库初始化", out)
        wt = self.tmp / "super-workspaces" / "sub-task"
        self.assertTrue((wt / "libs" / "mod" / "lib.txt").exists())
        url = run_git(["config", "submodule.libs/mod.url"], wt).stdout.strip()
        self.assertEqual(
            os.path.realpath(url), os.path.realpath(store), "子模块 url 应指向本地对象库: %s" % url
        )

        # 清理含子模块的 worktree（git worktree remove 会拒绝，脚本须绕过）
        code, out = self.main(["done", "sub-task", "--repo", str(super_repo)])
        self.assertEqual(code, 0)
        self.assertFalse(wt.exists())


if __name__ == "__main__":
    unittest.main()

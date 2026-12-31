#!/usr/bin/env python3
"""check_comments.py 的 CASES 矩阵：解析、分类单测 + 临时 git 仓库集成测试。
运行: python3 -I test_check_comments.py（脚本目录显式入 sys.path，隔离模式可跑）。"""
from __future__ import annotations

import json
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import check_comments as cc  # noqa: E402

CHECKER = Path(__file__).resolve().with_name("check_comments.py")


def sh(repo: Path, *args: str) -> str:
    p = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, text=True)
    if p.returncode != 0:
        raise RuntimeError(f"git {args}: {p.stderr}")
    return p.stdout


def write(repo: Path, files: dict[str, str]) -> None:
    for name, content in files.items():
        p = repo / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")


def make_repo(tmp: Path, base_files: dict, feat_files: dict, extra_commit=None,
              cfg: dict | None = None) -> Path:
    repo = tmp / "repo"
    repo.mkdir(parents=True)
    sh(repo, "init")
    sh(repo, "checkout", "-b", "main")
    sh(repo, "config", "user.email", "t@example.com")
    sh(repo, "config", "user.name", "t")
    write(repo, base_files)
    sh(repo, "add", "-A")
    sh(repo, "commit", "-m", "base")
    sh(repo, "checkout", "-b", "feat/unit")
    write(repo, feat_files)
    sh(repo, "add", "-A")
    sh(repo, "commit", "--allow-empty", "-m", "feat")
    if extra_commit:  # (files, message)：开发期第二笔，比如删掉前一笔加的注释
        files2, msg = extra_commit
        write(repo, files2)
        sh(repo, "add", "-A")
        sh(repo, "commit", "-m", msg)
    if cfg is not None:
        (repo / ".no-comments.json").write_text(json.dumps(cfg), encoding="utf-8")
    return repo


def run_checker(repo: Path, *args: str):
    p = subprocess.run(
        [sys.executable, "-I", str(CHECKER), "--repo", str(repo), "--json", *args],
        capture_output=True, text=True,
    )
    data = json.loads(p.stdout) if p.stdout.strip().startswith("{") else None
    return p.returncode, data, p.stderr


class ParsePatchTest(unittest.TestCase):
    PATCH = """diff --git a/a.py b/a.py
index 111..222 100644
--- a/a.py
+++ b/a.py
@@ -1,3 +1,4 @@
 keep
+added1
-removed
 keep2
+added2
@@ -10,1 +11,2 @@
 ctx
+added3
diff --git a/sub/b.js b/sub/b.js
--- a/sub/b.js
+++ b/sub/b.js
@@ -0,0 +1,2 @@
+// hello
+var x = 1;
"""

    def test_multi_hunk_multi_file(self):
        files = cc.parse_patch(self.PATCH)
        self.assertEqual([x[1] for x in files["a.py"]], ["added1", "added2", "added3"])
        self.assertEqual([x[0] for x in files["a.py"]], [2, 4, 12])
        self.assertEqual([x[1] for x in files["sub/b.js"]], ["// hello", "var x = 1;"])

    def test_hunk_boundary_next_header_not_swallowed(self):
        files = cc.parse_patch(self.PATCH)
        # 第二个 hunk 头若被吞，added3 就丢了——这正是回归点
        self.assertEqual(len(files["a.py"]), 3)


class ClassifyTest(unittest.TestCase):
    def classify(self, text, lineno=42, pats=()):
        return cc.classify_comment(lineno, text, list(pats))

    def test_constraint_en_zh_block(self):
        self.assertEqual(self.classify("// do not remove this"), ("constraint", "block"))
        self.assertEqual(self.classify("# 别删这段"), ("constraint", "block"))
        self.assertEqual(self.classify("// IMPORTANT: order matters"), ("constraint", "block"))
        self.assertEqual(self.classify("// too risky to change"), ("constraint", "block"))

    def test_workaround_needs_reference(self):
        self.assertEqual(self.classify("// Workaround for upstream bug"), ("constraint-workaround", "block"))
        self.assertIsNone(self.classify("// Workaround for Node 16 fetch bug, see #123"))
        self.assertIsNone(self.classify("// workaround: https://bugs.example.com/1"))

    def test_suppression_severity(self):
        self.assertEqual(self.classify("// @ts-ignore"), ("ts-ignore", "block"))
        self.assertEqual(self.classify("// @ts-expect-error"), ("ts-expect-error", "warn"))
        self.assertEqual(self.classify("// eslint-disable"), ("eslint-disable", "block"))
        self.assertEqual(self.classify("// eslint-disable-next-line no-console -- debug tool"),
                         ("eslint-annotated", "warn"))
        self.assertEqual(self.classify("# noqa"), ("noqa-bare", "block"))
        self.assertEqual(self.classify("# noqa: F401"), ("noqa-coded", "warn"))

    def test_whitelist(self):
        self.assertIsNone(self.classify("// Copyright 2026 Acme", lineno=2))
        self.assertIsNone(self.classify("// prettier-ignore"))
        self.assertIsNone(self.classify("// see https://example.com/rfc-1"))
        self.assertIsNone(self.classify("# keep legacy header",
                                        pats=[re.compile(r"legacy header")]))

    def test_banner_warn(self):
        # classify_comment 收到的是剥离标记后的注释文本（与生产路径一致）
        self.assertEqual(self.classify("======== section ========"), ("banner", "warn"))


class DeadCodeTest(unittest.TestCase):
    def test_two_consecutive_code_lines_blocked(self):
        infos = [(10, True, "print(foo)"), (11, True, "if x > 1:"),
                 (12, True, "plain note"), (13, True, "another plain")]
        runs = cc.find_deadcode_runs(infos, [])
        self.assertEqual(len(runs), 1)
        self.assertEqual(runs[0][0], 10)

    def test_single_line_not_blocked(self):
        self.assertEqual(cc.find_deadcode_runs([(10, True, "print(foo)")], []), [])

    def test_plain_notes_not_blocked(self):
        infos = [(10, True, "how it works:"), (11, True, "first we parse")]
        self.assertEqual(cc.find_deadcode_runs(infos, []), [])


class WalkLinesTest(unittest.TestCase):
    def test_block_comment_state(self):
        style = cc.STYLES["js"]
        lines = [(1, "def f():"), (2, "    /* start"), (3, " still inside"), (4, " end */")]
        infos = cc.walk_file_lines(style, lines)
        self.assertEqual([x[1] for x in infos[1:]], [True, True, True])

    def test_inline_comment_after_space(self):
        style = cc.STYLES["js"]
        infos = cc.walk_file_lines(style, [(5, "foo(); // do not remove")])
        self.assertEqual(infos[0], (5, False, " do not remove"))

    def test_url_not_comment(self):
        style = cc.STYLES["js"]
        infos = cc.walk_file_lines(style, [(5, 'const u = "http://x"')])
        self.assertEqual(infos[0], (5, False, ""))


class IntegrationTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.base = {"app.py": "x = 1\n"}
        self.feat = {"app.py": "x = 1\n# do not remove this line\n"}

    def tearDown(self):
        self._tmp.cleanup()

    def test_constraint_blocks_push_diff(self):
        repo = make_repo(self.tmp, self.base, self.feat)
        rc, data, _ = run_checker(repo)
        self.assertEqual(rc, 1)
        self.assertEqual(data["blocking"], 1)
        self.assertEqual(data["findings"][0]["rule"], "constraint")
        self.assertEqual(data["findings"][0]["file"], "app.py")
        self.assertEqual(data["findings"][0]["line"], 2)

    def test_clean_diff_passes(self):
        repo = make_repo(self.tmp, self.base, {"app.py": "x = 1\ny = 2\n"})
        rc, data, _ = run_checker(repo)
        self.assertEqual((rc, data["blocking"]), (0, 0))

    def test_base_same_as_head(self):
        repo = make_repo(self.tmp, self.base, {"app.py": "x = 1\n"})
        rc, _, _ = run_checker(repo)
        self.assertEqual(rc, 0)

    def test_added_then_removed_is_churn_skipped(self):
        repo = make_repo(self.tmp, self.base, self.feat,
                         extra_commit=({"app.py": "x = 1\ny = 3\n"}, "cleanup"))
        rc, data, _ = run_checker(repo)
        self.assertEqual((rc, data["blocking"]), (0, 0))

    def test_inherited_line_from_base_skipped(self):
        # base 里已有同文本注释，feat 又加了一处相同的 → 基线过滤掉
        repo = make_repo(self.tmp,
                         {"app.py": "# IMPORTANT: keep order\nx = 1\n"},
                         {"app.py": "# IMPORTANT: keep order\nx = 1\n# IMPORTANT: keep order\n"})
        rc, data, _ = run_checker(repo)
        self.assertEqual((rc, data["blocking"]), (0, 0))

    def test_report_only_always_zero(self):
        repo = make_repo(self.tmp, self.base, self.feat, cfg={"report_only": True})
        rc, data, _ = run_checker(repo)
        self.assertEqual((rc, data["blocking"], data["report_only"]), (0, 1, True))

    def test_cli_report_only_flag(self):
        repo = make_repo(self.tmp, self.base, self.feat)
        rc, data, _ = run_checker(repo, "--report-only")
        self.assertEqual((rc, data["report_only"]), (0, True))

    def test_allow_patterns_whitelist(self):
        repo = make_repo(self.tmp, self.base, self.feat,
                         cfg={"allow_patterns": [r"do not remove"]})
        rc, data, _ = run_checker(repo)
        self.assertEqual((rc, data["blocking"]), (0, 0))

    def test_disabled_config(self):
        repo = make_repo(self.tmp, self.base, self.feat, cfg={"disabled": True})
        rc, data, _ = run_checker(repo)
        self.assertEqual((rc, data.get("disabled")), (0, True))

    def test_md_not_scanned(self):
        repo = make_repo(self.tmp, self.base,
                         {"README.md": "# IMPORTANT: 别删\n", "app.py": "y = 2\n"})
        rc, data, _ = run_checker(repo)
        self.assertEqual((rc, data["blocking"]), (0, 0))

    def test_deadcode_blocked(self):
        feat = {"app.py": "x = 1\n",
                "legacy.py": "z = 0\n# print('old path')\n# if flag:\n#     run_legacy()\n"}
        repo = make_repo(self.tmp, self.base, feat)
        rc, data, _ = run_checker(repo)
        self.assertEqual(rc, 1)
        self.assertTrue(any(f["rule"] == "dead-code" for f in data["findings"]))

    def test_resolved_by_valid_evidence(self):
        feat = {"app.py": "x = 1\n# do not remove this line\ncheck_order()\n"}
        repo = make_repo(self.tmp, self.base, feat)
        rc, data, _ = run_checker(repo, "--resolved-by", "app.py:3")
        self.assertEqual((rc, data["blocking"]), (0, 0))
        self.assertTrue(any("证据" in n for n in data["notes"]))

    def test_resolved_by_invalid_evidence_blocks(self):
        repo = make_repo(self.tmp, self.base, self.feat)
        rc, data, _ = run_checker(repo, "--resolved-by", "app.py:1")  # 基线行，非新增
        self.assertEqual(rc, 1)

    def test_deleted_declaration_conflicts_with_findings(self):
        repo = make_repo(self.tmp, self.base, self.feat)
        rc, data, _ = run_checker(repo, "--resolved-by", "deleted", "--reason", "gone")
        self.assertEqual(rc, 1)
        self.assertTrue(any("矛盾" in n for n in data["notes"]))

    def test_bad_base_errors(self):
        repo = make_repo(self.tmp, self.base, self.feat)
        rc, _, err = run_checker(repo, "--base", "no/such/ref")
        self.assertEqual(rc, 2)
        self.assertIn("no-comments", err)

    def test_config_base_overrides_probe(self):
        # #43 处方 2：配置 base 优先于 origin/HEAD -> develop/main 探测。
        # 探测会落到 main（base 字段同值），配置全限定 ref 后 base 字段随配置变。
        # base 配当前分支名（feat/unit）会被豁免面校验拒绝，见 test_config_base_current_branch_rejected。
        repo = make_repo(self.tmp, self.base, self.feat, cfg={"base": "refs/heads/main"})
        rc, data, _ = run_checker(repo)
        self.assertEqual((rc, data["blocking"]), (1, 1))
        self.assertEqual(data["base"], "refs/heads/main")

    def test_cli_base_beats_config_base(self):
        # 守卫按 push 目标传入的 --base 优先于配置 base
        repo = make_repo(self.tmp, self.base, self.feat, cfg={"base": "refs/heads/main"})
        rc, data, _ = run_checker(repo, "--base", "main")
        self.assertEqual((rc, data["blocking"], data["base"]), (1, 1, "main"))

    def test_config_base_bad_ref_errors(self):
        # 坏配置 -> rc 2 -> 守卫侧 fail-open 放行并留 note，不得静默回落错误基线
        repo = make_repo(self.tmp, self.base, self.feat, cfg={"base": "no/such/ref"})
        rc, _, err = run_checker(repo)
        self.assertEqual(rc, 2)
        self.assertIn("no-comments", err)

    def test_config_base_non_string_errors(self):
        repo = make_repo(self.tmp, self.base, self.feat, cfg={"base": 123})
        rc, _, err = run_checker(repo)
        self.assertEqual(rc, 2)
        self.assertIn("base", err)

    def test_config_base_head_rejected(self):
        # 豁免面校验（审查 M2）："base": "HEAD" ≡ diff 恒空 ≡ 未声明的整仓豁免
        repo = make_repo(self.tmp, self.base, self.feat, cfg={"base": "HEAD"})
        rc, _, err = run_checker(repo)
        self.assertEqual(rc, 2)
        self.assertIn("豁免面", err)

    def test_config_base_current_branch_rejected(self):
        # 当前分支名同理：diff 恒空，配置即报错而非静默放行
        repo = make_repo(self.tmp, self.base, self.feat, cfg={"base": "feat/unit"})
        rc, _, err = run_checker(repo)
        self.assertEqual(rc, 2)
        self.assertIn("当前分支", err)


if __name__ == "__main__":
    unittest.main(verbosity=2)

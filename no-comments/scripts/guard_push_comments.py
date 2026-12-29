#!/usr/bin/env python3
"""PreToolUse guard: run the no-comments diff scan before ordinary `git push`.

Scope: non-force, non-delete pushes only — the same forms guard_git_push.py
already lets through; force/mirror/--no-verify pushes are that guard's business
and will be denied regardless. The push is the single chokepoint where edits
leave the machine (covers first push AND follow-up pushes to an existing PR
branch), so fixing findings here is a local amend/commit and the PR's CI runs
once on a clean diff.

This is an accident guardrail, NOT a sandbox (same doctrine as guard_git_push):
`git -C` indirection is resolved, but remote PR creation (`gh pr create -R`),
`gh api`, scripts and web UI bypass it, and rewriting a comment to dodge the
keyword layer is compliance, not evasion. 漏做必被拦，规避靠审查。
Deny = exit 2 with stderr findings. Anything else exits 0 (fail-open): a broken
guard can never wedge the session — same contract as the other guards.
"""
from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
import sys
from pathlib import Path

CHECKER = Path(__file__).resolve().with_name("check_comments.py")
OPERATORS = {"|", "||", ";", ";;", "&", "&&", "\n"}
# 跳过形式：force 类是 guard_git_push 的管辖；--delete 不产生新增内容；mirror/all/tags 覆盖面超出本 diff
PUSH_SKIP = re.compile(
    r"(?:^|[\s'\"(&|;=])-{1,2}(?:force|f|force-with-lease|mirror|all|tags|no-verify|delete|d)(?=[\s'\"&|;)=]|$)"
)
CHECKER_TIMEOUT = 25  # 纯本地 git 读取，正常远低于此；超时按 guard 故障 fail-open
MAX_SHOW = 12


def _segments(cmd: str) -> list[list[str]]:
    """Quote-aware shell tokenization（与 guard_git_push 同一实现约定）。"""
    lex = shlex.shlex(cmd, posix=True, punctuation_chars="|;&")
    lex.whitespace_split = True
    lex.commenters = ""
    try:
        tokens = list(lex)
    except ValueError:
        return [cmd.split()]
    segs, seg = [], []
    for tok in tokens:
        if tok in OPERATORS:
            segs.append(seg)
            seg = []
        else:
            seg.append(tok)
    segs.append(seg)
    return segs


def _resolve(target: str, base: Path) -> Path:
    t = os.path.expanduser(target)
    p = Path(t)
    return p if p.is_absolute() else (base / p)


def _toplevel(root: Path) -> Path | None:
    try:
        proc = subprocess.run(["git", "-C", str(root), "rev-parse", "--show-toplevel"],
                              capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if proc.returncode != 0:
        return None
    return Path(proc.stdout.strip())


def _push_roots(cmd: str, cwd: Path) -> list[Path]:
    """按命令链解析每次 push 的仓库根：跟踪 cd 目标；git -C 就地覆盖。
    与 guard_git_push 不同，这里 cd 段不是跳过而是要用——worktree 流的 push
    都以 cd <worktree> && git push 出现，session cwd 多半是主仓库（M5）。"""
    roots = []
    current = cwd
    for tokens in _segments(cmd):
        i = 0
        while i < len(tokens) and re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", tokens[i]):
            i += 1  # env 前缀
        if i >= len(tokens):
            continue
        head, rest = tokens[i], tokens[i + 1:]
        if head == "cd" and rest:
            current = _resolve(rest[0], current)
            continue
        if head == "git" and "push" in rest:
            if PUSH_SKIP.search(" " + " ".join(rest) + " "):
                continue
            root = current
            if "-C" in rest:
                j = rest.index("-C")
                if j + 1 < len(rest):
                    root = _resolve(rest[j + 1], current)
            roots.append(root)
    seen, out = set(), []
    for r in roots:
        key = os.path.normpath(str(r))
        if key not in seen:
            seen.add(key)
            out.append(r)
    return out


def _run_checker(root: Path):
    """-> (findings, blocking, warn, notes, report_only) 或 None（出错，fail-open）。"""
    try:
        proc = subprocess.run(
            [sys.executable, "-I", str(CHECKER), "--repo", str(root), "--json",
             "--max-show", str(MAX_SHOW)],
            capture_output=True, text=True, timeout=CHECKER_TIMEOUT,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if proc.returncode in (0, 1) and proc.stdout.strip().startswith("{"):
        # rc 1 = 有阻断级 findings（非错误）；rc 2 或输出异常才是 checker 自身故障
        try:
            data = json.loads(proc.stdout)
        except json.JSONDecodeError:
            return None
        return data
    return None  # rc 2：checker 自身错误一律 fail-open，不拦 push


def _deny_message(root: Path, data: dict) -> str:
    lines = [f"注释卫生门禁：push 的 diff 含 {data['blocking']} 条阻断级新增注释（{root}，base: {data.get('base')}）"]
    for f in data["findings"]:
        if f["severity"] != "block":
            continue
        lines.append(f"  {f['rule']:<20} {f['file']}:{f['line']}  {f['text'][:140]}")
    lines += [
        "处理：叙述性注释直接删；约束类先升级为类型/测试/lint 再删，"
        "并在 self-review 跑 check_comments.py 时用 --resolved-by <file:line> 声明证据（--resolved-by deleted --reason 须附理由进交付说明）；",
        "确属外部约束/仓库约定的保留：改写措辞避开关键词即视为合规，或配 .no-comments.json allow_patterns；",
        "判定标准见 no-comments/SKILL.md（漏做必被拦，规避靠审查）。",
    ]
    return "\n".join(lines)


def evaluate(payload: dict) -> tuple[int, str]:
    """-> (exit_code, stderr)。0 放行（可带 warn），2 阻断。"""
    cmd = (payload.get("tool_input") or {}).get("command") or ""
    cwd = payload.get("cwd") or os.getcwd()
    notes = []
    for root in _push_roots(cmd, Path(cwd).resolve()):
        real = _toplevel(root)
        if real is None:
            notes.append(f"skip(非 git 仓库): {root}")
            continue
        data = _run_checker(real)
        if data is None:
            notes.append(f"skip(检查不可用，fail-open): {real}")
            continue
        if data.get("disabled"):
            continue
        if data.get("notes"):
            notes.append(f"{real}: " + "; ".join(data["notes"][:3]))
        if data.get("report_only"):
            if data.get("blocking"):
                notes.append(f"[report-only] {real}: {data['blocking']} blocking / {data.get('warn')} warn（仓库处于迁移期，未阻断）")
            continue
        if data.get("blocking"):
            return 2, _deny_message(real, data)
    if notes:
        return 0, "\n".join(f"no-comments: {n}" for n in notes)
    return 0, ""


def main() -> int:
    try:
        payload = json.load(sys.stdin)
        code, msg = evaluate(payload)
        if msg:
            print(msg, file=sys.stderr)
        if code:
            return code
    except Exception:
        pass  # never wedge the session on a guard bug
    return 0


if __name__ == "__main__":
    sys.exit(main())

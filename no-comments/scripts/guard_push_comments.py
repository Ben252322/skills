#!/usr/bin/env python3
"""PreToolUse guard: run the no-comments diff scan before ordinary `git push`.

Scope: non-force, non-delete pushes only — the same forms guard_git_push.py
already lets through; force/mirror/--no-verify pushes are that guard's business
and will be denied regardless. The push is the single chokepoint where edits
leave the machine (covers first push AND follow-up pushes to an existing PR
branch), so fixing findings here is a local amend/commit and the PR's CI runs
once on a clean diff. Follow-up pushes scan against the push target's
remote-tracking ref (resolved from the refspec); first push falls back to the
checker's config/probe baseline (#43) — 默认分支陈旧/多开发线仓库不再把别线已合入
内容算成新增。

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
# 带值选项：解析位置参数（remote/refspec）时连同其值跳过
PUSH_VALUE_OPTS = {"-C", "--repo", "-o", "--push-option", "--receive-pack", "--exec",
                   "--recurse-submodules"}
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


def _git(root: Path, args, timeout=5):
    try:
        return subprocess.run(["git", "-C", str(root), *args],
                              capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired):
        return None


def _toplevel(root: Path) -> Path | None:
    proc = _git(root, ["rev-parse", "--show-toplevel"])
    if proc is None or proc.returncode != 0:
        return None
    return Path(proc.stdout.strip())


def _is_remote(root: Path, name: str) -> bool:
    if re.match(r"^[A-Za-z][\w+.-]*://", name) or name.startswith(("/", ".")):
        return False  # URL / 路径形态的 repository，配不到远端跟踪 ref
    proc = _git(root, ["config", "--get", f"remote.{name}.url"])
    return proc is not None and proc.returncode == 0


def _push_base(root: Path, tokens: list[str]) -> str | None:
    """issue #43 处方 1：follow-up push 的扫描基线取 push 目标分支的远端跟踪 ref
    （refs/remotes/<remote>/<branch>）——「新增」= 相对该分支远端现值，而非相对默认
    分支（默认分支陈旧/多开发线仓库按 origin/HEAD 探测会把别线已合入内容反复算成新增）。
    解析不出 refspec、远端跟踪 ref 缺失（首推）、多 refspec 落到不同分支 -> None，
    回退 checker 默认探测（配置 base > origin/HEAD -> develop/main）。"""
    rest = tokens[tokens.index("push") + 1:]
    positionals, i = [], 0
    while i < len(rest):
        t = rest[i]
        if t in PUSH_VALUE_OPTS:
            i += 2
            continue
        if t.startswith("-"):
            i += 1
            continue
        positionals.append(t)
        i += 1

    remote, refspecs = "origin", []
    if positionals and _is_remote(root, positionals[0]):
        remote, refspecs = positionals[0], positionals[1:]
    elif positionals:
        refspecs = positionals

    candidates: set[str] = set()
    if refspecs:
        for rs in refspecs:
            rs = rs.lstrip("+")
            src, sep, dst = rs.partition(":")
            if not src:  # ":branch" 删除形态，不产生新增内容
                return None
            if not sep:
                dst = src
            if dst == "HEAD":
                proc = _git(root, ["rev-parse", "--abbrev-ref", "HEAD"])
                if proc is None or proc.returncode != 0:
                    return None
                branch = proc.stdout.strip()
            elif dst.startswith("refs/heads/"):
                branch = dst[len("refs/heads/"):]
            else:
                branch = dst
            if not branch or branch == "HEAD":  # detached HEAD 解析不出分支名
                return None
            candidates.add(f"{remote}/{branch}")
    else:
        proc = _git(root, ["rev-parse", "--abbrev-ref", "--symbolic-full-name", "@{upstream}"])
        up = proc.stdout.strip() if proc is not None and proc.returncode == 0 else ""
        if up.startswith(f"{remote}/"):
            candidates.add(up)
        elif up and not positionals:  # bare push：基线即上游分支的远端现值
            candidates.add(up)
        else:
            proc = _git(root, ["rev-parse", "--abbrev-ref", "HEAD"])
            if proc is None or proc.returncode != 0:
                return None
            branch = proc.stdout.strip()
            if not branch or branch == "HEAD":
                return None
            candidates.add(f"{remote}/{branch}")

    # 多 refspec 逐个处理：任一远端跟踪 ref 缺失（首推）或落到不同分支 -> 回退默认探测
    if len(candidates) != 1:
        return None
    ref = "refs/remotes/" + candidates.pop()
    proc = _git(root, ["rev-parse", "--verify", "--quiet", ref])
    return ref if proc is not None and proc.returncode == 0 else None


def _push_plans(cmd: str, cwd: Path) -> list[tuple[Path, str | None]]:
    """按命令链解析每次 push 的 (仓库根, 扫描基线)：跟踪 cd 目标；git -C 就地覆盖。
    与 guard_git_push 不同，这里 cd 段不是跳过而是要用——worktree 流的 push
    都以 cd <worktree> && git push 出现，session cwd 多半是主仓库（M5）。
    去重按 (root, base)：新语义下同 root 不同目标的基线不同，按 root 去重会
    吞掉链式第二条 push 的扫描使其免检（#43 审查 B1）。"""
    plans, seen = [], set()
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
            base = _push_base(root, tokens)
            key = (os.path.normpath(str(root)), base)
            if key not in seen:
                seen.add(key)
                plans.append((root, base))
    return plans


def _run_checker(root: Path, base: str | None = None):
    """-> (findings, blocking, warn, notes, report_only) 或 None（出错，fail-open）。"""
    cmd = [sys.executable, "-I", str(CHECKER), "--repo", str(root), "--json",
           "--max-show", str(MAX_SHOW)]
    if base:
        cmd += ["--base", base]
    try:
        proc = subprocess.run(
            cmd,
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
    if proc.returncode == 2:
        # rc 2 = checker 配置/仓库态错误：fail-open 照常放行，note 上浮原因供排查（M3）
        err = " / ".join((proc.stderr or "").strip().splitlines())[:200] or "(无 stderr)"
        return {"notes": [f"checker rc 2（配置或仓库态错误，fail-open）: {err}"]}
    return None  # 超时/OSError/坏输出：fail-open 无说明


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
    for root, base in _push_plans(cmd, Path(cwd).resolve()):
        real = _toplevel(root)
        if real is None:
            notes.append(f"skip(非 git 仓库): {root}")
            continue
        data = _run_checker(real, base)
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

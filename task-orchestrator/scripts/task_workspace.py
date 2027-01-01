#!/usr/bin/env python3
"""Parallel-task worktree manager for any git repository.

Ports the battle-tested bits of cc-connect's fufu_task.py into a generic,
repo-parameterized CLI:

  new <name>    create <base-dir>/<name> worktree on branch <prefix>/<name>
                (--branch-prefix, default "task"; --after-new runs a shell
                command inside the fresh tree, failure keeps the tree)
  list          show branch / clean-dirty / merged state per task worktree
  clean [--all] remove merged (or all) task worktrees; dirty trees are kept
  done <name>   remove one task worktree; refuses dirty trees
                (--delete-branch also force-deletes the branch, for callers
                that confirmed the content is merged, e.g. squash merges)

Submodules are initialized from the main checkout's local object store
(.git/modules/...) instead of the remote: a fresh remote (SSH) clone can
hang for minutes in automation contexts. Worktree removal handles the git
restriction that refuses trees containing submodules.
"""

import argparse
import datetime
import fcntl
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

NAME_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,40}$")
GIT = shutil.which("git") or "/usr/bin/git"
HOOK_DIR_CANDIDATES = (".claude", ".agents")
HOOK_CONFIG_FILES = (
    "hooks.json",
    ".claude/settings.json",
    ".claude/settings.local.json",
    ".agents/settings.json",
    ".agents/settings.local.json",
)
HOOK_TARGET_RE = re.compile(r"[A-Za-z0-9_@%+=:,./{}$^-]+\.(?:js|cjs|mjs|ts|py|sh|zsh)\b")


def git(args, cwd=None, check=True):
    proc = subprocess.run(
        [GIT] + args, cwd=str(cwd) if cwd else None, capture_output=True, text=True
    )
    if check and proc.returncode != 0:
        detail = (proc.stderr or proc.stdout).strip()
        raise RuntimeError("git %s 失败: %s" % (" ".join(args), detail))
    return proc


def repo_root(raw):
    root = Path(raw).expanduser().resolve()
    if not root.is_dir():
        raise RuntimeError("仓库目录不存在: %s" % root)
    git(["rev-parse", "--show-toplevel"], cwd=root)
    return root


def default_base_dir(repo):
    return repo.parent / (repo.name + "-workspaces")


def resolve_base_dir(repo, raw):
    base = Path(raw).expanduser().resolve() if raw else default_base_dir(repo)
    repo_real = os.path.realpath(repo)
    base_real = os.path.realpath(base)
    if base_real == repo_real or base_real.startswith(repo_real + os.sep):
        raise RuntimeError("工作区目录不能放在仓库内部: %s" % base)
    return base


def detect_base_branch(repo):
    proc = git(
        ["symbolic-ref", "--quiet", "--short", "refs/remotes/origin/HEAD"],
        cwd=repo,
        check=False,
    )
    if proc.returncode == 0:
        ref = proc.stdout.strip()
        if ref.startswith("origin/"):
            return ref[len("origin/"):]
    for candidate in ("develop", "main"):
        if (
            git(
                ["rev-parse", "--verify", "--quiet", "refs/heads/%s" % candidate],
                cwd=repo,
                check=False,
            ).returncode
            == 0
        ):
            return candidate
    raise RuntimeError("无法探测基线分支（origin/HEAD、develop、main 均不可用），请用 --base 指定")


def modules_root(repo):
    """Where this repo keeps submodule object stores (.git/modules)."""
    proc = git(["rev-parse", "--git-common-dir"], cwd=repo, check=False)
    if proc.returncode != 0:
        return repo / ".git" / "modules"
    common = Path(proc.stdout.strip())
    if not common.is_absolute():
        common = (repo / common).resolve()
    return common / "modules"


def submodule_entries(repo):
    """[(name, path)] declared in .gitmodules; empty when none."""
    proc = git(
        ["config", "--file", ".gitmodules", "--get-regexp", r"^submodule\..*\.path$"],
        cwd=repo,
        check=False,
    )
    entries = []
    for line in proc.stdout.splitlines():
        if not line.strip():
            continue
        key, _, path = line.partition(" ")
        name = key[len("submodule."):-len(".path")]
        entries.append((name, path.strip()))
    return entries


def init_submodules(repo, path):
    """Init submodules from the main checkout's local object store."""
    entries = submodule_entries(repo)
    if not entries:
        return True, "无子模块"
    git(["submodule", "init"], cwd=path)
    store_root = modules_root(repo)
    configured = []
    for name, sub_path in entries:
        store = store_root / sub_path
        if store.is_dir():
            git(["config", "submodule.%s.url" % name, str(store)], cwd=path)
            configured.append(name)
    if not configured:
        return (
            False,
            "主仓库 .git/modules 下没有本地对象库，子模块未初始化（可手动执行 git submodule update）",
        )
    try:
        proc = subprocess.run(
            [
                GIT,
                "-c",
                "protocol.file.allow=always",
                "submodule",
                "update",
                "--init",
                "--recursive",
            ],
            cwd=str(path),
            capture_output=True,
            text=True,
            timeout=180,
        )
    except subprocess.TimeoutExpired:
        return False, "子模块 update 超时"
    if proc.returncode != 0:
        return False, "子模块 update 失败: %s" % (proc.stderr or proc.stdout).strip()[:500]
    return True, "已从本地对象库初始化: %s" % ", ".join(configured)


def _hook_gitdir(path):
    gitdir = path / ".git"
    if gitdir.is_file():
        target = gitdir.read_text().strip()
        if target.startswith("gitdir:"):
            gitdir = path / target[len("gitdir:"):].strip()
    return gitdir


def _propagation_manifest(path):
    manifest_file = _hook_gitdir(path) / "propagated-hooks.txt"
    try:
        return [line for line in manifest_file.read_text().splitlines() if line.strip()]
    except OSError:
        return []


def propagate_untracked_hook_dirs(repo, path):
    """Copy untracked .claude/.agents files from the main checkout into a
    freshly created worktree.

    Tracked files arrive with git; untracked hook scripts and local settings
    do not — tree-registered hooks would then point at missing targets and
    the review gate silently no-ops (issue #54). Copied rel paths are recorded
    in a manifest inside the worktree's git admin dir (removed with the
    worktree); is_clean exempts exactly those files, so done/clean keep
    working without touching shared repo state — per-worktree info/exclude is
    NOT honored by git (`git rev-parse --git-path info/exclude` resolves to
    the common dir, empirically checked 2027-01-02).
    Returns (copied, failed) rel-path lists.
    """
    proc = git(["ls-files", "--others", "--exclude-standard"], cwd=repo, check=False)
    copied, failed = [], []
    for rel in proc.stdout.splitlines():
        if not rel or rel.split("/", 1)[0] not in HOOK_DIR_CANDIDATES:
            continue
        src, dst = repo / rel, path / rel
        if dst.exists() or not src.is_file():
            continue
        try:
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(str(src), str(dst))
            copied.append(rel)
        except OSError:
            failed.append(rel)
    if copied:
        try:
            manifest_file = _hook_gitdir(path) / "propagated-hooks.txt"
            manifest_file.parent.mkdir(parents=True, exist_ok=True)
            with open(manifest_file, "w") as fh:
                fh.writelines("%s\n" % rel for rel in copied)
        except OSError:
            print("WARN: 传播清单写入失败，传播文件会被判为未提交改动（done 会拒绝清理）")
    return copied, failed


def _iter_strings(node):
    if isinstance(node, str):
        yield node
    elif isinstance(node, list):
        for item in node:
            yield from _iter_strings(item)
    elif isinstance(node, dict):
        for value in node.values():
            yield from _iter_strings(value)


def missing_hook_targets(path):
    """Script paths referenced by hook configs in the tree but absent from it.

    Registrations ride tracked files into the worktree; their targets may not
    (gitignored scripts, or files the propagation could not cover). Missing
    targets mean a silently absent gate — return them for the caller to WARN.
    """
    missing, seen = [], set()
    for rel in HOOK_CONFIG_FILES:
        cfg = path / rel
        if not cfg.is_file():
            continue
        try:
            data = json.loads(cfg.read_text())
        except (OSError, ValueError):
            print("WARN: hook 配置无法解析: %s" % rel)
            continue
        for text in _iter_strings(data):
            text = text.replace('"', "").replace("'", "")
            for token in HOOK_TARGET_RE.findall(text):
                candidate = token.replace("${CLAUDE_PROJECT_DIR}/", "").replace(
                    "$CLAUDE_PROJECT_DIR/", ""
                )
                if candidate.startswith("./"):
                    candidate = candidate[2:]
                if (
                    candidate.startswith("~")
                    or candidate.startswith("/")
                    or candidate.startswith("$")
                    or candidate.startswith("-")
                    or "://" in candidate
                    or "node_modules" in candidate
                    or candidate in seen
                ):
                    continue
                seen.add(candidate)
                if not (path / candidate).is_file():
                    missing.append(candidate)
    return missing


def worktree_paths(repo):
    proc = git(["worktree", "list", "--porcelain"], cwd=repo, check=False)
    paths = set()
    for line in proc.stdout.splitlines():
        if line.startswith("worktree "):
            paths.add(os.path.realpath(line[len("worktree "):]))
    return paths


def task_worktrees(repo, base_dir):
    """[(name, path, branch)] for worktrees registered under base_dir."""
    registered = worktree_paths(repo)
    result = []
    if not base_dir.is_dir():
        return result
    for child in sorted(base_dir.iterdir()):
        if not child.is_dir() or child.name.startswith("."):
            continue
        real = os.path.realpath(child)
        if real in registered:
            result.append((child.name, Path(real), current_branch(Path(real))))
    return result


def is_clean(path):
    proc = git(
        ["status", "--porcelain", "--untracked-files=all"], cwd=path, check=False
    )
    if proc.returncode != 0:
        return False
    out = proc.stdout.strip()
    if not out:
        return True
    manifest = _propagation_manifest(path)
    if not manifest:
        return False
    for line in out.splitlines():
        if not line.startswith("?? "):
            return False
        if line[3:] not in manifest:
            return False
    return True


def current_branch(path):
    proc = git(["rev-parse", "--abbrev-ref", "HEAD"], cwd=path, check=False)
    return proc.stdout.strip() if proc.returncode == 0 else ""


def merged_branches(repo, base):
    proc = git(
        ["branch", "--merged", base, "--format=%(refname:short)"],
        cwd=repo,
        check=False,
    )
    return set(proc.stdout.split())


def remove_worktree(repo, path):
    """Remove a worktree that may contain submodules.

    git worktree remove refuses any tree containing submodules, so after the
    caller verifies it is clean we deinit, delete the directory and let
    worktree prune drop the admin entry.
    """
    subprocess.run(
        [GIT, "submodule", "deinit", "-f", "--all"],
        cwd=str(path),
        capture_output=True,
        text=True,
        timeout=180,
    )
    shutil.rmtree(str(path))
    git(["worktree", "prune"], cwd=repo, check=False)


def unique_name(repo, base_dir, name, prefix="task"):
    candidate, suffix = name, 2
    while True:
        branch = "%s/%s" % (prefix, candidate)
        exists = (base_dir / candidate).exists() or (
            git(
                ["rev-parse", "--verify", "--quiet", "refs/heads/%s" % branch],
                cwd=repo,
                check=False,
            ).returncode
            == 0
        )
        if not exists:
            return candidate
        candidate = "%s-%d" % (name[:37], suffix)
        suffix += 1


def base_dir_lock(base_dir):
    base_dir.mkdir(parents=True, exist_ok=True)
    handle = open(base_dir / ".task-workspace.lock", "w")
    fcntl.flock(handle, fcntl.LOCK_EX)
    return handle


def cmd_new(args):
    repo = repo_root(args.repo)
    base_dir = resolve_base_dir(repo, args.base_dir)
    name = (args.name or "").strip().lower()
    if not NAME_RE.match(name):
        raise RuntimeError(
            "名称只能使用小写字母、数字、点、下划线、连字符，且不超过 41 个字符"
        )
    base = args.base or detect_base_branch(repo)
    if git(["rev-parse", "--verify", "--quiet", base], cwd=repo, check=False).returncode != 0:
        raise RuntimeError("基线分支不存在: %s" % base)
    prefix = (getattr(args, "branch_prefix", None) or "task").strip().lower()
    if not NAME_RE.match(prefix):
        raise RuntimeError("分支前缀只能使用小写字母、数字、点、下划线、连字符")

    # 已有同名 <prefix>/<name> 分支（done 删树留分支后的重建路径）优先复用，
    # 不改名另起新分支；仅当分支不存在时才做重名避让。
    branch = "%s/%s" % (prefix, name)
    branch_exists = (
        git(
            ["rev-parse", "--verify", "--quiet", "refs/heads/%s" % branch],
            cwd=repo,
            check=False,
        ).returncode
        == 0
    )
    if not branch_exists:
        name = unique_name(repo, base_dir, name, prefix)
        branch = "%s/%s" % (prefix, name)
    path = (base_dir / name).resolve()

    fresh_tree = False
    with base_dir_lock(base_dir):
        if os.path.realpath(path) in worktree_paths(repo):
            print("工作区已存在，直接复用: %s" % path)
        else:
            fresh_tree = True
            if path.exists():
                raise RuntimeError("目录已存在但不是本仓库的 worktree: %s" % path)
            if branch_exists:
                print("复用已保留分支: %s" % branch)
                git(["worktree", "add", str(path), branch], cwd=repo)
            else:
                git(["worktree", "add", "-b", branch, str(path), base], cwd=repo)

    ok, detail = init_submodules(repo, path)
    print("工作区: %s" % path)
    print("分支:   %s（基于 %s）" % (branch, base))
    print("子模块: %s" % detail)
    if not ok:
        print("注意: 子模块未就绪，构建/测试前请先补初始化。")
    if fresh_tree:
        copied, failed = propagate_untracked_hook_dirs(repo, path)
        if copied:
            print(
                "Hook 目录传播: %d 个未跟踪文件（.claude/.agents → 本树，清单记入 "
                "worktree 管理目录，done/list 判净不受影响）" % len(copied)
            )
            for rel in copied:
                print("  + %s" % rel)
        else:
            print("Hook 目录传播: 无未跟踪 hook/配置文件（.claude/.agents）")
        missing = missing_hook_targets(path)
        if failed or missing:
            print("WARN: hook 目标缺失（闸门会静默失效，派发子代理前先补齐）:")
            for rel in failed:
                print("  ! 复制失败: %s" % rel)
            for rel in missing:
                print("  ! 缺失: %s" % rel)
        elif copied:
            print("Hook 目标核对: 无缺失")

    # --after-new：建树后的仓库级准备（如 hooksPath 指向本树、装依赖）。
    # 经 /bin/sh -c 在树内执行，字符串整串交给 shell，$(pwd) 等才可展开；
    # 失败不删树（保留现场排查），exit 3。
    cmd = getattr(args, "after_new", None)
    if cmd:
        proc = subprocess.run(
            cmd, shell=True, cwd=str(path), capture_output=True, text=True
        )
        if proc.returncode != 0:
            print("--after-new 失败（exit %d），worktree 已保留: %s" % (proc.returncode, path))
            tail = ((proc.stderr or "") + (proc.stdout or "")).strip()
            if tail:
                print(tail[-1500:])
            return 3
        output = ((proc.stdout or "") + (proc.stderr or "")).strip()
        if output:
            print("--after-new 输出尾部:\n%s" % output[-1500:])
    return 0


def cmd_list(args):
    repo = repo_root(args.repo)
    base_dir = resolve_base_dir(repo, args.base_dir)
    base = args.base or detect_base_branch(repo)
    merged = merged_branches(repo, base)
    items = task_worktrees(repo, base_dir)
    if not items:
        print("当前没有任务工作区（%s）。" % base_dir)
        return 0
    print("任务工作区（%s）：" % base_dir)
    for name, path, branch in items:
        health = "干净" if is_clean(path) else "有未提交改动"
        state = "已合并" if branch in merged else "未合并"
        print("- %s  %s（%s，%s）" % (name, branch, health, state))
        print("  路径: %s" % path)
    return 0


def cmd_clean(args):
    repo = repo_root(args.repo)
    base_dir = resolve_base_dir(repo, args.base_dir)
    base = args.base or detect_base_branch(repo)
    merged = merged_branches(repo, base)
    removed, kept = [], []
    with base_dir_lock(base_dir):
        for name, path, branch in task_worktrees(repo, base_dir):
            if not is_clean(path):
                kept.append("%s（有未提交改动）" % name)
                continue
            if branch in merged or args.all:
                try:
                    remove_worktree(repo, path)
                except Exception as exc:
                    kept.append("%s（清理失败: %s）" % (name, exc))
                    continue
                if branch in merged:
                    git(["branch", "-d", branch], cwd=repo, check=False)
                    removed.append("%s（worktree 与已合并分支 %s 已删除）" % (name, branch))
                else:
                    removed.append("%s（worktree 已删除，分支 %s 未合并，已保留）" % (name, branch))
            else:
                kept.append("%s（分支 %s 未合并到 %s）" % (name, branch, base))
        git(["worktree", "prune"], cwd=repo, check=False)
    if removed:
        print("已清理：")
        for item in removed:
            print("- %s" % item)
    else:
        print("没有可清理的任务工作区。")
    if kept:
        print("保留：")
        for item in kept:
            print("- %s" % item)
    return 0


def cmd_done(args):
    repo = repo_root(args.repo)
    base_dir = resolve_base_dir(repo, args.base_dir)
    base = args.base or detect_base_branch(repo)
    name = (args.name or "").strip().lower()
    target = None
    for item_name, path, branch in task_worktrees(repo, base_dir):
        if item_name == name:
            target = (item_name, path, branch)
            break
    if target is None:
        print("未找到任务工作区: %s" % name)
        return 1
    item_name, path, branch = target
    with base_dir_lock(base_dir):
        if not is_clean(path):
            print("拒绝清理 %s：有未提交改动。请先提交或丢弃改动。" % item_name)
            return 1
        remove_worktree(repo, path)
        if args.delete_branch:
            proc = git(["branch", "-D", branch], cwd=repo, check=False)
            if proc.returncode != 0:
                detail = (proc.stderr or proc.stdout).strip()
                print(
                    "已清理 %s 的 worktree；分支 %s 删除失败（可能仍被其他 worktree checkout）：%s"
                    % (item_name, branch, detail)
                )
            else:
                print("已清理 %s（worktree 与分支 %s 已删除）" % (item_name, branch))
        elif branch in merged_branches(repo, base):
            git(["branch", "-d", branch], cwd=repo, check=False)
            print("已清理 %s（worktree 与已合并分支 %s）" % (item_name, branch))
        else:
            print("已清理 %s 的 worktree；分支 %s 未合并，已保留。" % (item_name, branch))
        git(["worktree", "prune"], cwd=repo, check=False)
    return 0


def main(argv):
    parser = argparse.ArgumentParser(description="并行任务 worktree 管理")
    sub = parser.add_subparsers(dest="command", required=True)

    new = sub.add_parser("new", help="创建任务工作区")
    new.add_argument("name")
    new.add_argument("--repo", required=True)
    new.add_argument("--base", help="基线分支（默认 origin/HEAD → develop → main）")
    new.add_argument("--base-dir", help="工作区根目录（默认 <仓库同级>/<仓库名>-workspaces）")
    new.add_argument(
        "--branch-prefix",
        default="task",
        help="分支前缀（默认 task，即 task/<name>）",
    )
    new.add_argument(
        "--after-new",
        help="建树后经 /bin/sh -c 在树内执行的准备命令；失败保留现场并 exit 3",
    )
    new.add_argument("--description", help="任务描述（仅展示用，可省略）")
    new.set_defaults(func=cmd_new)

    lst = sub.add_parser("list", help="列出任务工作区")
    lst.add_argument("--repo", required=True)
    lst.add_argument("--base", help="基线分支（默认 origin/HEAD → develop → main）")
    lst.add_argument("--base-dir")
    lst.set_defaults(func=cmd_list)

    clean = sub.add_parser("clean", help="清理已合并或失效的任务工作区")
    clean.add_argument("--all", action="store_true", help="连未合并分支的 worktree 一起删（分支保留）")
    clean.add_argument("--repo", required=True)
    clean.add_argument("--base")
    clean.add_argument("--base-dir")
    clean.set_defaults(func=cmd_clean)

    done = sub.add_parser("done", help="清理单个任务工作区")
    done.add_argument("name")
    done.add_argument("--repo", required=True)
    done.add_argument("--base")
    done.add_argument("--base-dir")
    done.add_argument(
        "--delete-branch",
        action="store_true",
        help="删树后强制删除任务分支（-D）；仅当调用方已确认分支内容已合入（如 squash 合入）时使用",
    )
    done.set_defaults(func=cmd_done)

    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except RuntimeError as exc:
        print("错误: %s" % exc, file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

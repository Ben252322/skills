#!/usr/bin/env python3
"""finish_unit.py — post-merge finishing sequence for a ledger/worktree unit.

One generic sequence replacing the per-batch 8-step manual checklist, in order:

  1. (optional) run the repo merge-policy command — must exit 0 to continue;
  2. verify the PR is actually MERGED (GitHub auto-close of `Closes #n` is not
     reliable, so step 3 never assumes it);
  3. close listed issues that are still OPEN (`gh issue close -c "fixed in #<PR>"`),
     verifying each ends CLOSED;
  4. run repo-specific post-merge commands (repeatable --post-merge-cmd,
     executed with cwd=--cwd; e.g. ui submodule integration-branch fast-forward);
  5. clean the task workspace via task_workspace.py `done` (optional --worktree).

`--dry-run` prints the exact plan and executes nothing. Exit 0 on success,
non-zero on the first failed step with its stderr shown.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
from pathlib import Path

TASK_WORKSPACE = str(Path(__file__).resolve().with_name("task_workspace.py"))


def run(cmd: list[str], cwd: str | None = None) -> tuple[int, str]:
    p = subprocess.run(cmd, capture_output=True, text=True, cwd=cwd)
    return p.returncode, (p.stdout or "") + (p.stderr or "")


def gh(args: list[str]) -> tuple[int, str]:
    return run(["gh", *args])


def pr_state(repo: str, pr: int) -> tuple[str | None, str]:
    rc, out = gh(["pr", "view", str(pr), "--repo", repo, "--json", "state"])
    if rc != 0:
        return None, out
    try:
        return json.loads(out).get("state"), ""
    except json.JSONDecodeError:
        return None, out


def issue_state(repo: str, issue: int) -> str | None:
    rc, out = gh(["issue", "view", str(issue), "--repo", repo, "--json", "state"])
    if rc != 0:
        return None
    try:
        return json.loads(out).get("state")
    except json.JSONDecodeError:
        return None


def describe_plan(args) -> list[str]:
    lines = [f"finish_unit plan for {args.repo}#{args.pr}:"]
    if args.policy_cmd:
        lines.append(f"  1. policy: {args.policy_cmd}")
    lines.append(f"  2. verify PR #{args.pr} is MERGED")
    if args.issues:
        lines.append(f"  3. close issues (if OPEN): {', '.join('#' + str(n) for n in args.issues)}")
    for i, cmd in enumerate(args.post_merge_cmd):
        lines.append(f"  4. post-merge[{i}] in {args.cwd}: {cmd}")
    if args.worktree:
        lines.append(f"  5. task_workspace done {args.worktree}"
                     + (" --delete-branch" if args.delete_branch else ""))
    return lines


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--repo", required=True, help="OWNER/REPO")
    ap.add_argument("--pr", required=True, type=int)
    ap.add_argument("--issues", default="", help="comma-separated issue numbers to close after merge")
    ap.add_argument("--policy-cmd", default="", help="merge-policy shell command (must exit 0)")
    ap.add_argument("--post-merge-cmd", action="append", default=[],
                    help="repo-specific finishing command (repeatable)")
    ap.add_argument("--cwd", default=".", help="working directory for post-merge commands")
    ap.add_argument("--worktree", default="", help="task_workspace name to `done` at the end")
    ap.add_argument("--delete-branch", action="store_true", help="pass --delete-branch to task_workspace done")
    ap.add_argument("--dry-run", action="store_true", help="print the plan, execute nothing")
    args = ap.parse_args(argv)
    try:
        args.issues = [int(x) for x in args.issues.split(",") if x.strip()]
    except ValueError:
        print("--issues must be comma-separated integers", file=sys.stderr)
        return 5
    args.cwd = str(Path(args.cwd).resolve())

    if args.dry_run:
        print("\n".join(describe_plan(args)))
        return 0

    if args.policy_cmd:
        rc, out = run(["sh", "-c", args.policy_cmd])
        if rc != 0:
            print(f"FAIL at merge policy (rc={rc}):\n{out[:2000]}", file=sys.stderr)
            return 1
        print("ok: merge policy")

    state, err = pr_state(args.repo, args.pr)
    if state != "MERGED":
        print(f"PR {args.pr} state is {state or 'unknown'}, expected MERGED:\n{err[:500]}", file=sys.stderr)
        return 1
    print(f"ok: PR {args.pr} is MERGED")

    for n in args.issues:
        st = issue_state(args.repo, n)
        if st == "OPEN":
            rc, out = gh(["issue", "close", str(n), "--repo", args.repo, "--comment", f"fixed in #{args.pr}"])
            if rc != 0:
                print(f"FAIL closing #{n}:\n{out[:500]}", file=sys.stderr)
                return 1
        st = issue_state(args.repo, n)
        if st != "CLOSED":
            print(f"FAIL issue #{n} is {st or 'unknown'}, expected CLOSED", file=sys.stderr)
            return 1
        print(f"ok: issue #{n} CLOSED")

    for i, cmd in enumerate(args.post_merge_cmd):
        rc, out = run(["sh", "-c", cmd], cwd=args.cwd)
        if rc != 0:
            print(f"FAIL at post-merge[{i}] (rc={rc}):\n{out[:2000]}", file=sys.stderr)
            return 1
        print(f"ok: post-merge[{i}]")

    if args.worktree:
        ws = ["python3", TASK_WORKSPACE, "done", args.worktree, "--repo", args.cwd]
        if args.delete_branch:
            ws.append("--delete-branch")
        rc, out = run(ws)
        if rc != 0:
            print(f"FAIL at task_workspace done (rc={rc}):\n{out[:2000]}", file=sys.stderr)
            return 1
        print(f"ok: task workspace {args.worktree} done")
    return 0


if __name__ == "__main__":
    sys.exit(main())

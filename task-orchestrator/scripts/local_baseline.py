#!/usr/bin/env python3
"""local_baseline.py — one-command local reproduction of the CI coverage gate.

Fixes the "baseline-free local run gives a false green" failure mode
(fufu-wms auto-issue r4: three CI red lights on require-form → typed-throw
migrations). Sequence:

  1. `git worktree add --detach <out> <base>` (reuses an existing worktree at
     that path);
  2. run the test command there (default `mvn -q test` — same as CI);
  3. verify the coverage report exists at <out>/<report>;
  4. print the exact check-coverage command to run against the real baseline.

Exit 0 when the baseline is ready; non-zero on the first failed step.
"""
from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path


def run(cmd: list[str], cwd: str | None = None, timeout: int = 3600) -> tuple[int, str]:
    p = subprocess.run(cmd, capture_output=True, text=True, cwd=cwd, timeout=timeout)
    return p.returncode, (p.stdout or "") + (p.stderr or "")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--repo", required=True, help="repository root")
    ap.add_argument("--base", required=True, help="base sha/ref to build the baseline from")
    ap.add_argument("--out", default="", help="worktree path (default: <repo>-baseline)")
    ap.add_argument("--test-cmd", default="mvn -q test", help="run in the worktree (default: mvn -q test)")
    ap.add_argument("--report", default="target/site/jacoco/jacoco.xml",
                    help="coverage report path relative to the worktree")
    ap.add_argument("--coverage-script", default="scripts/check-coverage.py",
                    help="repo coverage gate script for the printed follow-up command")
    ap.add_argument("--remove", action="store_true", help="remove the worktree after the run")
    args = ap.parse_args(argv)
    repo = str(Path(args.repo).resolve())
    out = str(Path(args.out).resolve()) if args.out else repo.rstrip("/") + "-baseline"

    rc, out_txt = run(["git", "-C", repo, "worktree", "add", "--detach", out, args.base])
    reused = "already registered" in out_txt or "already exists" in out_txt
    if rc != 0 and not reused:
        print(f"FAIL worktree add (rc={rc}):\n{out_txt[:1500]}", file=sys.stderr)
        return 1
    if reused:
        # a reused worktree may sit on an older commit than --base: comparing
        # against that stale baseline would repeat the false-green failure mode
        rc2, head = run(["git", "-C", out, "rev-parse", "HEAD"])
        if rc2 != 0:
            print(f"FAIL {out} is not a usable worktree (rev-parse rc={rc2}); remove it and retry",
                  file=sys.stderr)
            return 1
        rc3, base_sha = run(["git", "-C", repo, "rev-parse", args.base])
        if rc3 != 0:
            # 与 HEAD 解析失败同口径：基线未知时静默复用会重复假绿失败模式
            print(f"FAIL cannot resolve --base {args.base!r} (rev-parse rc={rc3}); remove {out} and retry",
                  file=sys.stderr)
            return 1
        if head.strip() != base_sha.strip():
            run(["git", "-C", repo, "worktree", "remove", "--force", out])
            rc, out_txt = run(["git", "-C", repo, "worktree", "add", "--detach", out, args.base])
            if rc != 0:
                print(f"FAIL worktree rebuild (rc={rc}):\n{out_txt[:1500]}", file=sys.stderr)
                return 1
            reused = False
            print(f"stale worktree (HEAD {head.strip()[:7]} != base {base_sha.strip()[:7]}) rebuilt")
    print(f"worktree ready: {out} @ {args.base}" + (" (reused)" if reused else ""))

    rc, out_txt = run(["sh", "-c", args.test_cmd], cwd=out)
    if rc != 0:
        print(f"FAIL test command (rc={rc}):\n{out_txt[-2000:]}", file=sys.stderr)
        return 1
    print(f"tests green on baseline {args.base}")

    report = Path(out) / args.report
    if not report.exists():
        print(f"FAIL coverage report missing: {report}", file=sys.stderr)
        return 1

    print("baseline ready. Now run the gate against it:")
    print(f"  python3 {args.coverage_script} target/site/jacoco/jacoco.xml "
          f"--baseline {report} --base {args.base}")
    if args.remove:
        run(["git", "-C", repo, "worktree", "remove", "--force", out])
        print("worktree removed")
    else:
        print(f"(kept for re-runs; clean with: git -C {repo} worktree remove --force {out})")
    return 0


if __name__ == "__main__":
    sys.exit(main())

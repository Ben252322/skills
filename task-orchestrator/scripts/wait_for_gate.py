#!/usr/bin/env python3
"""wait_for_gate.py — CI gate waiting primitive for task-orchestrator.

Replaces hand-written `sleep N; gh pr checks` polling loops and leaky
background watchers with one foreground process that:

- polls the latest pull_request run of a PR with adaptive backoff (60s -> cap);
- warns when jobs queue longer than --queue-warn minutes (runner starvation,
  see the machine runner-watchdog) instead of failing silently;
- classifies red runs: infrastructure failures (checkout/submodule/network)
  are auto-rerun via `gh run rerun --failed` exactly once, anything else
  returns control to the agent for diagnosis;
- on green, verifies the PR base is still the target branch head and exits 3
  with the sync recipe when develop moved (baseRefOid drift), so the caller
  merges origin/<base> into the branch and pushes once instead of waiting out
  a doomed green.

Merge execution is NOT part of this primitive: finish_unit.py owns the
merge/close/cleanup sequence, so there is exactly one merge path.

Exit codes: 0 green · 1 still pending (--once) ·
2 unclassified red · 3 needs sync (base drifted) · 4 timed out · 5 usage/API error.
"""
from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
import time
from datetime import datetime, timezone

POLL_MIN = 15
POLL_CAP = 300
QUEUE_WARN_DEFAULT = 15
# `could not read Username` is the expired-PAT signature (repo memory): a rerun
# will fail identically, so it is detected BEFORE the infra-rerun decision.
PAT_EXPIRY = re.compile(r"could not read user(?:name)?", re.I)
# Log fingerprints of known transient-infrastructure failures. One auto-rerun
# is allowed for these; everything else goes back to the agent.
INFRA_PATTERNS = [
    r"github\.com:\s*443",
    r"connection (?:reset|timed out|refused)",
    r"connection reset by peer",
    r"(?:ssl|tls)\s*(?:eof|handshake|certificate)",
    r"(?:checkout|clone).*(?:submodule|failed)",
    r"submodule.*(?:failed|fatal)",
    r"the runner has received a shutdown signal",
    r"runner lost",
    r"job was canceled",
    r"self-hosted.*(?:offline|queued)",
    r"no space left on device",
]


def gh(args: list[str], timeout: int = 60) -> tuple[int, str]:
    """Shell out to gh; tests monkeypatch this."""
    try:
        p = subprocess.run(["gh", *args], capture_output=True, text=True, timeout=timeout)
        return p.returncode, (p.stdout or "") + (p.stderr or "")
    except subprocess.TimeoutExpired:
        return 124, "gh timed out"


def is_infra_failure(log_text: str) -> bool:
    low = log_text.lower()
    return any(re.search(p, low) for p in INFRA_PATTERNS)


def next_poll(last: int, floor: int) -> int:
    """Adaptive backoff: start at floor, grow 1.5x, cap at POLL_CAP."""
    return min(POLL_CAP, max(floor, int(last * 1.5)))


def pick_run(runs_json: str, head_sha: str) -> dict | None:
    """Latest pull_request run whose headSha matches the PR head."""
    try:
        runs = json.loads(runs_json)
    except json.JSONDecodeError:
        return None
    for r in runs:
        if r.get("headSha") == head_sha:
            return r
    return None


def branch_head(repo: str, base: str) -> str | None:
    rc, out = gh(["api", f"repos/{repo}/branches/{base}", "--jq", ".commit.sha"])
    return out.strip() if rc == 0 and out.strip() else None


def pr_info(repo: str, pr: int) -> tuple[str, str, str] | None:
    """(headBranch, headSha, baseRefOid)"""
    rc, out = gh(["pr", "view", str(pr), "--repo", repo,
                  "--json", "headRefName,headRefOid,baseRefOid"])
    if rc != 0:
        return None
    try:
        d = json.loads(out)
    except json.JSONDecodeError:
        return None
    return d.get("headRefName", ""), d.get("headRefOid", ""), d.get("baseRefOid", "")


def jobs_queued_minutes(repo: str, run_id: str) -> float | None:
    rc, out = gh(["api", f"repos/{repo}/actions/runs/{run_id}/jobs"], 30)
    if rc != 0:
        return None
    try:
        data = json.loads(out)
        jobs = data.get("jobs", []) if isinstance(data, dict) else []
    except json.JSONDecodeError:
        return None
    ages = []
    now = datetime.now(timezone.utc)
    for j in jobs:
        if j.get("status") == "queued" and not j.get("started_at"):
            try:
                t0 = datetime.fromisoformat(j["created_at"].replace("Z", "+00:00"))
                ages.append((now - t0).total_seconds() / 60)
            except (KeyError, ValueError):
                continue
    return max(ages) if ages else None


def failed_jobs(repo: str, run_id: str) -> list[str]:
    rc, out = gh(["api", f"repos/{repo}/actions/runs/{run_id}/jobs"], 30)
    if rc != 0:
        return []
    try:
        data = json.loads(out)
        jobs = data.get("jobs", []) if isinstance(data, dict) else []
        return [j["name"] for j in jobs if j.get("conclusion") == "failure"]
    except (json.JSONDecodeError, KeyError):
        return []


def run_log(repo: str, run_id: str) -> str:
    rc, out = gh(["run", "view", run_id, "--repo", repo, "--log-failed"], 120)
    return out if rc == 0 else ""


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--repo", required=True, help="OWNER/REPO")
    ap.add_argument("--pr", required=True, type=int)
    ap.add_argument("--base", default="develop", help="target branch for freshness check")
    ap.add_argument("--poll", type=int, default=60, help="initial poll seconds")
    ap.add_argument("--max-wait", type=int, default=2400, help="give up after N seconds")
    ap.add_argument("--queue-warn", type=int, default=QUEUE_WARN_DEFAULT,
                    help="warn when a job stays queued > N minutes")
    ap.add_argument("--rerun-infra", action="store_true",
                    help="auto `gh run rerun --failed` once for infrastructure failures")
    ap.add_argument("--workflow", default="",
                    help="only consider runs of this workflow name (multi-workflow repos)")
    ap.add_argument("--once", action="store_true", help="single check, no polling loop")
    args = ap.parse_args(argv)
    if not shutil.which("gh"):
        print("gh CLI not found in PATH", file=sys.stderr)
        return 5

    info = pr_info(args.repo, args.pr)
    if not info:
        print(f"cannot read PR {args.pr}: check gh auth / --repo", file=sys.stderr)
        return 5
    head_branch, head_sha, _ = info
    started = time.time()
    poll = args.poll
    rerun_used = False
    cancelled_seen: set[str] = set()

    while True:
        list_args = ["run", "list", "--repo", args.repo, "--branch", head_branch,
                     "--event", "pull_request", "--limit", "10",
                     "--json", "databaseId,status,conclusion,headSha,createdAt"]
        if args.workflow:
            list_args[2:2] = ["--workflow", args.workflow]
        rc, out = gh(list_args)
        run_rec = pick_run(out, head_sha) if rc == 0 else None
        if run_rec is None:
            print(f"no pull_request run found for {head_branch} @ {head_sha[:7]}; "
                  "push missing or workflow not triggered yet")
            if args.once:
                return 1
        else:
            rid = str(run_rec["databaseId"])
            status, conclusion = run_rec.get("status", ""), run_rec.get("conclusion")
            if status in ("queued", "in_progress") or conclusion is None:
                q = jobs_queued_minutes(args.repo, rid)
                if q is not None and q > args.queue_warn:
                    print(f"WARN run {rid}: job queued {q:.0f}m > {args.queue_warn}m — "
                          "runner likely starved/offline (see runner-watchdog log)")
                if args.once:
                    return 1
            elif conclusion == "success":
                fresh = branch_head(args.repo, args.base)
                base_now = pr_info(args.repo, args.pr)
                base_oid = base_now[2] if base_now else ""
                if fresh and base_oid and base_oid != fresh:
                    print(f"GREEN but base drifted: PR baseRefOid {base_oid[:7]} != {args.base} head {fresh[:7]}. "
                          f"Sync: git merge origin/{args.base} locally, push together with pending work, "
                          "then wait again (L2: re-review increment + re-post marker with new head).")
                    return 3
                print(f"GREEN run {rid} and base fresh ({args.base} @ {str(fresh)[:7]})")
                return 0
            elif conclusion == "failure":
                log_txt = run_log(args.repo, rid)
                if PAT_EXPIRY.search(log_txt):
                    print(f"RED run {rid}: `could not read Username` — expired PAT/token signature "
                          "(rerun would fail identically; rotate the token, see repo memory "
                          "ci-submodule-token-expiry), then re-dispatch")
                    return 2
                if args.rerun_infra and not rerun_used and is_infra_failure(log_txt):
                    rerun_used = True
                    rr = gh(["run", "rerun", rid, "--failed", "--repo", args.repo])
                    if rr[0] == 0:
                        print(f"run {rid} failed with infrastructure fingerprints; "
                              "`gh run rerun --failed` issued once, continuing to wait")
                        poll = args.poll
                        if not args.once:
                            time.sleep(next_poll(poll, args.poll))
                        continue
                print(f"RED run {rid}; failed jobs: {', '.join(failed_jobs(args.repo, rid)) or 'unknown'}")
                if log_txt:
                    tail = "\n".join(log_txt.strip().splitlines()[-20:])
                    print("--- failed log tail ---\n" + tail)
                return 2
            elif conclusion == "cancelled":
                if rid in cancelled_seen:
                    print(f"run {rid} cancelled and no newer run appeared for this head — "
                          "treat as red (superseded push would have a new run id)")
                    return 2
                cancelled_seen.add(rid)
                print(f"run {rid} cancelled (likely superseded by a newer push); re-resolving")
                if args.once:
                    return 1
            elif conclusion in ("skipped", "neutral", "timed_out", "startup_failure", "action_required"):
                print(f"run {rid} concluded {conclusion}; treating as no-op red"
                      + (" (deployment gate waiting for approval — resolve in Actions UI)"
                         if conclusion == "action_required" else ""))
                return 2

        if time.time() - started > args.max_wait:
            print(f"timed out after {args.max_wait}s waiting for PR {args.pr} gate")
            return 4
        poll = next_poll(poll, args.poll)
        time.sleep(poll)


if __name__ == "__main__":
    sys.exit(main())

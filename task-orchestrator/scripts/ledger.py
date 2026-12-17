#!/usr/bin/env python3
"""Task ledger for the task-orchestrator skill.

The ledger is the single source of truth for a multi-task run. Only the
coordinator (main session) writes it, through this CLI. The Stop hook
(stop_guard.py) reads it to decide whether the session may end its turn.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import tempfile
import time
from pathlib import Path

STATUSES = ("pending", "running", "parked", "done", "blocked", "needs-human", "dropped")
TERMINAL = {"done", "blocked", "needs-human", "dropped"}
NOTE_REQUIRED = {"parked", "blocked", "needs-human", "dropped"}
# A running task older than this is probably not backed by a live subagent any more.
STALE_RUNNING_SECONDS = int(float(os.environ.get("TASK_ORCHESTRATOR_STALE_HOURS", "6")) * 3600)


class LedgerError(Exception):
    pass


def runs_dir() -> Path:
    return Path(os.environ.get("TASK_ORCHESTRATOR_RUNS_DIR", Path.home() / ".claude" / "runs"))


def ledger_path(session: str) -> Path:
    return runs_dir() / session / "ledger.json"


def load(path: Path) -> dict | None:
    try:
        return json.loads(path.read_text())
    except FileNotFoundError:
        return None


def save(path: Path, ledger: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    ledger["updated_at"] = int(time.time())
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".ledger-", suffix=".json")
    with os.fdopen(fd, "w") as f:
        json.dump(ledger, f, ensure_ascii=False, indent=2)
        f.write("\n")
    os.replace(tmp, path)


def progress_hash(ledger: dict) -> str:
    """Only task membership and statuses count as progress; notes and decisions do not."""
    body = sorted((t["id"], t["status"]) for t in ledger["tasks"])
    return hashlib.sha256(json.dumps(body).encode()).hexdigest()


def task_index(ledger: dict) -> dict[str, dict]:
    return {t["id"]: t for t in ledger["tasks"]}


def classify(ledger: dict) -> dict[str, list[dict]]:
    """Bucket tasks into running / parked / ready / stuck / waiting / terminal.

    parked  = waiting on something outside the run (deploy, CI, a person), with a note.
    stuck   = pending, but some dependency ended in a non-done terminal state,
              so it can never become ready without human input.
    waiting = pending, dependencies still in flight.
    """
    idx = task_index(ledger)
    dead = {t["id"] for t in ledger["tasks"] if t["status"] in TERMINAL and t["status"] != "done"}
    changed = True
    while changed:
        changed = False
        for t in ledger["tasks"]:
            if t["status"] == "pending" and t["id"] not in dead and any(d in dead for d in t.get("deps", [])):
                dead.add(t["id"])
                changed = True
    out: dict[str, list[dict]] = {k: [] for k in ("running", "parked", "ready", "stuck", "waiting", "terminal")}
    for t in ledger["tasks"]:
        st = t["status"]
        if st in TERMINAL:
            out["terminal"].append(t)
        elif st in ("running", "parked"):
            out[st].append(t)
        elif t["id"] in dead:
            out["stuck"].append(t)
        elif all(idx[d]["status"] == "done" for d in t.get("deps", [])):
            out["ready"].append(t)
        else:
            out["waiting"].append(t)
    return out


def stale_running(ledger: dict, now: float | None = None) -> list[dict]:
    now = time.time() if now is None else now
    return [
        t for t in ledger["tasks"]
        if t["status"] == "running" and now - t.get("started_at", now) > STALE_RUNNING_SECONDS
    ]


def summary(ledger: dict) -> str:
    """One-line board for the user: progress, what is in flight, what needs them."""
    c = classify(ledger)
    tasks = ledger["tasks"]
    done = sum(1 for t in tasks if t["status"] == "done")
    parts = [f"{done}/{len(tasks)} done"]
    for label, key in (("running", "running"), ("parked", "parked"), ("ready", "ready")):
        if c[key]:
            parts.append(f"{label} " + ",".join(t["id"] for t in c[key]))
    gated = [t["id"] for t in tasks if t["status"] == "needs-human"]
    if gated:
        parts.append("needs you " + ",".join(gated))
    blocked = [t["id"] for t in tasks if t["status"] == "blocked"]
    if blocked:
        parts.append("blocked " + ",".join(blocked))
    return " · ".join(parts)


def _require(ledger: dict | None) -> dict:
    if ledger is None:
        raise LedgerError("no ledger for this session; run `ledger.py init` first")
    if ledger.get("closed"):
        raise LedgerError("ledger is closed")
    return ledger


def cmd_init(ledger, args):
    if ledger is not None and not ledger.get("closed"):
        if ledger["goal"] == args.goal:
            return ledger, "ledger already initialized (no-op)"
        raise LedgerError("an open ledger with a different goal exists; close or abort it first")
    return {
        "goal": args.goal, "closed": False, "created_at": int(time.time()),
        "cwd": os.getcwd(), "tasks": [], "gates": [],
    }, "initialized"


def cmd_add(ledger, args):
    ledger = _require(ledger)
    idx = task_index(ledger)
    deps = list(dict.fromkeys(d.strip() for chunk in (args.deps or []) for d in chunk.split(",") if d.strip()))
    missing = [d for d in deps if d not in idx]
    if missing:
        raise LedgerError(f"unknown deps: {', '.join(missing)} (add dependencies first)")
    task = {
        "id": args.id,
        "title": args.title,
        "deps": deps,
        "status": "pending",
        "acceptance": args.acceptance or [],
        "verify": args.verify or "",
        "branch": "",
        "report": "",
        "note": "",
    }
    if args.id in idx:
        existing = idx[args.id]
        if {k: existing[k] for k in ("title", "deps", "acceptance", "verify")} == {
            k: task[k] for k in ("title", "deps", "acceptance", "verify")
        }:
            return ledger, f"{args.id} already present (no-op)"
        raise LedgerError(f"task {args.id} already exists with different fields")
    if not task["acceptance"]:
        raise LedgerError("at least one --acceptance criterion is required")
    ledger["tasks"].append(task)
    return ledger, f"added {args.id}"


def cmd_set(ledger, args):
    ledger = _require(ledger)
    t = task_index(ledger).get(args.id)
    if t is None:
        raise LedgerError(f"unknown task {args.id}")
    new_status = args.status or t["status"]
    new_note = t["note"] if args.note is None else args.note
    if new_status in NOTE_REQUIRED and not new_note.strip():
        raise LedgerError(f"status {new_status} requires a non-empty --note explaining why")
    if args.status:
        if t["status"] == "needs-human" and args.status != "needs-human":
            ledger["gates"] = [g for g in ledger["gates"] if g["task"] != args.id]
        t["status"] = args.status
        if args.status == "running":
            t["started_at"] = int(time.time())
    for field in ("note", "branch", "report"):
        val = getattr(args, field)
        if val is not None:
            t[field] = val
    return ledger, f"{args.id} -> {t['status']}"


def cmd_gate(ledger, args):
    ledger = _require(ledger)
    t = task_index(ledger).get(args.id)
    if t is None:
        raise LedgerError(f"unknown task {args.id}")
    t["status"] = "needs-human"
    t["note"] = args.question
    ledger["gates"] = [g for g in ledger["gates"] if g["task"] != args.id]
    ledger["gates"].append(
        {"task": args.id, "question": args.question, "default": args.default, "why_human": args.why_human}
    )
    return ledger, f"{args.id} parked for human: {args.question}"


def cmd_answer(ledger, args):
    """Record the user's answer to a gate and put the task back in play."""
    ledger = _require(ledger)
    t = task_index(ledger).get(args.id)
    if t is None:
        raise LedgerError(f"unknown task {args.id}")
    gate = next((g for g in ledger["gates"] if g["task"] == args.id), None)
    if gate is None:
        raise LedgerError(f"task {args.id} has no open gate")
    ledger["gates"] = [g for g in ledger["gates"] if g["task"] != args.id]
    ledger.setdefault("decisions", []).append(
        {"task": args.id, "question": gate["question"], "choice": args.choice, "by": "user"}
    )
    t["status"] = args.status
    t["note"] = args.choice if args.status in NOTE_REQUIRED else ""
    if args.status == "running":
        t["started_at"] = int(time.time())
    return ledger, f"{args.id}: user answered {args.choice!r} -> {args.status}"


def cmd_decide(ledger, args):
    ledger = _require(ledger)
    if args.id not in task_index(ledger):
        raise LedgerError(f"unknown task {args.id}")
    ledger.setdefault("decisions", []).append({"task": args.id, "question": args.question, "choice": args.choice})
    return ledger, f"{args.id}: decided {args.choice!r}; task stays dispatchable"


def cmd_pause(ledger, args):
    ledger = _require(ledger)
    ledger["paused"] = args.user_quote
    return ledger, "paused; the Stop hook will let the session end. Resume with `resume`."


def cmd_resume(ledger, args):
    ledger = _require(ledger)
    ledger.pop("paused", None)
    return ledger, "resumed"


def render_status(ledger: dict) -> str:
    c = classify(ledger)
    lines = [f"goal: {ledger['goal']}" + ("  [CLOSED]" if ledger.get("closed") else "")]
    if ledger.get("paused"):
        lines.append(f"PAUSED at user request: {ledger['paused']}")
    now = time.time()
    for t in ledger["tasks"]:
        deps = f" deps={','.join(t['deps'])}" if t["deps"] else ""
        note = f"  ({t['note']})" if t["note"] else ""
        age = ""
        if t["status"] == "running" and t.get("started_at"):
            age = f" [{(now - t['started_at']) / 3600:.1f}h]"
        lines.append(f"  {t['id']:<6} {t['status']:<12} {t['title']}{deps}{age}{note}")
    counts = {s: sum(1 for t in ledger["tasks"] if t["status"] == s) for s in STATUSES}
    lines.append("counts: " + " ".join(f"{s}={n}" for s, n in counts.items() if n))
    lines.append("ready: " + (", ".join(t["id"] for t in c["ready"]) or "-"))
    if c["stuck"]:
        lines.append("stuck (dep not done): " + ", ".join(t["id"] for t in c["stuck"]))
    stale = stale_running(ledger, now)
    if stale:
        lines.append("STALE running (> %gh, check the subagent is alive): " % (STALE_RUNNING_SECONDS / 3600)
                     + ", ".join(t["id"] for t in stale))
    for g in ledger["gates"]:
        lines.append(f"gate {g['task']}: {g['question']}  [default: {g['default']}] why human: {g.get('why_human', '')}")
    for d in ledger.get("decisions", []):
        lines.append(f"decided {d['task']}: {d['question']} -> {d['choice']}")
    return "\n".join(lines)


def cmd_status(ledger, args):
    if ledger is None:
        raise LedgerError("no ledger for this session")
    return None, render_status(ledger)


def cmd_next(ledger, args):
    ledger = _require(ledger)
    ready = classify(ledger)["ready"]
    if not ready:
        return None, "no ready tasks"
    return None, "\n".join(json.dumps(t, ensure_ascii=False) for t in ready)


def cmd_close(ledger, args):
    ledger = _require(ledger)
    c = classify(ledger)
    open_ids = [t["id"] for t in c["running"] + c["parked"] + c["ready"] + c["waiting"]]
    if open_ids:
        raise LedgerError(f"cannot close, tasks still open: {', '.join(open_ids)}")
    for t in c["stuck"]:
        t["status"] = "blocked"
        t["note"] = t["note"] or "dependency did not complete"
    ledger["closed"] = True
    return ledger, "closed\n" + render_status(ledger)


def cmd_adopt(ledger, args):
    """Move another session's open ledger into this session (after /clear or a handoff)."""
    if ledger is not None and not ledger.get("closed"):
        raise LedgerError("this session already has an open ledger; close or abort it first")
    src = ledger_path(args.from_session)
    old = load(src)
    if old is None or old.get("closed"):
        raise LedgerError(f"session {args.from_session} has no open ledger")
    old.setdefault("adopted_from", []).append(args.from_session)
    # Running tasks belonged to the old session's subagents, which this session cannot see.
    for t in old["tasks"]:
        if t["status"] == "running":
            t["status"] = "pending"
            t["note"] = (t["note"] + "; " if t["note"] else "") + "was running in the previous session: check its output, then redispatch or record it"
    src.rename(src.with_name(f"ledger-adopted-{time.time_ns()}.json"))
    return old, f"adopted ledger from {args.from_session}\n" + render_status(old)


def open_ledgers(exclude: str | None = None) -> list[tuple[str, dict]]:
    out = []
    root = runs_dir()
    if not root.is_dir():
        return out
    for path in root.glob("*/ledger.json"):
        session = path.parent.name
        if session == exclude:
            continue
        try:
            led = json.loads(path.read_text())
        except (OSError, json.JSONDecodeError):
            continue
        if not led.get("closed"):
            out.append((session, led))
    out.sort(key=lambda x: x[1].get("updated_at", 0), reverse=True)
    return out


def cmd_list(ledger, args):
    rows = open_ledgers()
    if not rows:
        return None, "no open ledgers"
    lines = []
    for session, led in rows:
        when = time.strftime("%m-%d %H:%M", time.localtime(led.get("updated_at", 0)))
        lines.append(f"{session}  {when}  {led.get('cwd', '?')}\n    {led['goal']}\n    {summary(led)}")
    return None, "\n".join(lines)


def cmd_abort(ledger, args):
    if ledger is None:
        raise LedgerError("no ledger for this session")
    ledger["closed"] = True
    ledger["aborted"] = args.reason
    return ledger, f"aborted: {args.reason}"


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="ledger.py")
    p.add_argument("--session", default=os.environ.get("CLAUDE_CODE_SESSION_ID"))
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("init"); s.add_argument("--goal", required=True); s.set_defaults(fn=cmd_init)
    s = sub.add_parser("add")
    s.add_argument("id"); s.add_argument("--title", required=True); s.add_argument("--deps", action="append", help="repeatable or comma-separated")
    s.add_argument("--acceptance", action="append"); s.add_argument("--verify")
    s.set_defaults(fn=cmd_add)
    s = sub.add_parser("set")
    s.add_argument("id"); s.add_argument("--status", choices=STATUSES)
    s.add_argument("--note"); s.add_argument("--branch"); s.add_argument("--report")
    s.set_defaults(fn=cmd_set)
    s = sub.add_parser("gate")
    s.add_argument("id"); s.add_argument("--question", required=True); s.add_argument("--default", required=True)
    s.add_argument("--why-human", required=True,
                   help="why no experiment or default can settle it: irreversible action or a product/preference call")
    s.set_defaults(fn=cmd_gate)
    s = sub.add_parser("answer", help="record the user's answer to a gate and reopen the task")
    s.add_argument("id"); s.add_argument("--choice", required=True)
    s.add_argument("--status", default="pending", choices=("pending", "running", "done", "dropped"))
    s.set_defaults(fn=cmd_answer)
    s = sub.add_parser("decide")
    s.add_argument("id"); s.add_argument("--question", required=True); s.add_argument("--choice", required=True)
    s.set_defaults(fn=cmd_decide)
    s = sub.add_parser("pause"); s.add_argument("--user-quote", required=True); s.set_defaults(fn=cmd_pause)
    sub.add_parser("resume").set_defaults(fn=cmd_resume)
    sub.add_parser("status").set_defaults(fn=cmd_status)
    sub.add_parser("next").set_defaults(fn=cmd_next)
    sub.add_parser("close").set_defaults(fn=cmd_close)
    s = sub.add_parser("adopt", help="take over another session's open ledger")
    s.add_argument("from_session"); s.set_defaults(fn=cmd_adopt)
    sub.add_parser("list", help="open ledgers across all sessions").set_defaults(fn=cmd_list)
    s = sub.add_parser("abort"); s.add_argument("--reason", required=True); s.set_defaults(fn=cmd_abort)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.cmd == "list":
        print(cmd_list(None, args)[1])
        return 0
    if not args.session:
        print("error: no session id (CLAUDE_CODE_SESSION_ID unset; pass --session)", file=sys.stderr)
        return 2
    path = ledger_path(args.session)
    current = load(path)
    if args.cmd == "init" and current is not None and current.get("closed"):
        path.rename(path.with_name(f"ledger-{current.get('created_at', 0)}-{time.time_ns()}.json"))
        current = None
    try:
        new, msg = args.fn(current, args)
    except LedgerError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    if new is not None:
        save(path, new)
    print(msg)
    return 0


if __name__ == "__main__":
    sys.exit(main())

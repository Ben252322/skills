#!/usr/bin/env python3
"""Claude Code Stop hook for task-orchestrator.

Blocks the main session from ending its turn while its ledger still has
dispatchable work. Sessions without a ledger are never affected. Any
internal error allows the stop, so a broken hook can never wedge a session.
"""

from __future__ import annotations

import json
import shlex
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import ledger as L  # noqa: E402

MAX_IDLE_BLOCKS = 3
LEDGER_CMD = f"python3 {shlex.quote(str(Path(__file__).resolve().with_name('ledger.py')))}"


def decide(ledger: dict | None) -> tuple[bool, str]:
    """Return (block, reason) from the ledger alone."""
    if ledger is None or ledger.get("closed") or ledger.get("paused"):
        return False, ""
    c = L.classify(ledger)
    stale = L.stale_running(ledger)
    if c["running"] and len(stale) == len(c["running"]):
        ids = ", ".join(t["id"] for t in stale)
        hours = L.STALE_RUNNING_SECONDS / 3600
        return True, (
            f"task-orchestrator: task(s) {ids} have been `running` for over {hours:g}h, so they are probably not "
            "backed by a live subagent. For each one: if its subagent or background job finished, verify and "
            "record the result; if it died, redispatch it; if it waits on something outside the run (deploy, "
            "CI, a person), `set <id> --status parked --note \"<what it waits for>\"`. Only if you can name a "
            "live background task for it, `set <id> --status running` to restart the clock."
        )
    if c["running"]:
        return False, "running " + ", ".join(t["id"] for t in c["running"]) + "; a completion notification resumes the run"
    if c["ready"]:
        ids = ", ".join(f"{t['id']} ({t['title']})" for t in c["ready"])
        return True, (
            f"task-orchestrator: the ledger still has ready tasks: {ids}. "
            "Dispatch them to fresh subagents now, following the task-orchestrator skill. "
            "Do NOT ask the user whether to continue; continuing is already authorized. "
            "A choice you can make yourself gets recorded with `decide` and the task proceeds. "
            "Only an irreversible action or a genuine product call goes to `gate ... --why-human ...`; "
            "\"should I continue?\" is never a gate. "
            f"Run `{LEDGER_CMD} status` to see the full board."
        )
    if c["parked"]:
        why = "; ".join(f"{t['id']}: {t['note']}" for t in c["parked"])
        return False, (
            f"parked until something outside the run happens ({why}). "
            "Before stopping, check whether another unit could run now instead of idling: "
            "if the parked task just waits on CI or review, pipeline the wait — add/unblock "
            "the next unit and dispatch it; stop only when nothing else in the ledger is dispatchable."
        )
    if c["waiting"]:
        ids = ", ".join(t["id"] for t in c["waiting"])
        return True, (
            f"task-orchestrator: tasks {ids} are pending but nothing is running and nothing is ready. "
            "The ledger is inconsistent: a task is probably finished but not marked done, or "
            f"its dependencies are wrong. Run `{LEDGER_CMD} status`, reconcile it, and continue."
        )
    return True, (
        "task-orchestrator: no runnable task remains — the open tasks are stuck (their dependencies "
        "ended blocked/failed) or done/dropped. Resolve the blockers and reopen the stuck tasks if the "
        f"run should continue; otherwise run `{LEDGER_CMD} close`, then write the final report: what "
        "landed (with branches/PRs), what was verified and how, every needs-human gate with its "
        "question and default, and every blocked or dropped task with its reason."
    )


def apply_guard(state_path: Path, block: bool, digest: str, board: str) -> tuple[bool, str | None]:
    """Stop blocking after MAX_IDLE_BLOCKS consecutive blocks with an unchanged ledger.

    Also decides whether an allowed stop shows the board: only when it changed since the
    last one shown, so a long wait does not repeat the same line every turn.
    Returns (block, user_message or None).
    """
    try:
        state = json.loads(state_path.read_text())
    except (FileNotFoundError, json.JSONDecodeError):
        state = {}
    message = None
    if not block:
        state.pop("idle_blocks", None)
        state.pop("last_hash", None)
    else:
        idle = state.get("idle_blocks", 0) + 1 if state.get("last_hash") == digest else 1
        state.update(last_hash=digest, idle_blocks=idle)
        if idle > MAX_IDLE_BLOCKS:
            block = False
            state["stalled"] = True
            message = (
                f"task-orchestrator [{board}]: ledger unchanged after {MAX_IDLE_BLOCKS} forced continuations; "
                "letting the session stop. Check the ledger status."
            )
    state_path.parent.mkdir(parents=True, exist_ok=True)
    state_path.write_text(json.dumps(state))
    return block, message


def main() -> int:
    try:
        payload = json.load(sys.stdin)
        session = payload.get("session_id")
        if not session:
            return 0
        path = L.ledger_path(session)
        ledger = L.load(path)
        if ledger is None:
            return 0
        block, reason = decide(ledger)
        board = L.summary(ledger)
        state_path = path.with_name("stop-guard.json")
        block, message = apply_guard(state_path, block, L.progress_hash(ledger), board)
        if block:
            print(json.dumps({"decision": "block", "reason": f"[{board}] {reason}"}))
            return 0
        if message is None and reason:
            line = f"task-orchestrator [{board}]: {reason}"
            state = json.loads(state_path.read_text())
            if state.get("last_shown") != line:
                state["last_shown"] = line
                state_path.write_text(json.dumps(state))
                message = line
        if message:
            print(json.dumps({"systemMessage": message}))
        return 0
    except Exception as e:  # never wedge a session on a hook bug
        print(f"task-orchestrator stop_guard error: {e}", file=sys.stderr)
        return 0


if __name__ == "__main__":
    sys.exit(main())

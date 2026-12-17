#!/usr/bin/env python3
"""SessionStart hook for task-orchestrator.

After compaction or resume, puts this session's open ledger back into context, so the
coordinator does not have to remember to run `status`. On a fresh start or /clear, points
out open ledgers that other sessions left in the same directory, so a continuation can
adopt one. Silent when there is nothing to say; never fails the session.
"""

from __future__ import annotations

import json
import os
import shlex
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import ledger as L  # noqa: E402

LEDGER_CMD = f"python3 {shlex.quote(str(Path(__file__).resolve().with_name('ledger.py')))}"
RECENT_SECONDS = 7 * 86400


def context_for(payload: dict) -> str:
    session = payload.get("session_id")
    if not session:
        return ""
    source = payload.get("source", "")
    own = L.load(L.ledger_path(session))
    if own is not None and not own.get("closed"):
        return (
            "task-orchestrator: this session is the coordinator of an open run. The ledger below is the "
            "source of truth; continue from it following the task-orchestrator skill.\n" + L.render_status(own)
        )
    if source not in ("startup", "clear"):
        return ""
    cwd = os.path.realpath(payload.get("cwd") or os.getcwd())
    now = time.time()
    rows = [
        (s, led) for s, led in L.open_ledgers(exclude=session)
        if led.get("cwd") and os.path.realpath(led["cwd"]) == cwd and now - led.get("updated_at", 0) < RECENT_SECONDS
    ]
    if not rows:
        return ""
    lines = ["task-orchestrator: earlier sessions in this directory left open ledgers:"]
    for s, led in rows[:3]:
        lines.append(f"- {s}: {led['goal']} [{L.summary(led)}]")
    lines.append(
        f"If the user asks to continue that work, take it over with `{LEDGER_CMD} adopt <session>`. "
        "Otherwise ignore this; do not mention it unless the user's request relates to it."
    )
    return "\n".join(lines)


def main() -> int:
    try:
        text = context_for(json.load(sys.stdin))
        if text:
            print(json.dumps({"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": text}}))
    except Exception as e:  # never break session start on a hook bug
        print(f"task-orchestrator session_context error: {e}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())

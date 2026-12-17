#!/usr/bin/env python3
"""Stuck-loop feedback hook (PostToolUse) — ticket C2/T4.

Watches tool results for failures. After K consecutive failures in one
session it injects explicit dissatisfaction context. Two effects:
1. the model is told to stop retrying the same approach;
2. the next router request carries the language the router's user_feedbacks
   signal reads, so feedback_escalation (minimax-m4) fires automatically
   instead of waiting for the human to complain.

State: /tmp/vsr-fails-<session_id> — a single integer, deleted on success.
Output contract: PostToolUse additionalContext (Claude Code hooks).
"""
import json
import os
import sys

K = 3
FAIL_MARKERS = (
    "error:", "failed", "failure", "traceback", "panic:", "exception",
    "exit code 1", "exit code 2", "command failed", "test failed",
    "assertionerror", "segmentation fault", "timeout", "timed out",
)


def is_failure(tool_response) -> bool:
    if isinstance(tool_response, dict):
        code = tool_response.get("exitCode") or tool_response.get("exit_code")
        if isinstance(code, int) and code != 0:
            return True
        text = " ".join(str(tool_response.get(k, "")) for k in ("stdout", "stderr", "output", "error"))
    else:
        text = str(tool_response or "")
    low = text.lower()
    return any(m in low for m in FAIL_MARKERS)


def main():
    try:
        payload = json.load(sys.stdin)
    except Exception:
        return
    session = str(payload.get("session_id") or "unknown")
    state_path = f"/tmp/vsr-fails-{session}"
    try:
        streak = int(open(state_path).read().strip() or "0")
    except Exception:
        streak = 0

    if is_failure(payload.get("tool_response")):
        streak += 1
    else:
        streak = 0
    try:
        with open(state_path, "w") as f:
            f.write(str(streak))
    except OSError:
        pass

    if streak < K:
        return
    # Reset so the escalation fires once per stuck episode, not every tool call.
    try:
        with open(state_path, "w") as f:
            f.write("0")
    except OSError:
        pass
    context = (
        f"The last {streak} tool calls failed. The current approach is wrong — "
        "do NOT retry it again the same way. Stop, reconsider from first "
        "principles, name the actual root cause, and take a materially "
        "different approach. This is wrong, try a better answer."
    )
    print(json.dumps({
        "hookSpecificOutput": {
            "hookEventName": "PostToolUse",
            "additionalContext": context,
        }
    }))


main()

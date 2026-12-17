#!/usr/bin/env python3
"""Claude Code status line for the router stack.

Shows: current model · last router decision + status + age · today's request
count and how many finals landed on Kimi (the quota watch). Reads only the
tail of the replay store so it stays fast on every render.

Claude Code pipes a session JSON on stdin; the first stdout line is the status.
"""
import datetime
import json
import os
import sys
import time

REPLAY = os.path.expanduser("~/vllm-sr-stack/.vllm-sr/router-replay.jsonl")
TAIL_BYTES = 200_000


def tail_lines(path, budget):
    try:
        with open(path, "rb") as f:
            f.seek(0, os.SEEK_END)
            size = f.tell()
            f.seek(max(0, size - budget))
            return f.read().decode("utf-8", "replace").splitlines()
    except OSError:
        return []


def main():
    try:
        session = json.load(sys.stdin)
    except Exception:
        session = {}
    model = (session.get("model") or {}).get("display_name") or "?"

    last = None
    today_req = 0
    kimi_finals = 0
    today = datetime.datetime.now().strftime("%Y-%m-%d")
    for line in tail_lines(REPLAY, TAIL_BYTES):
        try:
            r = json.loads(line)
        except Exception:
            continue
        ts = r.get("timestamp", "")
        if ts.startswith(today):
            today_req += 1
            diag = r.get("route_diagnostics") or {}
            sel = str(diag.get("selected_model", ""))
            if "kimi" in sel or "k31" in sel:
                kimi_finals += 1
        if r.get("decision") or r.get("response_status"):
            last = r

    parts = [f"⚡ {model}"]
    if kimi_finals > 3:  # quota tripwire: routine traffic should never touch Kimi
        parts.append(f"⚠KIMI×{kimi_finals}")
    if last:
        decision = last.get("decision") or str((last.get("route_diagnostics") or {}).get("selected_model") or "—")
        status = last.get("response_status") or "?"
        age = ""
        ts = last.get("timestamp", "")
        try:
            t0 = datetime.datetime.fromisoformat(ts.replace("Z", "+00:00"))
            delta = int(time.time() - t0.timestamp())
            if 0 <= delta < 86400:
                age = f" {delta}s ago"
        except Exception:
            pass
        parts.append(f"{decision} {status}{age}")
    parts.append(f"today {today_req} req · kimi {kimi_finals}")
    print(" · ".join(parts))


main()

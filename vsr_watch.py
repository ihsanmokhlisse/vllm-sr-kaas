#!/usr/bin/env python3
"""Live router traffic view: one line per request and per looper run.

Usage: vsr-watch   (tails the router log)
"""
import json
import sys

for line in sys.stdin:
    try:
        r = json.loads(line)
    except Exception:
        continue
    ts = r.get("ts", "")[11:23]
    m = r.get("msg", "")
    if m == "access":
        if r.get("path") in ("/v1/models",):
            continue  # health polling is noise
        print(ts, "HTTP", r.get("response_code"), r.get("method"), r.get("path"),
              str(r.get("duration_ms")) + "ms", flush=True)
    elif m == "looper_execution_started":
        print(ts, "LOOPER start   ", r.get("decision"), r.get("algorithm"), flush=True)
    elif m == "looper_execution_completed":
        print(ts, "LOOPER complete", r.get("decision"),
              "models:", ",".join(r.get("models_used", [])), flush=True)
    elif m == "looper_execution_failed":
        print(ts, "LOOPER FAILED  ", r.get("decision"), str(r.get("error", ""))[:160], flush=True)
    elif m.startswith("[ModelSelection]"):
        print(ts, m, flush=True)
    elif m == "fusion_panel_partial":
        print(ts, "panel partial:", r.get("responses"), "ok /", r.get("failures"), "failed", flush=True)

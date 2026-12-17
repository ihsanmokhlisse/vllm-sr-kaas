#!/bin/bash
# vsr-review: the improvement ritual, codified (C4/E10).
# Builds a change report from the replay store + tickets, gets Kimi's verdict
# (curl UA — Kimi's edge blocks bot agents), records it in docs/reviews/.
set -eu
cd "$HOME/vllm-sr-stack"
set -a && source .env && set +a
OUT="docs/reviews/$(date +%Y%m%d-%H%M%S).md"
mkdir -p docs/reviews

python3 -I - <<'EOF'
import json, collections, datetime
decisions = collections.Counter(); finals = collections.Counter(); failures = collections.Counter()
durations = collections.defaultdict(list); memory = collections.Counter()
today = datetime.datetime.now().strftime("%Y-%m-%d")
with open(".vllm-sr/router-replay.jsonl", encoding="utf-8", errors="replace") as f:
    for line in f:
        try: r = json.loads(line)
        except Exception: continue
        if not r.get("timestamp", "").startswith(today): continue
        d = r.get("decision") or "(direct)"
        decisions[d] += 1
        rd = r.get("route_diagnostics") or {}
        sel = rd.get("selected_model")
        if sel: finals[sel] += 1
        if r.get("lifecycle_state") == "failed":
            failures[(d, r.get("terminal_reason"))] += 1
        if r.get("duration_ms"):
            durations[d].append(r["duration_ms"])
        memory[str(rd.get("memory_status") or "n/a")] += 1

def avg(v): return int(sum(v) / len(v)) if v else 0

report = ["# Daily review request", "", f"Date: {today}", "",
          "## Routing mix", f"decisions: {dict(decisions.most_common())}",
          f"final models: {dict(finals.most_common())}", "",
          "## Lane latency (avg ms)", json.dumps({k: avg(v) for k, v in durations.items()}, indent=0),
          "",
          "## Memory", f"statuses: {dict(memory.most_common())}", "",
          "## Failures", f"{dict(failures.most_common()) or 'none'}", "",
          "## Open tickets", open("TICKETS.md").read()[:6000], "",
          "## Question",
          "Review the routing mix, latencies, memory usage, failures and open tickets. ",
          "Which ticket should be worked next, and is any current config value ",
          "demonstrably wrong? Answer: NEXT=<ticket>, WRONG=<config or none>, ",
          "one paragraph of reasoning."]
open("/tmp/vsr_review_req.md", "w").write("\n".join(report))
print("report built")
EOF

python3 -I -c "
import json
body = json.dumps({
    'model': 'k3.1-pro', 'temperature': 1, 'max_completion_tokens': 3000,
    'messages': [
        {'role': 'system', 'content': 'You are a senior infrastructure reviewer. Be terse and exact.'},
        {'role': 'user', 'content': open('/tmp/vsr_review_req.md').read()},
    ]})
open('/tmp/vsr_review_req.json', 'w').write(body)
"
curl -s -m 300 -X POST "https://api.kimi.ai/coding/v1/chat/completions" \
    -H "Authorization: Bearer $VLLM_SR_KIMI_KEY" -H "Content-Type: application/json" \
    --data @/tmp/vsr_review_req.json > /tmp/vsr_review_resp.json
python3 -I - <<EOF
import json
d = json.load(open('/tmp/vsr_review_resp.json'))
content = d['choices'][0]['message'].get('content', '')
with open("$OUT", 'w') as f:
    f.write(open('/tmp/vsr_review_req.md').read())
    f.write('\n\n---\n\n# Kimi verdict\n\n' + content + '\n')
print('verdict written to $OUT')
print()
print(content[:1200])
EOF

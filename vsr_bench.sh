#!/bin/bash
# vsr-bench: golden-question benchmarks per lane with trend.
# Quick suite by default; --full adds the slow lanes (committee, workflow).
set -u
STACK="$HOME/vllm-sr-stack"
KEY=$(cat "$STACK/.router-key")
R="http://127.0.0.1:8899"
FULL="${1:-}"
PASS=0; TOTAL=0
declare -a RESULTS

check() { # name, prompt, expect_in_answer, expect_decision, max_tokens
    local name="$1" prompt="$2" expect="$3" decision="$4" maxtok="${5:-64}"
    TOTAL=$((TOTAL + 1))
    local before after code answer replay_decision ok=1
    before=$(wc -l < "$STACK/.vllm-sr/router-replay.jsonl" 2>/dev/null || echo 0)
    code=$(curl -s -m 300 -o "/tmp/vsr_bench_$name.json" -w "%{http_code}" -X POST "$R/v1/chat/completions" \
        -H "Content-Type: application/json" -H "Authorization: Bearer $KEY" \
        -d "{\"model\":\"vllm-sr/auto\",\"max_tokens\":$maxtok,\"messages\":[{\"role\":\"user\",\"content\":\"$prompt\"}]}")
    answer=$(python3 -I -c "import json;d=json.load(open('/tmp/vsr_bench_$name.json'));print((d.get('choices') or [{}])[0].get('message',{}).get('content',''))" 2>/dev/null | tr 'A-Z' 'a-z')
    after=$(wc -l < "$STACK/.vllm-sr/router-replay.jsonl")
    replay_decision=$(tail -n +$((before + 1)) "$STACK/.vllm-sr/router-replay.jsonl" | python3 -I -c "import sys,json;print(next((json.loads(l).get('decision') or '(floor)' for l in sys.stdin if l.strip()),'?'))" 2>/dev/null)
    [ "$code" = "200" ] || ok=0
    [ -n "$expect" ] && ! grep -qi "$expect" <<<"$answer" && ok=0
    [ -n "$decision" ] && [ "$replay_decision" != "$decision" ] && ok=0
    [ $ok -eq 1 ] && PASS=$((PASS + 1))
    RESULTS+=("$(printf '%-16s %s (decision: %s, code: %s)' "$name" "$([ $ok -eq 1 ] && echo PASS || echo FAIL)" "$replay_decision" "$code")")
}

check floor_geo     "what is the capital of France?"                     "paris"  ""                 32
check strong_math   "what is 2+2?"                                       "4"      "strong_default"   16
check cheap_hello   "hello"                                              ""       "cheap_chat"       16
if [ "$FULL" = "--full" ]; then
    check committee "/committee is qdrant a good default vector store?"  "qdrant" "consiglieri_committee" 512
    check deepsearch "deep research: latest stable Rust version"          "rust"   "research_workflow"    1024
fi

for line in "${RESULTS[@]}"; do echo "$line"; done
SCORE=$(( PASS * 100 / TOTAL ))
echo "score: $PASS/$TOTAL = ${SCORE}%"
echo "{\"ts\":\"$(date -u '+%FT%T')\",\"suite\":\"${FULL:-quick}\",\"pass\":$PASS,\"total\":$TOTAL,\"score\":$SCORE}" \
    >> "$STACK/.vllm-sr/bench-history.jsonl"

STACK_DIR="$HOME/vllm-sr-stack" python3 -I - <<'EOF'
import json, os
stack = os.environ["STACK_DIR"]
hist = []
try:
    for line in open(os.path.join(stack, ".vllm-sr", "bench-history.jsonl")):
        try: hist.append(json.loads(line))
        except Exception: pass
except OSError:
    pass
quick = [h for h in hist if h.get("suite") == "quick"]
if len(quick) >= 2:
    prev, last = quick[-2]["score"], quick[-1]["score"]
    mean = sum(h["score"] for h in quick[-7:]) / len(quick[-7:])
    arrow = "↑" if last > prev else ("↓" if last < prev else "→")
    print(f"trend (quick): last {last}% {arrow} prev {prev}% · 7-run mean {mean:.0f}%")
else:
    print("trend: first run — baseline recorded")
EOF

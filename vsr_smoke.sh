#!/bin/bash
# vsr-smoke: repeatable regression suite (Kimi review gate R3).
# Fast by default (~30s, zero paid tokens); --full adds committee + swarm.
set -u
STACK="$HOME/vllm-sr-stack"
KEY=$(cat "$STACK/.router-key")
R="http://127.0.0.1:8899"
F="http://127.0.0.1:8898"
B="http://127.0.0.1:9998"
FULL="${1:-}"
PASS=0; TOTAL=0
declare -a RESULTS

ok_case()   { PASS=$((PASS + 1)); TOTAL=$((TOTAL + 1)); RESULTS+=("$(printf '%-34s PASS  %s' "$1" "$2")"); }
fail_case() { TOTAL=$((TOTAL + 1)); RESULTS+=("$(printf '%-34s FAIL  %s' "$1" "$2")"); }

# 1. Shim unit guards (R2 [DONE] truncation guard, T7 think extraction, merge)
unit_out=$(VSR_STACK="$STACK" python3 -I - <<'EOF'
import sys, os; sys.path.insert(0, os.path.join(os.environ["VSR_STACK"]))
import minimax_shim as m
import json, urllib.request
# R2: terminal finish_reason -> [DONE]; truncated -> no [DONE]
ok = b'data: {"choices":[{"finish_reason":"stop","delta":{}}]}\n\n'
assert m.ensure_done(ok, "text/event-stream").endswith(b"data: [DONE]\n\n")
assert b"[DONE]" not in m.ensure_done(b'data: {"choices":[{"delta":{}}]}\n\n', "text/event-stream")
# T7: think tags extracted
out = json.loads(m.extract_think_tags(b'{"choices":[{"message":{"content":"<think>x</think>4"}}]}', "application/json"))
assert out["choices"][0]["message"]["content"] == "4"
# Bridge: consecutive user messages merged, roles alternate
captured = {}
class Resp:
    def __enter__(self): return self
    def __exit__(self, *a): return False
    def read(self): return b'{"id":"x","model":"MiniMax-M3.1-Flash","content":[{"type":"text","text":"done"}],"stop_reason":"end_turn","usage":{}}'
def fake(req, **kw):
    captured.update(json.loads(req.data)); return Resp()
m.urllib.request.urlopen = fake
body = json.dumps({"model":"MiniMax-M3.1-Flash","messages":[{"role":"user","content":"a"},{"role":"user","content":"b"}]}).encode()
m.bridge_chat(body, {"Authorization":"Bearer x"})
assert captured["messages"][0]["content"] == "a\n\nb", captured["messages"]
print("ok")
EOF
)
[ "$unit_out" = "ok" ] && ok_case "unit: shims" "DONE guard, think tags, merge" || fail_case "unit: shims" "$unit_out"

# 2. Auth gate: placeholder token must be rejected on :8899, accepted via :8898
code_nokey=$(curl -s -o /dev/null -m 10 -w "%{http_code}" -X POST "$R/v1/chat/completions" \
    -H "Content-Type: application/json" -H "Authorization: Bearer local-router" \
    -d '{"model":"vllm-sr/auto","max_tokens":4,"messages":[{"role":"user","content":"hi"}]}')
[ "$code_nokey" = "401" ] && ok_case "auth: placeholder rejected" "HTTP 401" || fail_case "auth: placeholder rejected" "got HTTP $code_nokey"

# 3. Shim health (200 = plan live; 503 = plan window exhausted, shim alive)
code_h=$(curl -s -o /dev/null -m 20 -w "%{http_code}" "$B/health")
if [ "$code_h" = "200" ]; then ok_case "minimax: plan live" "HTTP 200"
elif [ "$code_h" = "503" ]; then ok_case "minimax: shim alive, plan 5h-window out" "HTTP 503"
else fail_case "minimax: shim health" "got HTTP $code_h"; fi

# 4. SSE tail: must end with message_delta(end_turn) + message_stop, no error event
sse=$(curl -s -N -m 90 -X POST "$F/v1/messages?beta=true" -H "Content-Type: application/json" \
    -H "Authorization: Bearer local-router" -H "anthropic-version: 2023-06-01" \
    -d '{"model":"vllm-sr/auto","max_tokens":24,"stream":true,"context_management":{"edits":[{"type":"clear_tool_uses_20250919","trigger":{"type":"input_tokens","value":100000},"keep":{"type":"tool_uses","value":1}}]},"messages":[{"role":"user","content":"hello"}]}')
if grep -q "event: message_stop" <<<"$sse" && ! grep -q "event: error" <<<"$sse" && grep -q "context_management" "$STACK/.vllm-sr/front-drops.json"; then
    ok_case "claude-shape: context_management + SSE" "ends message_stop, drop counted"
else
    fail_case "claude-shape: context_management + SSE" "$(tail -c 160 <<<"$sse")"
fi

# 5. Every route lane (non-streaming)
check_lane() { # name, prompt, expect_decision
    local name="$1" prompt="$2" expect="$3"
    local before code after dec
    before=$(wc -l < "$STACK/.vllm-sr/router-replay.jsonl")
    code=$(curl -s -o /dev/null -m 180 -w "%{http_code}" -X POST "$F/v1/chat/completions" \
        -H "Content-Type: application/json" -H "Authorization: Bearer local-router" \
        -d "{\"model\":\"vllm-sr/auto\",\"max_tokens\":16,\"messages\":[{\"role\":\"user\",\"content\":\"$prompt\"}]}")
    after=$(wc -l < "$STACK/.vllm-sr/router-replay.jsonl")
    dec=$(tail -n +$((before + 1)) "$STACK/.vllm-sr/router-replay.jsonl" | python3 -I -c "import sys,json;print(next((json.loads(l).get('decision') or '(floor)' for l in sys.stdin if l.strip()),'?'))" 2>/dev/null)
    if [ "$code" = "200" ] && { [ "$expect" = "(floor)" ] || [ "$dec" = "$expect" ]; }; then
        ok_case "lane: $name" "HTTP 200 ($dec)"
    else
        fail_case "lane: $name" "HTTP $code (decision: $dec)"
    fi
}

check_lane "floor"           "what is the capital of France?"  "(floor)"
check_lane "cheap_chat"      "hello"                           "cheap_chat"
check_lane "strong_default"  "what is 2+2?"                    "strong_default"

if [ "$FULL" = "--full" ]; then
    check_lane "committee"   "/committee is Qdrant a good default?" "consiglieri_committee"
    check_lane "deep-search" "/deep-search latest stable Rust version" "research_workflow"
fi

for line in "${RESULTS[@]}"; do echo "$line"; done
echo "smoke: $PASS/$TOTAL passed"
[ "$PASS" -eq "$TOTAL" ]

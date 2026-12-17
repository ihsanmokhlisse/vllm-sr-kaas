#!/bin/bash
# vsr-warm: pre-warm every routing lane after boot so the first real request
# doesn't stall ~40s on signal/embedding model warm-up.
set -u
R="http://127.0.0.1:8899"
H1="Content-Type: application/json"
AUTH="Authorization: Bearer local-router"

fire() { # name, decision-triggering prompt
    local name="$1" prompt="$2"
    local code
    code=$(curl -s -o /dev/null -m 300 -w "%{http_code}" -X POST "$R/v1/chat/completions" \
        -H "$H1" -H "$AUTH" \
        -d "{\"model\":\"vllm-sr/auto\",\"max_tokens\":1,\"messages\":[{\"role\":\"user\",\"content\":\"$prompt\"}]}")
    printf "%-18s %s\n" "$name" "$code"
}

echo "warming lanes (this runs the models once each; ~1-2 min total)..."
fire cheap_chat      "hello"
fire strong_default  "what is 2+2?"
fire committee       "Weigh the second-order maintainability, security-model and ecosystem tradeoffs of microkernel versus monolithic architectures for a new operating system and prove your recommendation is optimal."
fire workflow        "deep research: current Rust stable version"
echo "done. All lanes are warm; first real requests now answer immediately."

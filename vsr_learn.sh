#!/bin/bash
# vsr-learn: the router feeds its knowledge store what it learns.
# Distills new replay records into knowledge notes via the router itself
# (flat-rate lane), then stores the notes through the router's memory path
# (embedded by the stack's own encoder). Cursor-tracked: only new records.
set -u
STACK="$HOME/vllm-sr-stack"
STATE="$STACK/.vllm-sr/learn-cursor"
REPLAY="$STACK/.vllm-sr/router-replay.jsonl"
KEY_FILE="$STACK/.router-key"
[ -f "$REPLAY" ] || { echo "no replay store yet"; exit 0; }
KEY=$(cat "$KEY_FILE")
LAST=0; [ -f "$STATE" ] && LAST=$(cat "$STATE")
TOTAL=$(wc -l < "$REPLAY" | tr -d ' ')
[ "$TOTAL" -le "$LAST" ] && { echo "nothing new (at $LAST of $TOTAL)"; exit 0; }

BATCH=$(tail -n +$((LAST + 1)) "$REPLAY" | head -n 200)
# Batch goes via a 0600 temp file (replay lines can exceed ARG_MAX / env limits).
BATCH_FILE=$(mktemp "${TMPDIR:-/tmp}/vsr-learn.XXXXXX")
chmod 600 "$BATCH_FILE"
printf '%s\n' "$BATCH" > "$BATCH_FILE"
trap 'rm -f "$BATCH_FILE"' EXIT

NOTES=$(VSR_BATCH_FILE="$BATCH_FILE" VSR_KEY="$KEY" python3 -I - <<'PYEOF'
import json, os, sys, urllib.request, collections
try:
    with open(os.environ["VSR_BATCH_FILE"], encoding="utf-8", errors="replace") as f:
        batch = f.read()
except OSError:
    sys.exit(1)
rows = []
for line in batch.splitlines():
    try: rows.append(json.loads(line))
    except Exception: pass
if not rows:
    sys.exit(0)
wins = collections.Counter(); fails = collections.Counter()
for r in rows:
    d = r.get("decision") or "(floor)"
    if r.get("lifecycle_state") == "failed":
        fails[(d, r.get("terminal_reason"))] += 1
    else:
        wins[d] += 1
summary = {
    "window": f"{len(rows)} requests",
    "successful_by_lane": dict(wins.most_common()),
    "failures": {f"{d}/{t}": n for (d, t), n in fails.most_common()},
}
prompt = (
    "Distill operating knowledge from this router telemetry window into at most 8 short, "
    "durable notes for future routing/ops decisions. Rules: only patterns supported by the data; "
    "each note one line starting '- '; include lane names and counts; skip one-off noise; "
    "note failures with their terminal reasons and the likely avoidance.\n\n"
    + json.dumps(summary)
)
# deepseek-flash: flat-rate, no 5-hour limit, and enough budget that thinking
# never eats the whole completion (512 on M4 yielded empty text).
body = json.dumps({"model": "deepseek-flash", "max_tokens": 1024,
                   "messages": [{"role": "user", "content": prompt}]}).encode()
req = urllib.request.Request("http://127.0.0.1:8899/v1/chat/completions", data=body,
    headers={"Content-Type": "application/json", "Authorization": "Bearer " + os.environ["VSR_KEY"]})
try:
    with urllib.request.urlopen(req, timeout=240) as r:
        d = json.load(r)
    print(d["choices"][0]["message"].get("content", ""))
except Exception as e:
    sys.stderr.write(f"distill failed: {type(e).__name__}\n")
PYEOF
)

if [ -z "${NOTES// }" ]; then
    echo "distillation produced nothing; cursor NOT advanced (will retry next run)"
    exit 1
fi

STORED=0
while IFS= read -r note; do
    case "$note" in
        -?|\-\ ?*)
            payload=$(python3 -I -c "import json,sys; print(json.dumps({'model':'deepseek-flash','max_tokens':16,'messages':[{'role':'user','content':'Remember this learned operations note (kb-learned): ' + sys.argv[1]}]}))" "${note#- }")
            code=$(curl -s -o /dev/null -m 60 -w "%{http_code}" -X POST "http://127.0.0.1:8899/v1/chat/completions" \
                -H "Content-Type: application/json" -H "Authorization: Bearer $KEY" -H "X-Authz-User-Id: owner" -d "$payload")
            [ "$code" = "200" ] && STORED=$((STORED + 1))
            ;;
    esac
done <<< "$NOTES"

echo "$TOTAL" > "$STATE"
echo "$(date '+%F %T') distilled $((TOTAL - LAST)) records -> $STORED notes stored" >> "$STACK/.vllm-sr/learn-history.log"
echo "learn run: $((TOTAL - LAST)) records distilled, $STORED notes stored into memory (kb-learned)"

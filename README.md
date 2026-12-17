# Consiglieri Stack — vLLM Semantic Router

A decision layer in front of your LLM providers. Every tool talks to **one**
OpenAI/Anthropic-compatible endpoint (`:8899`); the router classifies each
request and sends it to the right model — or the right *committee* of models.

## Economics (why the config is shaped this way)

| Tier | Models | Cost | Used for |
|---|---|---|---|
| 0 fast | `kimi-for-coding-highspeed`, `minimax-m31-flash` | flat plan ≈ $0 | chat, bulk research workers |
| 1 strong | `minimax-m3` (default), `kimi-for-coding`, `minimax-m4`, `k31-pro` | flat plan ≈ $0 | daily coding, general work |
| 2 overflow | `minimax-m4-payg` ($0.80/$3.10), `kimi-k31-pro-payg` ($2/$10) | PAYG | only when plans throttle (429) |
| 3 premium | `openai-flagship`, `openai-codex` | enterprise $ | very complex + committee-failure escalation |

Quota rules baked in: highspeed variants burn ~2× quota (latency lanes only),
`k3.1-pro` requires thinking (never `use_reasoning: false`), MiniMax thinking
is always-on and M4 defaults to `max` effort (pinned down per decision),
MiniMax M3 cannot tune thinking (never gets an effort key). `k3`/`k3-256k`
are excluded — they retire 2026-12-18.

## The three collaboration patterns

### 1. Consiglieri committee — `algorithm: fusion` (priority 400)
For the hardest judgment problems (architecture, ambiguous debugging, design
trade-offs). All-MiniMax panel — `minimax-m4` + `minimax-m31-flash` +
`minimax-m3` — opines in parallel; a chairman (`minimax-m4`) synthesizes.
**No Kimi in this lane**: routine traffic must never touch the Kimi quota
(every committee call used to burn two Kimi panel calls at Claude-Code-scale
contexts). `grounding.policy: weight` scores each opinion's faithfulness so a
correct lone dissenter survives (never use `filter` — the project's own bench
shows it deletes exactly that dissenter). Quorum: 2 of 3; below quorum it
falls back to `kimi-for-coding` alone — the only Kimi spend here, paid only
when two MiniMax lanes are down at once.

### 2. ReMoM — `algorithm: remom` (priority 390)
Two-round recursive panel for complex technical prompts: a 3-model round,
then a 2-model round that reads the first round's answers, then synthesis
(`minimax-m4`). Same all-MiniMax panel as the committee. Staged draft →
critique → verdict, cheaper than the full committee.

### 3. Micro-agent workflow — `algorithm: workflows` (priority 380)
The deep-research shape: `minimax-m31-flash` plans and decomposes
(`max_completion_tokens: 4096` — M4 as planner answered prose instead of the
JSON plan; Flash produces it reliably), `minimax-m31-flash-search` +
`minimax-m4-search` workers execute sub-tasks in ≤8 bounded steps. No Kimi:
the dynamic planner is re-invoked every step with the growing state, and that
repeated call is what silently burned the Kimi quota. Trigger: prompts
containing the literal phrase "deep research" / "deep search" (a loose bm25
rule used to match ordinary messages and push routine chat in here).

### Escalation & self-correction
- `user_feedbacks` signal reads dissatisfaction from the conversation;
  "this is wrong / still failing" escalates automatically.
- If the committee's answer gets a wrong-answer flag, `very_complex_premium`
  (priority 300 + feedback condition) pays for enterprise OpenAI.
- 2% of overflow traffic is shadowed against `openai-flagship`
  (`router_replay`), so the dashboard quantifies savings and quality deltas
  without affecting users.

## Using it from tools

**Claude Code (Anthropic protocol):**
```bash
export ANTHROPIC_BASE_URL=http://127.0.0.1:8899
export ANTHROPIC_AUTH_TOKEN=any            # listener has no api_keys yet; set one before exposing
export ANTHROPIC_MODEL=minimax-m3          # or vllm-sr/auto to let the router decide
```
Or use the first-class integration: `vllm-sr connect` (points supported
agent harnesses at the gateway for you).

**OpenAI-protocol tools (Codex, Cursor, scripts):**
```bash
export OPENAI_BASE_URL=http://127.0.0.1:8899/v1
export OPENAI_API_KEY=any
```
Model names are the config names (`minimax-m3`, `k31-pro`, …); the routing
decisions above still apply by signal, or pin a model explicitly.

## Triggering it from Claude Code

- **`claude-router`** — a Claude Code session whose traffic the router decides
  (`~/.claude/router-settings.json`: `ANTHROPIC_BASE_URL=http://127.0.0.1:8899`,
  `ANTHROPIC_MODEL=vllm-sr/auto`; Haiku-tier→`minimax-m31-flash`,
  Sonnet-tier→`minimax-m3`, Opus-tier→`minimax-m4`).
- **`vsr-up` / `vsr-down` / `vsr-status`** — stack lifecycle (aliases in `~/.zshrc`;
  `vsr-up` exports `DOCKER_HOST` at the podman socket first).
- **vSR plugin** (installed: `vsr@vllm-sr`) — harness-level routing *inside*
  Claude Code: the `router` app picks a model+effort per subagent and per turn,
  `escalate` bumps on pushback, `guard`/`redact`/`shield`/`check` are the
  guardrail hooks. Run `/vsr:setup` in a session, then `/vsr` to open it.

## Parallel agents

The router is built for concurrency — run as many Claude Code instances as you
like against `:8899` (separate terminals, tmux panes, or worktrees):

```bash
claude-router          # pane 1
claude-router          # pane 2 … each is an independent session
```

Each pane's requests are classified and routed independently; the backend
`reliability.lb_policy: least_request` load-balances across replicas, and when
a plan throttles, only that lane sheds to overflow — other agents keep their
tier. Inside one session, Claude Code subagents also route independently: the
vSR plugin's `router` app gives each subagent its own model+effort, and each
subagent's API calls hit the router like any client. Committee decisions
(fusion/ReMoM/micro-agent) already fan out `max_concurrent: 3` per request —
quota, not the router, is your real concurrency budget.

## Where MCP and skills live (router vs harness)

The routing hot path does **not** run MCP tool loops — tools execute in the
agent harness (Claude Code), which then sends the *next* request through the
router. The dashboard ships an MCP client manager, but that serves the
dashboard console, not request routing. So:

- **MCP servers** stay configured in Claude Code (`~/.claude.json`,
  project `.mcp.json`) — every agent gets them regardless of which model the
  router picks, because the harness owns the tool loop.
- **Skills the router "inherits" per route** are expressed as router-native
  mechanisms, not MCP: per-decision `system_prompt` plugins (persona/rules per
  lane), `context` plugins (memory/RAG injection per lane), guardrail plugins
  (redact/guard rules per lane), and **entrypoints as skills** — expose
  `vllm-sr/auto`, plus more `model_names` entrypoints bound to recipes
  (e.g. `vllm-sr/research` → a recipe whose only decision is
  `research_workflow`). An agent or CI job picks the entrypoint like a model
  name; the router applies that recipe's decisions, plugins and panels.
- The division of labor: **Claude Code skills/MCP = what the agent can do;
  router recipes = which model(s) and guardrails serve each request.** The vSR
  plugin bridges the two for subagent model choice; it does not move tools.

## Run it

```bash
# one-time
curl -fsSL https://vllm-sr.ai/install.sh | bash -s -- --channel stable

# every session
cd ~/vllm-sr-stack
set -a; source .env; set +a        # keys (chmod 600; fill OPENAI + PAYG keys)
vllm-sr serve                       # router on :8899, dashboard on :8700
```

Verify plan model access before serving:
```bash
curl -s -H "Authorization: Bearer $VLLM_SR_KIMI_KEY"    https://api.kimi.ai/coding/v1/models | jq '.data[].id'
curl -s -H "Authorization: Bearer $VLLM_SR_MINIMAX_KEY" https://api.minimax.io/v1/models     | jq '.data[].id'
curl -s -H "Authorization: Bearer $VLLM_SR_OPENAI_KEY"  https://api.openai.com/v1/models     | jq '.data[].id'
```

## Watch it

- **Status line (inside Claude Code)** — `claude-router` sessions show a live
  footer: `⚡ vllm-sr/auto · strong_default 200 3s ago · today 41 req · kimi 0`.
  The `kimi` counter is the quota watch: it increments only when a final
  answer lands on a Kimi model. (`vsr_statusline.py`, wired as `statusLine`
  in `~/.claude/router-settings.json`.)
- **`claude-router-live`** — tmux split: Claude Code on top, the live
  `vsr-watch` router feed in a bottom pane, one window, no second terminal.
- **`vsr-watch`** — the same live feed standalone, for a spare terminal.
- Dashboard: `http://127.0.0.1:8700` (SSH-tunnel it on remote hosts).
- Metrics: `:9190/metrics`; windowed metrics are on (5m/1h).
- Every request carries an `x-vsr-trace` header and a Router Replay record
  (decision, model, reasoning state, panel opinions for fusion). The replay
  store (`~/vllm-sr-stack/.vllm-sr/router-replay.jsonl`) is the ONLY place
  the real failure reason survives — the router deliberately rewrites every
  400 body to the generic `invalid inference request`, so always check
  `terminal_reason` there first.
- Alert on: reasoning-output collapse per model, routing-mix drift,
  premium-tier token share > 25%, cache hit rate. See the Prometheus rule
  examples in the repo (`deploy/helm/semantic-router/templates/prometheus-rule.yaml`).

## Tuning cadence

1. Week 1: defaults + replay shadows only. Read traces.
2. Week 2: promote/demote tiers from shadow data; tune effort pins.
3. Ongoing: `evaluation:` benchmarks per config change; the `tag:` field
  (currently `consiglieri-2026.12.11`) versions every policy — bump it on
  each change so dashboards attribute metrics to an exact policy.

## The MiniMax shim (temporary, upstream issue #8631)

MiniMax returns `"service_tier": "standard"` in Chat responses; the Router's
closed response-codec enum rejects it (502 `invalid_upstream_json`). Until
upstream fixes it, all MiniMax endpoints in `config.yaml` go through
`minimax_shim.py` (`127.0.0.1:9998`), a transparent normalizer. Duties, each
learned from a live failure (2026-12-13):

1. Strip `service_tier` from responses (plain JSON and SSE).
2. Force `Accept-Encoding: identity` upstream — urllib does not decompress
   gzip, and a gzipped body reached the router unlabelled; the fusion judge
   failed to parse it (`invalid character '\x1f'`).
3. Append `data: [DONE]` to chat SSE streams — MiniMax closes with a
   `finish_reason` chunk and no `[DONE]`; the router read that as truncation
   and emitted an error event after the content (Claude Code: "Server error
   mid-response").
4. Rewrite `/v1/messages` → `/anthropic/v1/messages` for the search models.
   Note the router's anthropic-compatible hops append `/messages` (no `/v1`),
   so the search endpoints are configured as `…:9998/anthropic/v1`.
5. **`/bridge/*chat/completions`** — the chat→messages search bridge that
   gives the deep-research workflow live web search (see PATTERN 3).

`vsr-up` starts it automatically. When #8631 lands, point the endpoints back
at `https://api.minimax.io/v1` and delete the shim.

## The Claude front shim (`claude_front_shim.py`, `127.0.0.1:8898`)

Sits between Claude Code and the router. Claude Code ≥2.1.346 sends
`context_management` edits; the router's neutral→chat translation
hard-rejects that field and it is **not** in the `allow_lossy_translation`
allowlist, so every Claude Code request that carried it died with
`looper_request_unsupported` (400) before reaching a model — 21/21 workflow
attempts. The shim deletes the key from `/v1/messages` bodies and streams
responses through (chunked, first token visible immediately). The allowlist
carries every field the build supports opting into: `tools.defer_loading`,
`tool_result.is_error`, `reasoning.signature`, `reasoning_budget_tokens`,
`content.file`, `messages[].role`, `store`. `~/.claude/router-settings.json`
points Claude Code at 8898; `vsr-up` starts the shim.

Hard architectural fact this encodes: **the looper (fusion / remom /
workflows) builds its internal hops as chat-completions calls**, so a request
carrying an Anthropic server tool (`web_search_20250305`) can never enter a
looper decision. Live search therefore lives on the messages-surface models
(`minimax-m4-search`, `minimax-m31-flash-search`) via direct routing, and the
workflow workers run on their plan-side reasoning. A chat→messages bridge in
the shim (inject `web_search`, translate back) is the documented future
upgrade.

## Boot-validated quirks (learned 2026-12-11, each cost a boot cycle)

- `observability` lives under `global.services` in v0.5, not top-level.
- Reasoning families are a closed registry (`config/catalog/resources/reasoning-families.yaml`):
  `kimi-k3` (low/high/max, always-on), `minimax-m3.1-flash` (low…max, adaptive —
  also the right family for M4), `gpt` (most permissive). No M4 family yet.
- `minimax-m3` has NO family: its `thinking_mode` can't ride the OpenAI
  transport, and M3 can't tune thinking anyway.
- `kimi-for-coding-highspeed` (K2.7) has forced thinking — never
  `use_reasoning: false`; `effort: low` is its cheapest legal mode.
- Fusion `quorum_fallback_target` must sit outside the panel.
- Empty `conditions: []` is invalid — catch-alls are expressed as trailing
  modelRefs in the default lanes (failover order), with `providers.defaults.model`
  as the floor.

### 3. Research-augmented workflow — `algorithm: workflows` (priority 410)
The full deep-search machine: type `/deep-search` (or "deep research") in
any session and the router fires the swarm. `minimax-m31-flash` plans and
decomposes the topic (deterministic: `temperature: 0.2`, 8192 budget), then
up to 6 parallel workers per round × up to 12 steps — tens of agents in
total — research their slices with **live web search**: the workflow's
internal calls are chat-completions, which can't carry Anthropic server
tools, so the shim's `/bridge` translates each worker call to MiniMax's
Anthropic surface, injects the server-side `web_search`, and translates the
cited answer back (two-call pattern: search round → fresh tool-free answer
round; MiniMax's `pause_turn` continuation is undocumented and rejected
every block shape, so the bridge never continues a paused turn). Synthesis
lands on `minimax-m4-bridge`, which can verify the workers' citations live.
Above the committee in priority: explicit intent beats inferred difficulty.
All flat-rate MiniMax — a deep search never touches the Kimi quota.

## Validated live (2026-12-14)

- **Quality floor raised:** Claude Code's sonnet slot → `minimax-m4` (was
  m3); `strong_default` leads minimax-m4 @ medium → m31-flash → m3. The
  replay mix showed m3 answering 93% of finals before the change.
- **Memory live:** built-in `Vela-1.0-Encoder-307M-Embedding` (cpu) + Qdrant
  (own container, gRPC 6334) backend; listener trusts identity headers from
  localhost/podman nets; front shim asserts `X-Authz-User-Id`. Round-trip
  verified: preference stored turn 1, recalled in a fresh conversation
  (`mem: used injected`). Note: `vectorstore` is not a valid memory backend
  (milvus/qdrant/valkey only); valkey needs the search module Redis lacks.
- **Deep search live:** `/deep-search` → planner → swarm workers with live
  web search via the shim bridge → synthesis, 9 iterations, zero bridge
  errors, sources in the answer.
- **Stuck-loop escalation:** PostToolUse hook injects dissatisfaction after
  3 consecutive tool failures → the router's feedback_escalation (m4) fires
  without the user complaining.
- **Improvement ritual:** `vsr-review` (daily report → Kimi verdict →
  docs/reviews/), `vsr-warm` (pre-warms lanes; kills the 40s first-request
  stall).
- **`claude -p` end-to-end:** "ALL SYSTEMS OK", exit 0.

## Files

- `config.yaml` — the whole policy (models, tiers, patterns, cache, signals,
  memory, identity). chmod 600 (holds no keys, but keep it owner-only).
- `minimax_shim.py` — MiniMax normalizer on :9998 (service_tier strip,
  identity encoding, `[DONE]` guard, /anthropic rewrite, search bridge).
- `claude_front_shim.py` — Claude Code normalizer on :8898 (strips
  context_management, injects identity, streams SSE).
- `vsr_watch.py` / `vsr_statusline.py` / `vsr_warm.sh` / `vsr_review.sh` /
  `vsr_failhook.py` / `claude_router_live.sh` — visibility and rituals.
- `TICKETS.md` — the tracked work; the router's learning material.
- `.env` — provider keys, owner-only. Never commit.
- `minimax_shim.py` — response normalizer until #8631 is fixed.
- Keys sourced from `~/.claude/minimax-settings.json` and
  `~/.claude/kimi-settings.json` (2026-12-11); rotate there → re-extract here.

## Open-source platform quickstart (KaaS, v0.1)

Read `docs/PRODUCT.md` first — it is the canonical product outline and the
anti-drift anchor. See `TICKETS.md` for the roadmap and `LICENSE` for terms
(Apache-2.0).

```bash
vsr-up        # starts router (:8899), MiniMax shim (:9998), front shim (:8898), admin (:8897)
vsr-warm      # pre-warms the lanes (kills the ~40s first-request stall)
vsr-admin     # platform console (:8897): backends, learning, drop counters, bench trend
vsr-smoke     # regression suite (7/7 quick; --full adds committee + swarm)
vsr-bench     # golden-question quality score + trend (↑/↓)
vsr-learn     # distill new replay telemetry into memory (kb-learned)
vsr-secrets   # secret scan — must print 0 findings before any commit
vsr-backup    # owner-only backup of config + scripts + Qdrant + replay
vsr-review    # daily replay/latency/memory report -> Kimi verdict -> docs/reviews/
```

### Lossy-translation degradation table (gate R1)

The router translates Anthropic Messages into internal chat-completions for
looper hops and non-chat backends. These fields are intentionally accepted
as losses so agent requests are not rejected; every front-shim drop is
counted in `.vllm-sr/front-drops.json` (payload-free) and shown in `vsr-admin`:

| Field | Effect of loss | Where |
|---|---|---|
| `context_management` | client-requested context edits are ignored; long sessions rely on compaction | front shim (`/v1/messages` only) |
| `tools.defer_loading` | deferred tool definitions are sent in full | router |
| `tool_result.is_error` | error flag omitted; error text is preserved in the tool result | router |
| `reasoning.signature` | thinking signatures not replayed to chat backends | router |
| `reasoning_budget_tokens` | chat surface uses provider effort / default budget | router |
| `content.file` | files by reference are not forwarded to chat backends | router |
| `messages[].role` | special roles normalized to user/assistant/system/tool | router |
| `store` | provider-side storage flag not applied | router |

### Prometheus alert rules

`prometheus/alerts.yml` holds the alert definitions (`KimiQuotaBurn`,
`RouteFailureSpike`, `LooperFailure`, `RouteLatencyRegression`). The CLI
mounts its own generated `prometheus.yaml` read-only; to load the rules into
Prometheus, mount `prometheus/alerts.yml` into the Prometheus container and
add `- /etc/prometheus/alerts.yml` under `rule_files:`. The same tripwires
are evaluated live by `vsr-admin` and `vsr_statusline.py` out of the box.

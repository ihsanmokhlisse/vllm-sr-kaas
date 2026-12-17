# KaaS Platform — Product Outline & Concept (canonical, v0.1)

**Status:** living anchor document. When a design conversation drifts, this file wins. Changes to direction are made HERE first, then in config.

## 1. What we are building

A **Knowledge-as-a-Service platform** on top of vLLM Semantic Router: a
centralized system that gives any client (Claude Code, Codex, openCode, and
later the product frontend) premium-quality answers from **lower-cost
models**, by combining:

1. **The brain/hands formula** — K3.1 holds the lead seats (president,
   architect, planner); flat-rate MiniMax executes at scale.
2. **Specialized domain RAGs** — per-domain knowledge collections injected
   into the requests that need them.
3. **A skills registry** — decisions as skills: trigger by request type →
   model chain + persona + knowledge.
4. **A learning pipeline** — every request teaches the system; distilled
   learning feeds back into the knowledge stores.
5. **Measured quality** — benchmarks and trend metrics that tell us whether
   quality is going up or down, with numbers, not vibes.

**Distribution:** community open-source (Apache-2.0), a reference
distribution others clone and adapt.

## 2. Principles (do not deviate)

- **P1. Flat-rate first.** Routine traffic never touches metered quotas
  (Kimi/OpenAI). Kimi appears only in lead seats and explicit escalation.
- **P2. Lead/worker hierarchy.** Small, expensive calls decide; large, cheap
  calls execute. The direction quality lives in the small calls.
- **P3. Knowledge beats re-reasoning.** If a fact is in the knowledge store,
  inject it — never pay a model to rediscover it.
- **P4. Cheap model + knowledge > big model without.** Domain tasks route to
  the cheapest model whose knowledge coverage suffices; escalate on
  evidence of failure, not on vibes.
- **P5. Fail in the open.** Errors are typed, visible (`vsr-watch`,
  status line), and ticketed. Never silent, never a wrong 200.
- **P6. Everything measured.** A change ships with an acceptance test and a
  bench expectation. The bench trend is the product's pulse.
- **P7. Secrets never leave the machine.** Keys in `.env`/secret stores only;
  the public repo carries sanitized examples. (Release gate R4.)

## 3. Architecture (current)

```
clients ──► claude_front_shim :8898 ──► router :8899 (vLLM-SR)
              (context_management strip,           │
               identity, SSE streaming)             ├─ decisions (skills):
                                                   │   floor: m4@medium
                                                   │   strong_default: m4→k2.8→flash→m3
                                                   │   hard_coding: k31-pro→m4→m3
                                                   │   consiglieri_committee:
                                                   │     researchers (bridge, live search)
                                                   │     → reports → chairman k31-pro
                                                   │   research_workflow (/deep-search):
                                                   │     architect k31-pro → swarm (bridge)
                                                   │   premium: k31-pro max→m4 max→openai
                                                   │
              minimax_shim :9998 ──────────────────┤
              (service_tier strip, [DONE] guard,    ├─ minimax_shim → MiniMax
               honest health, search bridge)        │      (flat plan)
                                                   ├─ → Kimi (plan, lead seats)
                                                   ├─ → OpenAI (opportunistic)
                                                   │
              knowledge & learning ────────────────┤
                Qdrant (memory, kb-* later remote)  │
                replay store → vsr-review → config  │
                vsr-learn: replay → distill →       │
                  memory (knowledge feeding itself) │
```

## 4. Skills registry (how a "skill" is defined)

A skill = one decision stanza:

```
trigger:   signals (domain labels, keywords, complexity, feedback)
knowledge: context plugin → RAG source (kb-<domain>) [phase 2+]
persona:   system_prompt contract
chain:     modelRefs (lead → fallbacks, efforts)
contract:  output shape (report schema for committees, JSON for planners)
```

Existing skills: `strong_default`, `cheap_chat`, `hard_coding`,
`feedback_escalation`, `consiglieri_committee` (/committee),
`remom_on_demand` (/remom), `research_workflow` (/deep-search),
`very_complex_premium`.

## 5. Knowledge layer (phases)

- **Now (local):** Qdrant container for memory; knowledge registry
  `knowledge.yaml` (stack-owned) describes backends; the admin UI manages
  it; ingestion via `vsr-ingest`.
- **Later (remote):** RAG servers move to a dedicated host. The registry
  records remote endpoints; decisions point at them. Nothing else changes —
  that is why the registry is a separate file, not router config.
- **Collections:** `memory` (turns, auto), `kb-<domain>` (curated),
  `kb-learned` (distilled by the pipeline).

## 6. Learning pipeline (complete loop)

1. **Capture** — every request lands in the replay store (decision, models,
   outcome, latency) and eligible turns in memory (Qdrant).
2. **Feed** — `vsr-learn` periodically distills new replay records into
   knowledge notes (what worked, what failed, fixes discovered) and stores
   them back through the router's own memory path (embedded by the stack's
   own encoder) → future requests recall them.
3. **Review** — `vsr-review` aggregates daily metrics → Kimi verdict →
   ticket/config changes → `vsr-apply`.
4. **Measure** — `vsr-bench` runs golden evals per lane; results append to
   bench history; trend (↑/↓) is reported in the admin UI and status line.

## 7. Metrics & benchmarks (quality up or down?)

Tracked per lane and per run: success rate, avg latency, avg tokens,
decision accuracy on golden questions, workflow source-presence rate,
memory recall hit rate, Kimi share (must be ~0 on routine traffic), and the
bench composite score with day-over-day and 7-day trend. Alerts: Kimi
tripwire (status line ⚠), failure-rate jumps, latency regressions.

## 8. Roadmap

- **v0.1** (now): formula live, /deep-search, /committee, memory, review
  loop, bench v1, admin UI v1, pilot domain (stack self-knowledge).
- **v0.2**: domain-skill template + `vsr-ingest` generalized; hybrid search;
  golden evals per domain.
- **v0.3**: remote RAG server; MCP-backed live knowledge; public repo
  release (R4 gate) + upstream contributions (#8631, T2 4xx failover).

## 9. Non-goals (do not build)

- No client-side knowledge (knowledge stays centralized).
- No per-request fine-tuning / weight updates — learning is knowledge-level
  and config-level, not gradient-level.
- No "uncensored/no-limits" mode (declined by design; guardrails stay).
- No support for bypassing provider plan terms.

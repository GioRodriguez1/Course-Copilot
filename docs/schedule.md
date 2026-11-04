# Project Schedule

## Team

| Name | NetID |
|---|---|
| Giovanny Rodriguez | grodriguez34 |
| Yuthika Goel | ygoel3 |

## Timeline

| Milestone | Tasks | Owner | Target date |
|---|---|---|---|
| `docs/custom-agent.md` committed and signed off by a TA | T8 | all | 2026-11-04 |
| `wrap_untrusted` and `resolve_inside` implemented with tests (early, since every agent needs them) | T4 | grodriguez34 | 2026-11-06 |
| Harness resolves upstreams in topological order, rejects cycles and treats missing optional upstreams as no output, with tests | T3 | ygoel3 | 2026-11-07 |
| `SecretStore` encrypts the PAT in the `credentials` table; private repos without a token give a clear error; tests | T4 | grodriguez34 | 2026-11-09 |
| Upstream staleness propagates through chains, `on_upstream_update` re-runs fire and cache hits still work, with tests | T3 | ygoel3 | 2026-11-09 |
| PAT entry and replace UI in the frontend | T4 | grodriguez34 | 2026-11-10 |
| `run_tool_loop` enforces the allowlist and step budget and writes a `ToolCall` row for every call, with `FakeLlm(tool_turns=...)` tests | T5 | grodriguez34 | 2026-11-10 |
| Quiz agent parses free text into scope, count and format, resolves scope from upstream output and item metadata, and returns verified `qa_item`s with honest shortfall disclosure, with tests | T6 | ygoel3 | 2026-11-11 |
| Repo Progress agent reports grounded per-assignment status through the tool loop, using Deadline agent output | T5 | grodriguez34 | 2026-11-12 |
| Quiz page: free-text input, taking flow, scoring, review of wrong answers with source excerpts | T6 | ygoel3 | 2026-11-13 |
| Quiz attempts saved to `quiz_attempts` / `quiz_attempt_questions` with per-question correctness and topic | T6 | ygoel3 | 2026-11-13 |
| Assignment Tracker page with cards, expandable tool-call trace and a check-now button | T5 | grodriguez34 | 2026-11-13 |
| Custom agent registered from `backend/app/agents/` with grounded output and tests | T8 | ygoel3 | 2026-11-14 |
| MCP server over stdio with `list_deadlines`, `get_agent_output`, `request_quiz` and the output resource, plus an in-process test | T7 | grodriguez34 | 2026-11-14 |
| Custom agent UI surface (dedicated page) | T8 | ygoel3 | 2026-11-15 |
| Hijacked-model containment tests (bad tools, path escape, call spiral, marker breakout); MCP Inspector check by hand | T4, T5, T7 | grodriguez34 | 2026-11-15 |
| Full-stack check in mock mode with a test plug-in agent that has upstream dependencies; fix integration bugs | T3, T8 | all | 2026-11-16 |
| Individual document `docs/ygoel3.md` | T9 | ygoel3 | 2026-11-16 |
| Individual document `docs/grodriguez34.md` | T9 | grodriguez34 | 2026-11-16 |

## Check-ins

| Date | What we will review |
|---|---|
| 2026-11-07 | Security helpers and upstream ordering merged; confirm the quiz and repo agents can start on them; move dates that have slipped |
| 2026-11-11 | Tool loop, SecretStore and Quiz agent status; review open MRs; update this document |
| 2026-11-14 | Pages and MCP server status; what is left before the 2026-11-17 deadline; plan the final integration pass |

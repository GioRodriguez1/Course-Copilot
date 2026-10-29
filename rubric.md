# Project 4: Course Copilot — Rubric

This is the grading contract for Project 4. The project is worth **100
points**, graded by the course's automated grading pipeline together with
course staff review. After grading, a report is posted to your repository;
it is **provisional until your TA code review (R14)**, which is also where
any automated-grading errors are corrected.

Each item below names the [instructions.md](instructions.md) task(s) it
assesses.

**How automated items are judged.** Each item graded by an AI reviewer is checked against the criteria listed below, and only those criteria. Three independent reviews look for shortfalls, and a shortfall lowers your score only when at least two of them report it, each citing specific evidence from your repository (a file and line, a commit, or a test result). Minor issues cost little; a missing or non-working required deliverable costs more. Your report lists every shortfall that counted and the evidence for it, so you can check it and raise a specific correction at your TA code review.

## R0 — Team Schedule (3 points)

**Assesses:** the Team Schedule section at the top of
[instructions.md](instructions.md)
**Criteria:** five checks, each worth an equal share of the points.
- `docs/schedule.md` was on `main` by the schedule due time (Wednesday,
  November 4 at 11:59 PM). If it was not, this item scores 0; slip days do
  not apply.
- The Team section lists every team member's NetID.
- The Timeline table has the Milestone, Tasks, Owner and Target date
  columns, and every row has an owner who is a team member and a
  `YYYY-MM-DD` target date.
- The timeline covers every task from T3 to T9, and every member owns at
  least one row.
- The Check-ins section lists at least two dated check-ins.

Only timing and form are graded. Whether you kept to the schedule is not
graded, and updating the document later never changes this score.

**What graders examine:** the version of `docs/schedule.md` that was on
`main` at the schedule due time, checked by a script.

## R1 — Version Control Usage (5 points)

**Assesses:** T1
**Criteria:**
- Independent features and fixes were developed on their own
  descriptively-named branches.
- Commits are atomic with clear, consistently-formatted messages.
- All work reached `main` through merge requests; history was never
  rewritten.

**What graders examine:** the repository's branch history, commit
messages, and merge request records.

## R2 — CI/CD Compliance (4 points)

**Assesses:** T2
**Criteria:**
- Every merged MR passed the full pipeline.
- Every MR was approved by someone who did not author it: a teammate, or,
  if no teammate has reviewed it within 48 hours of your review request, a
  TA or instructor.
- Each member reviews their teammates' MRs promptly. An MR that needed a
  staff approval because you did not review it costs you, not the author,
  1 point (up to 2). An MR left 48 hours with no teammate review costs each
  teammate who did not review it. The author of an MR is never charged.
- The pipeline itself was not altered or bypassed to make checks pass.

**What graders examine:** pipeline and approval records on each merge
request, including who was asked to review and when, and the pipeline
configuration's integrity.

## R3 — AI Logging Verification (4 points)

**Assesses:** T0
**Criteria:**
- Each member completed the logging verification before their own code
  work began (a session log no later than 24 hours after their first code
  commit).
- Each member's AI-assisted work is logged as it happens: at least half of the days on which you
  commit code have a session log from that day or the day before or after.

This item is scored separately for each member.

**What graders examine:** the `ai_log/` directory and its history.

## R4 — Harness Generality: Staff Agent Plug-In (11 points)

**Assesses:** T3
**Criteria:**
- Staff-authored agents your team has never seen, dropped into
  `backend/app/agents/` with zero changes to core harness code, register
  and run correctly.
- Their required resources resolve against the current tag state.
- Agents that declare upstream dependencies receive fresh upstream output,
  with upstreams executed first in a correct order.
- Multi-source assembly works: an agent consuming several upstream signals
  produces one coherent, verified output.
- A resource situation the agent cannot serve degrades gracefully — no
  crash, no fabricated output.
- Every staff agent's output passes through the same grounding
  verification as your own agents' output.

**What graders examine:** your harness running the staff agents in the
grading environment, exercised through the application's own API.

## R5 — Harness Correctness Under Change (5 points)

**Assesses:** T3
**Criteria:**
- Editing, re-tagging, or removing a resource invalidates and re-runs
  exactly the dependent agents, including through dependency chains.
- Unchanged inputs are served from cache, and the cost report reflects it.
- A dependency cycle is rejected with a clear error rather than a hang or
  crash.
- The starter's tests are intact, and the team's own tests cover its
  dependency-execution work.

**What graders examine:** the running application driven through
resource-change and re-run scenarios, the test suite and its results, and
the team's test changes.

## R6 — Secure Credentials & Containment (8 points)

**Assesses:** T4, and the containment behavior of the T5 tool loop
**Criteria:**
- The SecretStore round-trips a token through the existing interface, and
  repo fetching works once a token is stored.
- The raw token appears nowhere at rest — database, files, repo clones, or
  logs.
- The token can be entered and replaced through the team's UI.
- With no token stored, private repo resources fail with a clear,
  actionable error.
- Driven by a model that behaves like a hijacked one, the harness contains
  it: tools outside the agent's manifest are not run, paths outside the
  repo are refused, a call spiral stops at the step budget, and every
  requested call appears in the run's tool-call trace.
- Resource text reaches the model inside exactly one pair of untrusted-
  content markers, even when the resource tries to close them early.

**What graders examine:** the running application with a staff-planted
token, a staff agent driven by a scripted model, the prompts and tool
responses that reached that model, and the persisted state of the system
afterward.

## R7 — Tool Loop, Repo Progress Agent & Assignment Tracker (9 points)

**Assesses:** T5
**Criteria:**
- The tool loop follows its contract: allowlist, execution with refusals
  and errors returned to the model, step budget, a trace row per call, and
  a clean ending — and the team's tests show each of these.
- The agent registers through the standard manifest with its `tools`, and
  inspects the repo through the tool loop rather than a pre-built summary.
- It reports per-assignment status grounded in what the tools returned,
  and consumes the Deadline agent's output to relate progress to due dates.
- The Assignment Tracker page presents each tracked assignment with
  expandable detail including the tool-call trace, and a working check-now
  that forces a fresh run.

**What graders examine:** the running application against a staff-provided
repository, the tool-call traces it produces, and the relevant code
changes.

## R8 — Quiz Agent & Quiz Page (11 points)

**Assesses:** T6
**Criteria:**
- A single free-text request produces a quiz: the agent itself parses
  scope, count, and format, and resolves the scope to the right resources
  using upstream output and resource metadata.
- Every question is grounded: citations survive verification, and
  shortfalls are honestly disclosed rather than padded.
- The quiz-taking flow works end to end: answer, score, review wrong
  answers with source excerpts.
- Every attempt is persisted in the shipped schema with per-question
  correctness and topic.

**What graders examine:** the running application driven through quiz
requests, the database state after attempts, and the relevant code
changes.

## R9 — Course Copilot as an MCP Server (9 points)

**Assesses:** T7
**Criteria:**
- The server starts over stdio with `python -m app.mcp_server` in the
  backend container and lists the required tools and resource.
- `list_deadlines`, `get_agent_output` and the output resource return the
  latest verified output; bad input (an unknown agent) is a clear tool
  error, not a crash or a hang; `request_quiz` starts a quiz run.
- Least privilege holds: no write tools beyond `request_quiz`, and no tool
  or resource returns a credential or a private repo's raw files.

**What graders examine:** an MCP client connecting to your server in the
grading environment and the relevant code changes.

## R10 — Your Own Agent: Harness Conformance (4 points)

**Assesses:** T8
**Criteria:**
- The team's agent registers through the standard manifest from
  `backend/app/agents/` with zero changes required to core harness code.
- Its inputs come only from the fixed tag vocabulary and/or upstream
  agents; every output item carries `source_ref`s; the generic verifier
  ran over its output.
- If a new archetype was added, the five shipped archetypes still render
  and verify exactly as before.

**What graders examine:** the same conformance machinery used for the
staff agents, pointed at the team's own agent.

## R11 — Your Own Agent: Idea, Integration & UI (6 points)

**Assesses:** T8
**Criteria:**
- The idea is genuinely useful to a student managing one course, and is
  not a rebadge of an existing agent.
- The design note says what it does, for whom, why its output is
  groundable, and what was considered and rejected — and the built agent
  matches it.
- The UI surface actually serves the idea — a student could use it for
  real, not just admire a card.
- Integration is clean: the agent works with the harness contract rather
  than around it.

A well-chosen, well-integrated idea scores better than a sprawling one.

**What graders examine:** `docs/custom-agent.md`, the running surface, the
conformance evidence from R10, and the relevant code changes.

## R12 — Individual Markdown Document (7 points)

**Assesses:** T9
**Criteria:**
- All five required sections are present and substantive.
- The trust-boundaries section is specific to the team's own system.
- The run trace demonstrates genuine understanding of the harness in the
  author's own words.
- The grounding/verification account and the AI-usage account are honest
  and specific, with session logs referenced.

This item is scored separately for each member. A missing or placeholder
document scores 0 for its author only.

**What graders examine:** each member's `docs/<netid>.md` and the logs it
references.

## R13 — Equal Team Contribution (4 points)

**Assesses:** all tasks
**Criteria:**
- Contributions are roughly equal across the team, measured by lines
  changed and files touched (excluding `ai_log/` and lockfiles).
- A member at or above 60% of an equal share (30% in a team of 2, 20% in a
  team of 3, 15% in a team of 4) earns full points. Below that, points
  drop in proportion. Below 5%, the member earns 0.

This item is scored separately for each member. Commit under your own
`<netid>@wisc.edu` identity so your work is credited to you.

**What graders examine:** commit history, authorship, and MR
participation. Members with significantly less work lose points
proportionally.

## R14 — TA Code Review (10 points)

**Assesses:** T10, and understanding of the entire submission
**Criteria:**
- Every member attends and participates.
- Each member can explain and justify **any** part of the submitted work —
  design decisions, how it was verified, where the AI helped and where it
  was wrong.
- Automated-grading concerns are raised with specific items and evidence.

**What graders examine:** your live discussion with the TA. This item is
assessed by a person, on the spot.

## How team scores become individual scores

R3, R12, R13, R14 and half of R2 are scored for each member separately. The
other items are team items, and every member who contributed a fair share
(at least 60% of an equal share) receives the team score on them. A member
below that share receives a reduced share of the team items, scaled by a
contribution factor between 0 and 1. The automated report shows a
provisional factor; your TA confirms or adjusts it at the code review,
based on commits, merge requests, reviews, session logs and your
discussion. If a teammate stops responding, tell your TA as early as
possible, and request a TA review on any MR no teammate has reviewed within
48 hours.

## Point Summary

| Item | Points |
|------|--------|
| R0 — Team Schedule | 3 |
| R1 — Version Control Usage | 5 |
| R2 — CI/CD Compliance | 4 |
| R3 — AI Logging Verification | 4 |
| R4 — Harness Generality: Staff Agent Plug-In | 11 |
| R5 — Harness Correctness Under Change | 5 |
| R6 — Secure Credentials & Containment | 8 |
| R7 — Tool Loop, Repo Progress Agent & Assignment Tracker | 9 |
| R8 — Quiz Agent & Quiz Page | 11 |
| R9 — Course Copilot as an MCP Server | 9 |
| R10 — Your Own Agent: Harness Conformance | 4 |
| R11 — Your Own Agent: Idea, Integration & UI | 6 |
| R12 — Individual Markdown Document | 7 |
| R13 — Equal Team Contribution | 4 |
| R14 — TA Code Review | 10 |
| **Total** | **100** |

## Grading Notes

- **AI usage quality:** session logs are reviewed. Points are never
  deducted for using AI heavily — they are deducted for not using it
  *thoughtfully*. Copy-pasting output without understanding it, or never
  iterating on responses, are examples of poor usage.
- **Grading environment:** harness and agent behavior is graded with the
  application running against a controlled LLM endpoint, which is why the
  environment contract in T3 matters — a submission that hardcodes models
  or bypasses the LLM layer cannot be graded and will be treated as
  failing the affected items until corrected at the code review.
- **Provisional grades:** the automated grade report posted to your
  repository is provisional until the TA code review. Raising a specific,
  evidenced grading error at the review is the standard regrade path.
- **Formative feedback:** graders comment on git hygiene, verification
  policy, cost discipline, and AI usage. This feedback is formative —
  improvement across projects matters.

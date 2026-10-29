# Project 4: Course Copilot — Instructions

## Overview

This is a team-based project (teams of 2 students). Your team will extend **Course
Copilot**, a local multi-agent study assistant that turns a student's own
course resources — notes, the public schedule/syllabus pages, GitLab repos —
into grounded, always-current views: what's due, what's been covered,
on-demand quizzes, and whether a project repo is on track.

The pedagogical center of gravity is **not** any single agent. It is the
**harness**: the orchestration layer that resolves which resources an agent
needs, executes agents in dependency order, verifies that every output is
genuinely grounded in what it cites, and assembles results into the UI —
all through a declarative manifest contract. The starter ships a working
harness proven only on the simplest case (two agents with no dependencies);
your team extends it until an agent you have never seen can be dropped into
`backend/app/agents/` and just work. Course staff will do exactly that when
grading.

You will also build the harness's **tool loop** and a GitLab Repo Progress
agent that uses it to inspect a repository, a free-text Quiz agent, an
**MCP server** that lets any MCP client use Course Copilot, and one agent + UI surface of your team's own
invention. Along the way you will secure the system against its own
inputs: credentials stay encrypted, resource text is marked as untrusted
data, and the tool loop contains a model that has been talked into doing
the wrong thing.

Course Copilot is a **local** web app. It runs on your machine with Docker
Compose and is never deployed.

How your work is graded is defined in [rubric.md](rubric.md). Read it
alongside this document: the tasks below say *what to do*; the rubric says
*how it's assessed*.

## Do This First: Team Schedule (due Wednesday, November 4)

Before your team writes any code, agree on a schedule and commit it as
`docs/schedule.md`. It says what will be done, who is responsible for each
part, and by what date.

- **Due:** **Wednesday, November 4 at 11:59 PM**, one week after this
  project is released. By then the document must be on `main`, merged
  through an approved merge request like any other change (T1, T2). Open
  that merge request early, because a teammate has to approve it.
- **No late credit:** slip days do not apply to the schedule. If it is not
  on `main` by the due time, R0 scores 0.
- **What is graded:** only that the document is there on time and has the
  form below (R0 in [rubric.md](rubric.md)). Whether you keep to the
  schedule is not graded. Plans change, so update the document when yours
  does. The version on `main` at the due time is the one that is graded, and
  later edits never change that score.

`docs/schedule.md` has three sections, with these headings and these table
columns:

```markdown
# Project Schedule

## Team

| Name | NetID |
|---|---|
| Ada Lovelace | alovelace |
| Alan Turing | aturing |

## Timeline

| Milestone | Tasks | Owner | Target date |
|---|---|---|---|
| Harness resolves upstream dependencies in order | T3 | alovelace | 2026-01-18 |
| Encrypted credential store with tests | T4 | aturing | 2026-01-18 |
| `docs/custom-agent.md` signed off | T8 | all | 2026-01-21 |
| Quiz agent returns grounded questions | T6 | aturing | 2026-01-25 |
| ... | ... | ... | ... |

## Check-ins

| Date | What we will review |
|---|---|
| 2026-01-23 | Progress against the timeline; move dates that have slipped |
| 2026-01-30 | Progress against the timeline; what is left before the deadline |
```

The names, milestones and dates above are only an example. What each section
must contain:

1. **Team** lists every team member's name and NetID.
2. **Timeline** is a table with the four columns shown: Milestone, Tasks,
   Owner, Target date.
   - **Milestone:** one row per milestone. A milestone is a piece of work
     small enough that you can tell when it is finished.
   - **Tasks:** the task number or numbers the milestone belongs to. Every
     task from T3 to T9 must appear in at least one row. A task can be split
     over several rows, and one row can name several tasks.
   - **Owner:** the NetID of the member responsible for getting the
     milestone done; others can still help. For shared work, list several
     NetIDs or write `all`. Every member must own at least one row.
   - **Target date:** the date you plan to finish the milestone, written
     `YYYY-MM-DD`.
3. **Check-ins** lists at least two dates on which the team will compare its
   progress with the timeline and update this document.

## Getting Started

1. Follow [README.md](README.md): copy `.env.template` to `.env`, set up
   your Google sign-in as in Lecture 15 (or start in keyless mock mode), and bring up the stack
   with Docker Compose.
2. Read [docs/harness.md](docs/harness.md) **before writing any agent** —
   it is the reference for the manifest contract, the output archetypes,
   the run lifecycle, and the marked extension points.
3. Add a resource (the course schedule URL is a good first one), watch the
   crawler discover linked resources, and press **run** on the dashboard
   cards so you've seen a verified, cited agent run end to end before
   changing anything. Search the backend for `STUDENT WORK` to see every
   stub you own.

## Required Reading

> **["Building Effective Agents"](https://www.anthropic.com/engineering/building-effective-agents)** — *Anthropic*
>
> The single most useful piece of writing on when to use workflows versus
> agents, and on the orchestrator–workers pattern this project's harness
> embodies. Its central warning — add autonomy only where the task needs
> it, and keep every step verifiable — is the design stance Course Copilot
> takes. Your DAG of agents is a *workflow*; the tool loop you build in T5
> is where the system becomes an *agent*.

> **["The lethal trifecta for AI agents"](https://simonwillison.net/2025/Jun/16/the-lethal-trifecta/)** — *Simon Willison*
>
> One page. An agent that has private data, reads untrusted content, and
> can send data out can be turned against its user. Course Copilot has all
> three: your PAT and private repos, crawled pages and repo files, and an
> MCP server other tools read from. T4, T5 and T7 are how you limit that.

## Tasks

### T0 — Verify AI Session Logging

Before starting any development work, every team member must verify that
Claude Code session logging is working in this repository:

1. Open a Claude Code session in the project directory.
2. Have a brief interaction (e.g., ask it to explain a file or how a system
   works).
3. Confirm a new log file was created and committed in `ai_log/` — the
   logging hook does this automatically.
4. Push your branch and confirm the log file appears on the remote.

Complete this before any other task. Your AI usage throughout the project
is part of your grade, and unlogged sessions cannot be credited.

### T1 — Team Git Workflow

**Goal:** all work is tracked in Git using professional team practice, for
the entire project.

| Requirement | Description |
|----------|-------------|
| Identity | Every member commits under one consistent identity: set `git config user.email <your-netid>@wisc.edu` in this repository before your first commit. Work is attributed to you by commit email — commits under stray personal emails may not be credited. |
| Branching | Each independent feature or fix lives on its own branch. Branch names are descriptive (e.g., `feature/quiz-agent`, `fix/upstream-staleness`). |
| Commits | Commits are atomic (one logical change per commit) with clear, descriptive messages in a consistent format (e.g., imperative mood: "Add topological ordering to upstream resolution"). |
| Merges | Branches are merged back to `main` via merge requests — never direct pushes. |
| No force pushes | History on `main` is never rewritten. |

### T2 — Keep the CI Pipeline Green

**Goal:** every merge request passes the existing CI/CD pipeline before
merging. Do not bypass or modify the pipeline to make it pass artificially.

The pipeline (defined in `.gitlab-ci.yml`) runs on every merge request:

| Check | Command | Requirement |
|-------|---------|-------------|
| Python style | `ruff check backend/ tests/ mock_llm/` and `ruff format --check` | No style or lint errors. Run `ruff format` locally before pushing. |
| Frontend types | `tsc --noEmit` | No TypeScript type errors. |
| Backend tests | `pytest tests/ -q` | The whole suite passes — the starter's tests and the ones you add. Starter tests must not be deleted or weakened. |
| Secret detection | GitLab built-in scan | No secrets or credentials committed — including your Google sign-in file and any GitLab PAT. |

**Merge request approval:** every MR must be reviewed and approved by a
teammate who did **not** author the code. Authors may not approve their own
MR.

Creating an MR does not ask anyone to review it. A **review request** is a
separate step, and it is the MR author's job:

1. When you create an MR, add a specific teammate in the MR's **Reviewers**
   field (on the creation form, or in the right sidebar of an existing MR).
   GitLab notifies them and records the time of the request.
2. That teammate then has 48 hours from the request to review the MR:
   approve it, or comment with the changes they want.
3. If no teammate has reviewed it within those 48 hours, add a TA by name
   in the same **Reviewers** field. Any TA can approve, not only your own,
   so you can add one TA or several. A TA approval then counts, and the
   missed review is charged to the teammate you asked (see R2 in
   [rubric.md](rubric.md)).

If you never request a review, the 48 hours are counted from when the MR
was created, and the missed review is charged to every teammate who did not
review it. Check your team's open MRs regularly even without a notification.

### T3 — Extend the Harness: Upstream Dependencies

**Goal:** the starter's orchestrator only handles agents with no upstream
dependencies. Extend it so agents that declare `optional_upstream_agents`
work — including agents your team has never seen.

| Requirement | Description |
|-------------|-------------|
| Upstream resolution | An agent that declares upstream agents receives their verified output in its context. If an upstream's output is missing or stale, the upstream runs first. |
| Execution order | Execution across a dependency graph happens in a correct topological order, however deep the chain. |
| Cycle rejection | A dependency cycle is detected and rejected with a clear error — never a hang, a crash, or an infinite loop. |
| Upstream update propagation | An agent with `trigger: "on_upstream_update"` re-runs when an agent it depends on produces new output. |
| Optionality | A declared upstream that is not installed resolves to no output — it is not an error. |
| Caching still works | Your extension participates in the existing fingerprint/staleness mechanism: a run consuming upstream output is stale when that upstream's output changes, and cached runs are still served when nothing changed. |
| Tests | Extend the starter's test suite (`tests/`, using its FakeLlm and fixture patterns) to cover your dependency work — ordering, cycle rejection, and staleness through a chain. |

The starter marks where this work goes — search for `STUDENT WORK` in
`backend/app/core/orchestrator.py`, and read `docs/harness.md` §4.

**The plug-in property is the point.** Registering a new agent must never
require editing core harness code. At grading time, staff-authored agents
your team has never seen are copied into `backend/app/agents/` and run
against your harness exactly as-is. As a worked example of the contract
they follow, here is the manifest of one such agent — a syllabus policy
Q&A agent — in full:

```python
MANIFEST = AgentManifest(
    agent_id="syllabus_policy_qa",
    display_name="Syllabus Policy Q&A",
    description="Answers course policy questions from the syllabus, citing the passage that answers each.",
    required_resource_tags=["syllabus"],
    optional_upstream_agents=[],
    output_archetype="text_block",
    trigger="on_demand",
    cacheable=True,
    dashboard_widget=False,
)
```

Other staff agents declare upstream dependencies on the shipped agents and
required tags from the fixed vocabulary — nothing more exotic than what
your own agents (T5–T8) already need. Do not change the fixed tag
vocabulary, the manifest contract, the five shipped archetypes' behavior,
or the LLM environment contract (`LLM_BASE_URL`/`LLM_MODEL`) — staff
agents and the grading environment depend on all four. The same goes for
the signatures of `run_tool_loop`, `resolve_inside`, `repo_tools` and
`wrap_untrusted`, the `ToolCall` table, and `GET /api/runs/{run_id}/tool-calls`:
a staff agent calls them at grading time.

### T4 — Secure Credentials and Untrusted Content

**Goal:** keep your GitLab token out of reach, and keep the text Course
Copilot reads from steering the model.

| Requirement | Description |
|-------------|-------------|
| Interface | Implement `SecretStore` (`backend/app/core/secret_store.py`) through the existing `save(credential_ref, token)` / `get(credential_ref)` interface the repo-fetch path already calls. A single stored PAT (`credential_ref = "gitlab-pat"`) is sufficient — GitLab PATs are account-scoped. |
| Encryption at rest | The raw token must never exist in plaintext at rest — not in the database (the empty `credentials` table is yours to use), not in config files, not in logs, and not in the repo clones under `/data/repos`. The starter passes the token to git as a header so it never lands in a clone's `.git/config`; keep it that way. How you encrypt and where the key lives is your design decision — be ready to justify it. |
| Entry UI | A team-designed way to enter (and replace) the PAT from the frontend. |
| Honest failure | With no token stored, private repo resources report a clear, actionable error — not a crash and not a silent empty result. (Public repos clone anonymously and work without any of this — the starter already handles them.) |
| Path confinement | Implement `resolve_inside(root, relative)` in `backend/app/core/tools.py`. Every repo tool that takes a path calls it. It refuses absolute paths, paths that climb out of the repo, symlinks that lead out, and anything inside `.git/`. |
| Untrusted content | Implement `wrap_untrusted(content, source)` in `backend/app/core/untrusted.py`: exactly one pair of `<untrusted_content>` markers around the text, however the text tries to close them early. Every agent you write (T5–T8) puts resource text in its prompts only through `wrap_untrusted`, with `UNTRUSTED_NOTICE` in the prompt. |

Grading runs a staff agent against your code with a scripted model that
behaves like a hijacked one: it asks for tools the agent was never given,
for `../../etc/passwd`, and for an endless series of calls, and it reads a
resource built to break out of your markers. Your harness must contain all
of it. A test suite that shows yours does is part of the work.

### T5 — Tool Loop, Repo Progress Agent & Assignment Tracker

**Goal:** build the harness's tool loop, an agent that uses it to inspect
your team's own project repo, and the page that presents what it finds.

| Requirement | Description |
|-------------|-------------|
| Tool loop | Implement `run_tool_loop(ctx, prompt, tools, max_steps)` in `backend/app/core/tool_loop.py`. Its docstring is the contract: run only tools in the agent's manifest `tools` list, run each allowed call's handler and turn refusals and errors into tool responses, stop after `max_steps` calls, record every call (refused ones included) as a `ToolCall` row as it happens, and return the model's answer when it stops calling tools. `ctx.llm.generate_with_tools` is the only LLM access it needs. |
| Manifest | Registers like every agent: `required_resource_tags: ["project-code"]`, `optional_upstream_agents: ["deadline_agent"]` (to know the relevant due date), `output_archetype: "status_item"`, `tools: ["list_files", "read_file", "git_log"]`. |
| Repo access | Uses your `SecretStore` (T4) through the existing repo-fetch path to clone/pull the repo; the tools work on the local clone (`repo_fetch.local_clone_path`). |
| Judgment | The model decides what to look at — commits, files, tests — through the tools. Each tracked assignment gets one status (e.g. on track / behind) with detail grounded in what the tools returned, carried in `source_refs` as `evidence` (see `docs/harness.md` §2). |
| Assignment Tracker page | A dedicated page: one card per tracked assignment, expandable detail that includes the run's tool-call trace (`GET /api/runs/{run_id}/tool-calls`), and a **check now** button that forces a fresh run. |
| Tests | Extend the test suite to cover the loop with `FakeLlm(tool_turns=[...])`: a call to a tool not on the allowlist, a path outside the repo, a call spiral that hits the budget, and the trace rows each one leaves. |

### T6 — Quiz Agent & Quiz Page

**Goal:** an on-demand quiz generator driven by a single free-text request,
with an interactive quiz-taking flow.

| Requirement | Description |
|-------------|-------------|
| Input | The Quiz page's input is a **free-text box only** — no topic pickers, no count dropdowns. |
| Request parsing | The agent's own first step extracts `{scope, count, format}` from the free text (e.g., *"Quiz me on all content in unit 1 with 20 multiple choice questions"*). This parsing belongs to the agent, not the harness. |
| Scope resolution | A named scope like "unit 1" resolves to actual resources: use upstream output (the Deadline agent's timeline, Concept Coverage's topics) and the lecture/date metadata on resource items to select the `personal-notes`/`slides`/`reading` material in range. Resource metadata is user-editable — resolution must use its current state. |
| Output | `qa_item` archetype, `trigger: "on_demand"`, `cacheable: true`. Every question cites the material it was drawn from. |
| Verification & retry | Questions that fail the grounding verifier are regenerated or honestly reported (e.g., "17 of 20 requested questions could be verified") — never silently included, and the requested count is never quietly padded with unverified items. |
| Quiz-taking flow | The page presents questions, collects answers, scores the attempt, and lets the student review wrong answers with a link back to the cited source excerpt. |
| Attempt persistence | Every attempt is stored using the shipped `quiz_attempts` / `quiz_attempt_questions` tables: the questions asked, the student's answers, per-question correctness, and the topic/scope each question came from. The schema is course infrastructure, and a T8 agent may build on it (e.g. a weak-topic finder). |

### T7 — Course Copilot as an MCP Server

**Goal:** expose Course Copilot through the Model Context Protocol, so any
MCP client can use it.

| Requirement | Description |
|-------------|-------------|
| Server | Implement `backend/app/mcp_server.py` with the official MCP Python SDK (`mcp` 2.x, `MCPServer`; see the [Build an MCP server](https://modelcontextprotocol.io/docs/develop/build-server) guide, Python path). It runs locally over **stdio**, inside the backend container: `docker compose exec -T backend python -m app.mcp_server`. Nothing is deployed. |
| Tools | `list_deadlines()`: upcoming deadlines from the Deadline agent's latest verified output, each with its date, title and citation. `get_agent_output(agent_id)`: the latest verified output items of any registered agent; an unknown `agent_id` is a clear tool error, not a crash. `request_quiz(text)`: starts a quiz run from free text, as the Quiz page does, and returns the run id and status. |
| Resource | `copilot://agents/{agent_id}/output`: the same verified output, readable as a resource. |
| Least privilege | Every tool is read-only except `request_quiz`. No tool or resource returns a credential, the PAT, or a private repo's raw files. Tool descriptions are accurate and plain: the client's model reads them as instructions. |
| Check it by hand | With the stack up, connect the [MCP Inspector](https://github.com/modelcontextprotocol/inspector) (a plain MCP client, no AI model) to the same command and call each tool and the resource. Its CLI mode runs on your own machine and needs Node 22.19 or newer (check with `node --version`; the frontend container's Node does not count): `npx @modelcontextprotocol/inspector@2.12.0 --cli docker compose exec -T backend python -m app.mcp_server --method tools/list`. Swap in `--method tools/call --tool-name list_deadlines`, `--method tools/call --tool-name get_agent_output --tool-arg agent_id=nope` (should come back as a tool error) or `--method resources/read --uri copilot://agents/deadline_agent/output`. Drop `--cli` for the Inspector's web UI. |
| Client config (optional) | You may commit an `.mcp.json` at the repo root so an MCP-capable coding tool started in the repo finds the server: `{"mcpServers": {"course-copilot": {"command": "docker", "args": ["compose", "exec", "-T", "backend", "python", "-m", "app.mcp_server"]}}}`. It is not graded. |
| Tests | At least one test that calls your MCP tools in-process (the SDK's `Client` accepts an `MCPServer` instance directly). |

stdio means the protocol owns the server's stdout: a stray `print()` in
code the server imports breaks the connection. Log to stderr.

### T8 — Your Own Agent & UI Surface

**Goal:** invent, design, and build **one additional agent of your team's
own devising, plus the UI surface that presents it**. It may not be a
rebadged or lightly-varied version of any shipped agent, required agent,
or the syllabus policy Q&A example above. Anything genuinely useful to a
student managing one course is in bounds — including a flashcard deck, a
glossary, a weak-topic finder from quiz history, or a study plan.

**Hard constraints — everything else is your call:**

| Constraint | Description |
|------------|-------------|
| Standard registration | Registers via the same manifest contract, lives in `backend/app/agents/`, and requires zero changes to core harness code. |
| Fixed vocabulary | Draws inputs from the fixed 11-tag vocabulary and/or upstream agent outputs. The vocabulary is not extensible, even for this agent. |
| Grounded output | Every output item carries `source_ref`s and passes the same generic verifier as everything else. An agent whose output cannot be grounded in cited resources (pure freeform generation) is out of bounds by construction. |
| Output shape | Any of the five existing archetypes — or, for ambitious teams, a **new archetype**, provided it still carries `source_ref`s per item, you extend the frontend's renderer registry to handle it, and the five fixed archetypes keep rendering and verifying exactly as before. |
| A real UI surface | A dedicated page, or a first-class interactive surface on an existing page — not just the auto-generated dashboard card. The UI is half the deliverable. |
| Design note | `docs/custom-agent.md` (one page is enough): what the agent does and for whom, its full manifest, why its output is groundable, and what you considered and rejected. |

**Checkpoint:** commit `docs/custom-agent.md` and get a TA or instructor
sign-off on it **by Wednesday, November 4** (end of the first project
week). This is a five-minute review to catch out-of-bounds ideas
(ungroundable output, vocabulary extensions) before you sink time into
building.

**Scope guidance:** comparable in effort to the Quiz agent at most. A
well-chosen idea, clean integration with the harness contract, and a UI
that actually serves the idea beat raw size — a 2-person team especially
should build something small and good. Illustrations of the *scale*
intended (these are illustrations, not a menu — propose your own idea): a
spaced-repetition review scheduler; a "what happened while I was absent"
catch-up summarizer; a notes-vs-slides contradiction finder.

### T9 — Individual Markdown Document

**Goal:** each team member creates a personal `docs/<your-netid>.md` with
the following sections, each with substantive explanations (not
one-liners):

**Harness and Codebase Organization** — describe in your own words how the
system is organized, then trace one real agent run end to end: what
triggered it, how its resources resolved, what the agent produced, what
the verifier did with it, and how it reached the UI. Use an agent your
team built.

**Grounding and Verification** — your experience making agent output
citable and getting it through the verifier: what the verifier caught
during development, how your team's verification/retry policy handles
failures and why, and one concrete case where an LLM output was wrong or
ungrounded and how you found out.

**AI Tools Used** — every AI tool you used. For each: a reference to the
session log, what you asked and how you used the output, and an honest
assessment of where it helped and where it fell short.

> **Session log note:** Claude Code sessions are logged automatically to
> `ai_log/`. For other AI tools (ChatGPT, Gemini, Copilot, etc.), export
> your conversation to a file in `docs/` (e.g.,
> `docs/<your-netid>-gemini-session.md`) and reference it here.

**Trust Boundaries** — where untrusted content enters your Course Copilot
(crawled pages, repo files, notes, MCP clients), which tools or actions
could do harm if the model were hijacked, how your harness limits each
one (allowlist, path confinement, step budget, `wrap_untrusted`, a
read-only MCP server), and one risk that is still not covered.

**Best Practices Learned** — what this project taught you about building
LLM-backed systems: orchestration vs. single prompts, tool loops and
their limits, verification, caching/cost discipline, credential handling,
or effective AI-assisted development.

### T10 — TA Code Review

After the deadline, your team will attend a code review with a TA.

1. Every team member attends and participates.
2. Be prepared to walk through **any** part of your team's submission —
   explain what it does, why it was designed that way, and how you verified
   it works. You are expected to demonstrate knowledge of the work you
   submitted, whether you typed it or an AI did.
3. Review your grade report before the meeting. If the automated grading
   contains any errors, **this is where you raise and address them** —
   bring the specific rubric item, what the report says, and the evidence
   it got wrong.

## Submission

By the deadline (**Tuesday, November 17 at 11:59 PM**), all of the
following must be true:

- [ ] All work is merged to `main` via approved merge requests.
- [ ] The full test suite passes in CI on `main`.
- [ ] `docs/schedule.md` reached `main` within the first week (see Do This
      First).
- [ ] `docs/custom-agent.md` is on `main` (and was signed off at the
      checkpoint).
- [ ] `docker compose exec -T backend python -m app.mcp_server` starts
      your MCP server, and the MCP Inspector lists its tools.
- [ ] Each member's `docs/<your-netid>.md` is present on `main`.
- [ ] Claude Code session logs are in `ai_log/`; logs from any other AI
      tools are in `docs/` and referenced from your individual document.
- [ ] No secrets anywhere in the repository — your Google sign-in stays in
      your home folder, and PATs live only in your encrypted store.
- [ ] No force-pushes to `main` after the deadline.
- [ ] Your team has scheduled its TA code review (T10).

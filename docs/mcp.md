# Course Copilot MCP server (T7)

`backend/app/mcp_server.py` exposes Course Copilot to any MCP client over
**stdio**. The client starts the server inside the backend container:

```bash
docker compose exec -T backend python -m app.mcp_server
```

Nothing is deployed and no port is opened: the server lives only as long as
the client's connection.

## What it offers

| Name | Kind | Writes? | Returns |
|---|---|---|---|
| `list_deadlines()` | tool | no | Deadlines dated today or later from the Deadline agent's latest verified output, soonest first: `date`, `title`, `description` and `citations` (item id, excerpt, source and resource title). Includes `as_of`, `run_id` and `stale`. |
| `get_agent_output(agent_id)` | tool | no | The latest verified items of any registered agent, with their citations, the run id, `stale`, and the run's `notice`/`items_dropped` disclosures. An unknown or malformed `agent_id` is a tool error that lists the registered agents. |
| `request_quiz(text)` | tool | **yes** | Starts a `quiz_agent` run the same way `POST /api/quiz/runs` does (same 1000-character limit, same cache policy). Returns `run_id`, `status` and `from_cache`. It never returns questions or answers: the student takes the quiz on the Quiz page. |
| `copilot://agents/{agent_id}/output` | resource template | no | The same JSON as `get_agent_output`. Each registered agent is also listed as a concrete resource, so `resources/list` shows them. |

Read-only tools carry `readOnlyHint: true`. `request_quiz` is marked
not read-only and not destructive.

## Least privilege

- **No secrets are read.** The server never reads the `credentials` table,
  `SecretStore` or resource contents. It reads agent runs and output items
  through the same helpers the API uses (`latest_output_run`, `is_stale`,
  `request_run`).
- **No raw repository files.** Citation `evidence` keeps its provenance
  (tool, args, step, commit) but drops raw-content fields such as `result`
  and `content`. The Repo Progress agent stores slices of the repo files it
  read in those fields. The local UI still shows full evidence.
- **Credential-looking text is redacted.** Every returned string is
  scrubbed of GitLab/GitHub/AWS-style tokens, `user:pass@` in URLs,
  authorization headers, `KEY=secret` assignments and private keys, and is
  length-capped.
- **Citations name titles, not locators.** They give the item and resource
  title, never the resource locator, which may be a private URL.
- **Errors don't leak internals.** Unexpected failures return a generic
  tool error; details go to stderr.

## stdout belongs to the protocol

Module import has no side effects. Logging goes to stderr. Agent modules
are imported in `main()` with stdout redirected to stderr. While serving,
the MCP SDK points fd 1 at stderr, so a stray `print()` in code a tool
calls cannot corrupt the stream. The test
`test_stdio_server_starts_and_keeps_stdout_for_the_protocol` starts the
real process over stdio and fails on any non-protocol output.

## Tests

`tests/integration/test_mcp_server.py` has 18 tests. They call the server
in-process through the SDK's `Client(mcp)` against the SQLite test
database, plus one test over real stdio. They cover:

- tool and resource listing, and tool annotations;
- deadline filtering and ordering, with citations;
- only verified items returned, and cache-hit runs resolved;
- unknown or malformed agent ids as tool and resource errors;
- the resource matching the tool output;
- `request_quiz` enqueueing a run, validating its input, and failing
  cleanly when the queue is down;
- no PAT, embedded secret or repository file content in any tool or
  resource output.

```bash
pytest tests/integration/test_mcp_server.py -q
```

## Checking it by hand with the MCP Inspector

The Inspector's CLI runs on the host and needs **Node 22.19 or newer**
(`node --version`; the frontend container's Node does not count). With
the stack up (`docker compose up -d`), run each check below from the
repository root.

```bash
INSPECT="npx @modelcontextprotocol/inspector@2.12.0 --cli docker compose exec -T backend python -m app.mcp_server"

$INSPECT --method tools/list
$INSPECT --method tools/call --tool-name list_deadlines
$INSPECT --method tools/call --tool-name get_agent_output --tool-arg agent_id=deadline_agent
$INSPECT --method tools/call --tool-name get_agent_output --tool-arg agent_id=nope
$INSPECT --method resources/list
$INSPECT --method resources/read --uri copilot://agents/deadline_agent/output
$INSPECT --method tools/call --tool-name request_quiz --tool-arg "text=Quiz me on lecture 4 with 3 questions"
```

Drop `--cli` to use the Inspector's web UI instead.

Expected results:

| Check | Expected |
|---|---|
| `tools/list` | `list_deadlines`, `get_agent_output`, `request_quiz` with plain descriptions |
| `list_deadlines` | `deadlines` with date, title, description, citations; `message` if there are none |
| `get_agent_output agent_id=deadline_agent` | verified items with `source_refs` |
| `get_agent_output agent_id=nope` | `isError: true`, "Unknown agent 'nope'. Registered agents: ..." |
| `resources/list` | `copilot://agents/<agent_id>/output` for each registered agent |
| `resources/read deadline_agent` | the same JSON as `get_agent_output` |
| `request_quiz` | `run_id`, `status: queued` (or a cache hit), with the run visible on the Quiz page |

### Verification record

| Date | Client | Result |
|---|---|---|
| 2026-11-10 | MCP Python SDK `Client`, over stdio, against the running compose stack with the command above (the host has Node 20, below the Inspector's minimum) | Listed the 3 tools, 5 agent resources and the template. `list_deadlines` and the `deadline_agent` resource returned the latest verified output. `agent_id=nope` returned a tool error and a resource error naming the registered agents. `request_quiz` was not called on the live stack, to avoid a write; it is covered by the tests. |
| 2026-11-10 | MCP Inspector 2.12.0 CLI, stdio through Docker Compose | **PASS — 7/7 checks.** Discovered all 3 tools with correct annotations; `list_deadlines` returned a valid empty result; `get_agent_output` returned verified Deadline agent output; invalid agent ID returned `isError: true`; discovered all 5 agent resources; reading the Deadline resource matched the tool output; `request_quiz` successfully queued run #8. |

## Optional client config

To let an MCP-capable coding tool started in the repo find the server, add
an `.mcp.json` at the repo root:

```json
{"mcpServers": {"course-copilot": {"command": "docker", "args": ["compose", "exec", "-T", "backend", "python", "-m", "app.mcp_server"]}}}
```

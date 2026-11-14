"""MCP server (T7), exercised over the protocol.

Every test talks to the server through the SDK's `Client`, in-process (the
Client accepts the MCPServer instance directly), so tool listing, argument
validation, tool errors and resource reads all go through real MCP
messages. The server's database session is pointed at the test SQLite DB.
One test also starts the server over real stdio to show its stdout carries
nothing but protocol messages.
"""

import json
import os
import sys
from datetime import date, datetime
from pathlib import Path

import anyio
import pytest
from mcp import Client, MCPError, StdioServerParameters
from sqlalchemy.orm import sessionmaker

from app import mcp_server
from app.core.secret_store import SecretStore
from app.models import AgentRun, OutputItem
from tests.conftest import make_resource

TODAY = date(2026, 11, 10)
PAT = "glpat-SuperSecretToken1234567890"
FILE_BODY = "def leaked_function():\n    return 'private repository source'"


@pytest.fixture
def server(db, registry, monkeypatch):
    """The module's MCP server, reading the test database."""
    factory = sessionmaker(bind=db.get_bind(), expire_on_commit=False)
    monkeypatch.setattr(mcp_server, "_open_session", factory)
    monkeypatch.setattr(mcp_server, "_today", lambda: TODAY)
    return mcp_server.mcp


def call(server, name, args=None):
    async def go():
        async with Client(server) as client:
            return await client.call_tool(name, args or {})

    return anyio.run(go)


def body(result) -> dict:
    assert not result.is_error, result.content[0].text
    return json.loads(result.content[0].text)


def error_text(result) -> str:
    assert result.is_error
    return result.content[0].text


def read(server, uri) -> str:
    async def go():
        async with Client(server) as client:
            return (await client.read_resource(uri)).contents[0].text

    return anyio.run(go)


def seed_run(db, agent_id, items, *, archetype, **run_fields) -> AgentRun:
    """A finished run whose items are verified unless a payload says
    otherwise (key `_status`)."""
    run = AgentRun(
        agent_id=agent_id,
        status="succeeded",
        trigger="on_demand",
        finished_at=datetime(2026, 11, 10, 9, 0),
        verification_summary=run_fields.pop("summary", None),
        **run_fields,
    )
    db.add(run)
    db.flush()
    for position, payload in enumerate(items):
        payload = dict(payload)
        status = payload.pop("_status", "verified")
        db.add(
            OutputItem(
                agent_run_id=run.id,
                archetype=archetype,
                position=position,
                payload=payload,
                verification_status=status,
            )
        )
    db.commit()
    return run


@pytest.fixture
def schedule(db):
    resource = make_resource(
        db,
        locator="https://pages.cs.wisc.edu/~cs639/schedule.html",
        title="CS 639 schedule",
        items=[{"path": "schedule", "title": "Schedule", "content": "P4 due Nov 17"}],
    )
    return resource.items[0]


def deadline(item_id, day, title):
    return {
        "date": day,
        "title": title,
        "description": f"{title}.",
        "source_refs": [{"resource_item_id": item_id, "excerpt": f"{title} {day}"}],
    }


# --- listing -----------------------------------------------------------------------


def test_lists_the_three_tools_with_honest_hints(server):
    async def go():
        async with Client(server) as client:
            tools = {t.name: t for t in (await client.list_tools()).tools}
            templates = (await client.list_resource_templates()).resource_templates
            return tools, [t.uri_template for t in templates]

    tools, templates = anyio.run(go)
    assert set(tools) == {"list_deadlines", "get_agent_output", "request_quiz"}
    assert tools["list_deadlines"].annotations.read_only_hint is True
    assert tools["get_agent_output"].annotations.read_only_hint is True
    # the one write tool says so
    assert tools["request_quiz"].annotations.read_only_hint is False
    assert tools["request_quiz"].annotations.destructive_hint is False
    assert tools["get_agent_output"].input_schema["required"] == ["agent_id"]
    assert tools["request_quiz"].input_schema["required"] == ["text"]
    assert "copilot://agents/{agent_id}/output" in templates


def test_each_agents_output_is_listed_as_a_resource(server):
    mcp_server.register_agent_resources()

    async def go():
        async with Client(server) as client:
            return [str(r.uri) for r in (await client.list_resources()).resources]

    uris = anyio.run(go)
    assert "copilot://agents/deadline_agent/output" in uris
    assert "copilot://agents/quiz_agent/output" in uris


# --- list_deadlines ----------------------------------------------------------------


def test_list_deadlines_returns_upcoming_verified_deadlines_with_citations(
    server, db, schedule
):
    seed_run(
        db,
        "deadline_agent",
        [
            deadline(schedule.id, "2026-12-08", "Final project due"),
            deadline(schedule.id, "2026-11-04", "P4 schedule due"),  # past
            deadline(schedule.id, "2026-11-10", "Check-in"),  # today counts
            {**deadline(schedule.id, "2026-11-20", "Dropped"), "_status": "dropped"},
            deadline(schedule.id, "sometime", "Undated"),
        ],
        archetype="timeline_item",
    )
    out = body(call(server, "list_deadlines"))

    assert out["as_of"] == "2026-11-10"
    assert [d["title"] for d in out["deadlines"]] == ["Check-in", "Final project due"]
    first = out["deadlines"][0]
    assert first["date"] == "2026-11-10"
    assert first["citations"] == [
        {
            "resource_item_id": schedule.id,
            "excerpt": "Check-in 2026-11-10",
            "source": "Schedule",
            "resource": "CS 639 schedule",
        }
    ]


def test_list_deadlines_without_output_says_so(server):
    out = body(call(server, "list_deadlines"))
    assert out["deadlines"] == []
    assert out["run_id"] is None
    assert "no verified output yet" in out["message"]


# --- get_agent_output --------------------------------------------------------------


def test_get_agent_output_returns_only_verified_items_and_resolves_cache_hits(
    server, db, schedule
):
    original = seed_run(
        db,
        "deadline_agent",
        [
            deadline(schedule.id, "2026-12-08", "Final project due"),
            {
                **deadline(schedule.id, "2026-11-20", "Unsupported"),
                "_status": "dropped",
            },
        ],
        archetype="timeline_item",
        summary={"items_total": 2, "items_dropped": 1, "notes": ["unsupported"]},
    )
    seed_run(
        db,
        "deadline_agent",
        [],
        archetype="timeline_item",
        from_cache=True,
        reused_run_id=original.id,
    )
    out = body(call(server, "get_agent_output", {"agent_id": "deadline_agent"}))

    assert out["agent_id"] == "deadline_agent"
    assert out["archetype"] == "timeline_item"
    assert out["run"]["id"] == original.id
    assert [i["payload"]["title"] for i in out["items"]] == ["Final project due"]
    assert out["items_dropped"] == 1


@pytest.mark.parametrize(
    ("agent_id", "expected"),
    [
        ("nope", "Unknown agent 'nope'"),
        ("../../etc/passwd", "agent_id must be an agent id"),
        ("", "agent_id must be an agent id"),
    ],
)
def test_bad_agent_id_is_a_clear_tool_error_not_a_crash(server, agent_id, expected):
    text = error_text(call(server, "get_agent_output", {"agent_id": agent_id}))
    assert expected in text
    assert "deadline_agent" in text  # names the agents that do exist
    # the server keeps working after the error
    assert body(call(server, "get_agent_output", {"agent_id": "deadline_agent"}))


def test_missing_agent_id_is_rejected(server):
    assert call(server, "get_agent_output", {}).is_error


# --- resource ----------------------------------------------------------------------


def test_output_resource_matches_the_tool(server, db, schedule):
    seed_run(
        db,
        "deadline_agent",
        [deadline(schedule.id, "2026-12-08", "Final project due")],
        archetype="timeline_item",
    )
    via_tool = body(call(server, "get_agent_output", {"agent_id": "deadline_agent"}))
    via_resource = json.loads(read(server, "copilot://agents/deadline_agent/output"))
    assert via_resource == via_tool


def test_unknown_agent_resource_is_an_error(server):
    async def go():
        async with Client(server) as client:
            try:
                await client.read_resource("copilot://agents/nope/output")
            except MCPError as exc:
                return exc
            return None

    error = anyio.run(go)
    assert isinstance(error, MCPError)
    assert "Unknown agent 'nope'" in str(error)
    assert "deadline_agent" in str(error)


# --- request_quiz ------------------------------------------------------------------


def test_request_quiz_starts_a_run_like_the_quiz_page(server, db, enqueued):
    out = body(call(server, "request_quiz", {"text": "  Quiz me on unit 1  "}))

    assert out["status"] == "queued"
    assert out["from_cache"] is False
    run = db.get(AgentRun, out["run_id"])
    db.refresh(run)
    assert run.agent_id == "quiz_agent"
    assert run.request_payload == {"text": "Quiz me on unit 1"}
    assert enqueued == [("agents", "run_agent_job", (out["run_id"],))]


@pytest.mark.parametrize(
    ("text", "expected"),
    [("   ", "say what to be quizzed on"), ("x" * 1001, "under 1000 characters")],
)
def test_request_quiz_validates_text(server, enqueued, text, expected):
    assert expected in error_text(call(server, "request_quiz", {"text": text}))
    assert enqueued == []


def test_request_quiz_queue_failure_is_a_tool_error_without_internals(
    server, monkeypatch
):
    import app.core.queue as queue_module

    def broken(*args, **kwargs):
        raise ConnectionError("redis://:hunter2@redis:6379 refused")

    monkeypatch.setattr(queue_module, "enqueue", broken)
    text = error_text(call(server, "request_quiz", {"text": "quiz me"}))
    assert "Couldn't start the quiz run" in text
    assert "hunter2" not in text


# --- least privilege ---------------------------------------------------------------


def test_no_credential_or_raw_repo_file_is_returned(server, db, schedule):
    SecretStore(db).save("gitlab-pat", PAT)
    repo = make_resource(
        db,
        kind="repo",
        locator="https://gitlab.com/team/private-project",
        items=[{"path": "app.py", "content": FILE_BODY, "tags": ["project-code"]}],
    )
    seed_run(
        db,
        "repo_progress_agent",
        [
            {
                "label": "P4",
                "state": "on_track",
                "detail": f"Tests pass. API_KEY=abc123 and {PAT} were in the README.",
                "source_refs": [
                    {
                        "resource_item_id": repo.items[0].id,
                        "evidence": {
                            "repository": f"https://oauth2:{PAT}@gitlab.com/team/x",
                            "head_commit": "acb3df63",
                            "tool_results": [
                                {
                                    "step": 2,
                                    "tool": "read_file",
                                    "args": {"path": "app.py"},
                                    "result": {"path": "app.py", "content": FILE_BODY},
                                }
                            ],
                        },
                    }
                ],
            }
        ],
        archetype="status_item",
        summary={"items_total": 1, "items_dropped": 0, "notes": [], "notice": PAT},
    )
    seed_run(
        db,
        "deadline_agent",
        [deadline(schedule.id, "2026-12-08", f"Due; token {PAT}")],
        archetype="timeline_item",
    )

    out = body(call(server, "get_agent_output", {"agent_id": "repo_progress_agent"}))
    everything = json.dumps(
        [
            out,
            body(call(server, "list_deadlines")),
            read(server, "copilot://agents/repo_progress_agent/output"),
            read(server, "copilot://agents/deadline_agent/output"),
        ]
    )
    assert "glpat-" not in everything
    assert "abc123" not in everything
    assert "leaked_function" not in everything
    assert "private repository source" not in everything

    # provenance survives: which tool, what it was asked, at which commit
    evidence = out["items"][0]["payload"]["source_refs"][0]["evidence"]
    assert evidence["head_commit"] == "acb3df63"
    assert evidence["repository"] == "https://[redacted]@gitlab.com/team/x"
    step = evidence["tool_results"][0]
    assert (step["step"], step["tool"], step["args"]) == (
        2,
        "read_file",
        {"path": "app.py"},
    )
    assert step["result"].startswith("[omitted")


def test_secrets_under_credential_named_keys_are_redacted(server, db, schedule):
    """Structured JSON hides a secret from the "KEY=value" text patterns:
    {"password": "hunter2"}. A credential-named key redacts its value
    wherever it appears: payload fields, nested values, evidence."""
    seed_run(
        db,
        "repo_progress_agent",
        [
            {
                "label": "P4",
                "state": "on_track",
                "detail": "ok",
                "config": {"db": {"password": "hunter2"}, "api_key": "sk-live-123"},
                "source_refs": [
                    {
                        "resource_item_id": schedule.id,
                        "evidence": {
                            "head_commit": "acb3df63",
                            "args": {"privateToken": "tok-zzz", "path": "a.py"},
                            "gitlab_token": "plain-pat-value",
                        },
                    }
                ],
            }
        ],
        archetype="status_item",
    )
    out = body(call(server, "get_agent_output", {"agent_id": "repo_progress_agent"}))
    text = json.dumps(out)
    for secret in ("hunter2", "sk-live-123", "tok-zzz", "plain-pat-value"):
        assert secret not in text
    payload = out["items"][0]["payload"]
    assert payload["config"]["db"]["password"] == "[redacted]"
    evidence = payload["source_refs"][0]["evidence"]
    # ordinary provenance is untouched
    assert evidence["head_commit"] == "acb3df63"
    assert evidence["args"]["path"] == "a.py"


@pytest.mark.parametrize(
    ("name", "args"),
    [
        ("get_agent_output", {"agent_id": 123}),
        ("get_agent_output", {"agent_id": ["deadline_agent"]}),
        ("get_agent_output", {"agent_id": None}),
        ("get_agent_output", {"agent_id": "DEADLINE_AGENT"}),
        ("get_agent_output", {"agent_id": "a" * 100_000}),
        ("get_agent_output", {"agent_id": "deadline_agent/../quiz_agent"}),
        ("request_quiz", {"text": 5}),
        ("request_quiz", {"text": ["quiz me"]}),
        ("request_quiz", {"text": {"text": "quiz me"}}),
        ("request_quiz", {}),
        ("delete_everything", {}),
        ("read_credentials", {"credential_ref": "gitlab-pat"}),
    ],
)
def test_malformed_or_unknown_calls_are_tool_errors_with_no_side_effect(
    server, db, enqueued, name, args
):
    result = call(server, name, args)
    assert result.is_error
    assert len(result.content[0].text) < 3_000  # a 100k id isn't echoed back
    assert enqueued == []
    assert db.query(AgentRun).count() == 0


@pytest.mark.parametrize(
    "uri",
    [
        "copilot://agents/../output",
        "copilot://agents/..%2F..%2Fetc%2Fpasswd/output",
        "copilot://agents/deadline_agent/output/../../credentials",
        "copilot://agents/DEADLINE_AGENT/output",
        "copilot://credentials",
        "file:///etc/passwd",
    ],
)
def test_hostile_resource_uris_are_errors(server, uri):
    async def go():
        async with Client(server) as client:
            try:
                await client.read_resource(uri)
            except MCPError as exc:
                return exc
            return None

    assert isinstance(anyio.run(go), MCPError)


def test_redact_handles_common_secret_shapes():
    text = (
        "DB_PASSWORD=hunter2\nAuthorization: Bearer abc.def\n"
        "ghp_abcdefghijklmnopqrstuvwxyz0123456789\n"
        "-----BEGIN PRIVATE KEY-----\nMIIE"
    )
    out = mcp_server.redact(text)
    for secret in ("hunter2", "abc.def", "ghp_", "MIIE"):
        assert secret not in out
    assert mcp_server.redact("12 files changed in src/app.py") == (
        "12 files changed in src/app.py"
    )


# --- stdio -------------------------------------------------------------------------


def test_stdio_server_starts_and_keeps_stdout_for_the_protocol(tmp_path):
    """`python -m app.mcp_server` over real stdio: initialize, list tools,
    and get a clean tool error, with nothing but JSON-RPC on stdout."""
    backend = Path(mcp_server.__file__).resolve().parent.parent
    env = {
        **os.environ,
        "APP_ENV": "test",
        "DATABASE_URL": f"sqlite:///{tmp_path / 'mcp.db'}",
        "PYTHONPATH": str(backend),
    }
    params = StdioServerParameters(
        command=sys.executable, args=["-m", "app.mcp_server"], env=env, cwd=backend
    )

    async def go():
        # Any non-protocol byte on the server's stdout would fail the
        # client's JSON-RPC parsing here.
        async with Client(params, read_timeout_seconds=30) as client:
            tools = [t.name for t in (await client.list_tools()).tools]
            resources = [str(r.uri) for r in (await client.list_resources()).resources]
            bad = await client.call_tool("get_agent_output", {"agent_id": "nope"})
            return tools, resources, bad

    tools, resources, bad = anyio.run(go)
    assert sorted(tools) == ["get_agent_output", "list_deadlines", "request_quiz"]
    assert "copilot://agents/deadline_agent/output" in resources
    assert bad.is_error and "Unknown agent 'nope'" in bad.content[0].text

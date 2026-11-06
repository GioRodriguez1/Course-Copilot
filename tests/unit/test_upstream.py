"""Upstream dependencies: topological order, cycle rejection, optional upstreams.

Test agents are plugged straight into the (fresh) registry so the shipped
agents stay untouched. They make no generation calls; the only LLM traffic
is the verifier's judge, which the FakeLlm always answers "supported".
"""

from types import ModuleType

import pytest

from app.core import orchestrator
from app.core.manifest import AgentContext, AgentManifest
from app.core.registry import RegisteredAgent
from app.models import AgentRun
from tests.conftest import FakeLlm, make_resource

JUDGE_OK = {"_JudgeResponse": {"supported": True, "reason": "excerpt matches"}}
READING_TEXT = "Chapter 3 covers topological sorting of dependency graphs."


@pytest.fixture
def reading(db):
    return make_resource(
        db,
        locator="https://example.edu/reading.html",
        items=[{"title": "Reading", "content": READING_TEXT, "tags": ["reading"]}],
    )


@pytest.fixture
def plug(registry):
    """Register throwaway agents: plug("b", upstreams=["a"]).

    Returns a namespace exposing `calls` (agent ids in execution order) and
    `seen` ({agent_id: ctx.upstream of its latest execution}).
    """

    class Plugged:
        calls: list[str] = []
        seen: dict[str, dict] = {}

        def __call__(self, agent_id, upstreams=(), trigger="on_demand"):
            manifest = AgentManifest(
                agent_id=agent_id,
                display_name=agent_id,
                description=f"test agent {agent_id}",
                required_resource_tags=["reading"],
                optional_upstream_agents=list(upstreams),
                output_archetype="text_block",
                trigger=trigger,
                cacheable=True,
                dashboard_widget=False,
            )
            module = ModuleType(f"test_agent_{agent_id}")
            module.MANIFEST = manifest

            def run(ctx: AgentContext) -> list[dict]:
                self.calls.append(agent_id)
                self.seen[agent_id] = dict(ctx.upstream)
                item = ctx.all_items()[0]
                return [
                    {
                        "heading": f"{agent_id} output",
                        "body": f"{agent_id} saw upstreams {sorted(ctx.upstream)}",
                        "source_refs": [
                            {"resource_item_id": item.id, "excerpt": READING_TEXT}
                        ],
                    }
                ]

            module.run = run
            registry._agents[agent_id] = RegisteredAgent(manifest, module)
            return manifest

    p = Plugged()
    p.calls = []
    p.seen = {}
    return p


def _run(db, agent_id, llm):
    run = AgentRun(agent_id=agent_id, status="queued", trigger="on_demand")
    db.add(run)
    db.commit()
    return orchestrator.execute_run(db, llm, run.id)


# ── Ordering ─────────────────────────────────────────────────────────────────


def test_execution_order_is_topological_for_deep_chain(plug):
    plug("a")
    plug("b", upstreams=["a"])
    plug("c", upstreams=["b"])
    d = plug("d", upstreams=["c"])
    assert orchestrator.upstream_execution_order(d) == ["a", "b", "c"]


def test_execution_order_handles_diamond_without_duplicates(plug):
    #      a
    #     / \
    #    b   c
    #     \ /
    #      d
    plug("a")
    plug("b", upstreams=["a"])
    plug("c", upstreams=["a"])
    d = plug("d", upstreams=["b", "c"])
    order = orchestrator.upstream_execution_order(d)
    assert sorted(order) == ["a", "b", "c"]
    assert order.index("a") < order.index("b")
    assert order.index("a") < order.index("c")


def test_downstream_runs_missing_upstreams_first_in_order(db, plug, reading):
    plug("a")
    plug("b", upstreams=["a"])
    plug("c", upstreams=["b", "a"])

    run = _run(db, "c", FakeLlm(JUDGE_OK))

    assert run.status == "succeeded", run.error
    assert plug.calls == ["a", "b", "c"]
    # c receives the verified output of its DIRECT upstreams
    assert set(plug.seen["c"]) == {"a", "b"}
    assert plug.seen["c"]["b"][0]["heading"] == "b output"
    assert plug.seen["b"]["a"][0]["heading"] == "a output"


def test_fresh_upstreams_are_not_rerun(db, plug, reading):
    plug("a")
    plug("b", upstreams=["a"])
    llm = FakeLlm(JUDGE_OK)

    _run(db, "b", llm)
    assert plug.calls == ["a", "b"]

    _run(db, "b", llm)  # a's inputs are unchanged → reuse its output
    assert plug.calls == ["a", "b", "b"]


def test_fingerprint_records_consumed_upstream_runs(db, plug, reading):
    plug("a")
    b = plug("b", upstreams=["a"])
    run_b = _run(db, "b", FakeLlm(JUDGE_OK))

    run_a = orchestrator.latest_output_run(db, "a")
    resolved = orchestrator.resolve_resources(db, b)
    expected = orchestrator.compute_fingerprint(b, resolved, {"a": run_a.id}, None)
    assert run_b.input_fingerprint == expected
    assert orchestrator.current_upstream_run_ids(db, b) == {"a": run_a.id}


def test_dropped_upstream_items_are_not_passed_downstream(db, plug, reading):
    plug("a")
    plug("b", upstreams=["a"])
    # judge: a's single item fails twice (dropped), b's item passes
    llm = FakeLlm(
        {
            "_JudgeResponse": [
                {"supported": False, "reason": "no"},
                {"supported": False, "reason": "still no"},
                {"supported": True, "reason": "ok"},
            ]
        }
    )
    run = _run(db, "b", llm)
    assert run.status == "succeeded", run.error
    assert plug.seen["b"] == {"a": []}


# ── Cycles ───────────────────────────────────────────────────────────────────


def test_cycle_is_rejected_with_clear_error(plug):
    plug("x", upstreams=["y"])
    y = plug("y", upstreams=["z"])
    plug("z", upstreams=["x"])
    with pytest.raises(orchestrator.DependencyCycleError) as exc:
        orchestrator.upstream_execution_order(y)
    assert "cycle" in str(exc.value)
    assert exc.value.cycle == ["y", "z", "x", "y"]


def test_self_dependency_is_a_cycle(plug):
    s = plug("s", upstreams=["s"])
    with pytest.raises(orchestrator.DependencyCycleError, match="s -> s"):
        orchestrator.upstream_execution_order(s)


def test_cycle_further_upstream_is_rejected(plug):
    # d itself isn't in the cycle, but its upstream graph is
    plug("p", upstreams=["q"])
    plug("q", upstreams=["p"])
    d = plug("d", upstreams=["p"])
    with pytest.raises(orchestrator.DependencyCycleError):
        orchestrator.upstream_execution_order(d)


def test_cyclic_agent_run_fails_cleanly_without_running_anything(db, plug, reading):
    plug("x", upstreams=["y"])
    plug("y", upstreams=["x"])

    run = _run(db, "x", FakeLlm(JUDGE_OK))

    assert run.status == "failed"
    assert "dependency cycle" in run.error
    assert "x -> y -> x" in run.error
    assert plug.calls == []  # rejected before any agent executed


# ── Optionality ──────────────────────────────────────────────────────────────


def test_uninstalled_upstream_resolves_to_no_output(db, plug, reading):
    plug("lonely", upstreams=["not_installed_agent"])

    run = _run(db, "lonely", FakeLlm(JUDGE_OK))

    assert run.status == "succeeded", run.error
    assert plug.seen["lonely"] == {}


def test_unregistered_manifest_with_missing_upstream_is_not_an_error(db, registry):
    manifest = AgentManifest(
        agent_id="needs_upstream",
        display_name="Downstream",
        description="depends on an agent this install doesn't have",
        required_resource_tags=["reading"],
        optional_upstream_agents=["ghost_agent"],
        output_archetype="text_block",
        trigger="on_demand",
        cacheable=False,
        dashboard_widget=False,
    )
    assert orchestrator.resolve_upstream_outputs(db, manifest) == ({}, {})


def test_failed_upstream_resolves_to_no_output(db, plug, reading, registry):
    plug("a")
    plug("b", upstreams=["a"])

    def boom(ctx):
        raise RuntimeError("upstream exploded")

    registry.get("a").module.run = boom

    run = _run(db, "b", FakeLlm(JUDGE_OK))

    assert run.status == "succeeded", run.error
    assert plug.seen["b"] == {}
    failed = db.query(AgentRun).filter_by(agent_id="a").one()
    assert failed.status == "failed"
    assert failed.trigger == "upstream_dependency"


# ── Staleness through the chain ──────────────────────────────────────────────


def test_new_upstream_output_makes_dependent_stale(db, plug, reading):
    plug("a")
    plug("b", upstreams=["a"])
    llm = FakeLlm(JUDGE_OK)
    _run(db, "b", llm)
    assert orchestrator.is_stale(db, "b") is False

    _run(db, "a", llm)  # a produces new output
    assert orchestrator.is_stale(db, "b") is True

"""Upstream dependencies: ordering, cycles, optionality, staleness, propagation.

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

        def __call__(
            self, agent_id, upstreams=(), trigger="on_demand", tags=("reading",)
        ):
            manifest = AgentManifest(
                agent_id=agent_id,
                display_name=agent_id,
                description=f"test agent {agent_id}",
                required_resource_tags=list(tags),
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
                            {"resource_item_id": item.id, "excerpt": item.content}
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


def test_unrerun_resource_change_makes_whole_chain_stale(db, plug, reading):
    from app.core.ingestion.extract import content_hash

    plug("a")
    plug("b", upstreams=["a"])
    plug("c", upstreams=["b"])
    _run(db, "c", FakeLlm(JUDGE_OK))
    assert not any(orchestrator.is_stale(db, x) for x in ("a", "b", "c"))

    # a's input changes but a has NOT re-run: its run id is unchanged, yet
    # b and c (two hops down) are already out of date.
    item = reading.items[0]
    item.content_text = READING_TEXT + " Also covers cycles."
    item.content_hash = content_hash(item.content_text)
    db.commit()
    assert orchestrator.is_stale(db, "a") is True
    assert orchestrator.is_stale(db, "b") is True
    assert orchestrator.is_stale(db, "c") is True


# ── Caching through the chain ────────────────────────────────────────────────


def test_dependent_is_served_from_cache_when_nothing_changed(
    db, plug, reading, enqueued
):
    plug("a")
    plug("b", upstreams=["a"])
    llm = FakeLlm(JUDGE_OK)
    first = _run(db, "b", llm)
    calls_before = len(llm.calls)

    hit = orchestrator.request_run(db, "b", trigger="on_demand")

    assert hit.from_cache is True
    assert hit.reused_run_id == first.id
    assert len(llm.calls) == calls_before
    assert enqueued == []


def test_new_upstream_output_misses_the_cache(db, plug, reading, enqueued):
    plug("a")
    plug("b", upstreams=["a"])
    llm = FakeLlm(JUDGE_OK)
    _run(db, "b", llm)
    _run(db, "a", llm)  # a produces new output

    miss = orchestrator.request_run(db, "b", trigger="on_demand")
    assert miss.from_cache is False
    assert miss.status == "queued"


def test_stale_grand_upstream_misses_the_cache(db, plug, reading, enqueued):
    from app.core.ingestion.extract import content_hash
    from app.core.registry import get_registry

    slides = make_resource(
        db,
        locator="https://example.edu/slides.pdf",
        items=[{"title": "Slides", "content": "Lecture 5: DAGs", "tags": ["slides"]}],
    )
    plug("a", tags=["slides"])
    plug("b", upstreams=["a"])
    plug("c", upstreams=["b"])
    _run(db, "c", FakeLlm(JUDGE_OK))

    # Only a's input changes, and a hasn't re-run: c's own fingerprint (its
    # reading item + b's run id) is unchanged, so only the chain check can
    # tell that c's cached output is out of date.
    item = slides.items[0]
    item.content_text = "Lecture 5: DAGs and topological sort"
    item.content_hash = content_hash(item.content_text)
    db.commit()

    c = get_registry().get("c").manifest
    assert orchestrator._own_inputs_changed(db, c) is False
    assert orchestrator.is_stale(db, "c") is True
    assert orchestrator.request_run(db, "c", trigger="on_demand").from_cache is False


# ── on_upstream_update propagation ───────────────────────────────────────────


def _queued(db, agent_id):
    return db.query(AgentRun).filter_by(agent_id=agent_id, status="queued").all()


def test_new_output_requeues_on_upstream_update_dependents(db, plug, reading, enqueued):
    plug("a")
    plug("b", upstreams=["a"], trigger="on_upstream_update")
    plug("other", upstreams=["a"])  # on_demand: must not be re-run

    _run(db, "a", FakeLlm(JUDGE_OK))

    [queued] = _queued(db, "b")
    assert queued.trigger == "upstream_update"
    assert _queued(db, "other") == []
    assert [(q, f, args) for q, f, args in enqueued] == [
        ("agents", "run_agent_job", (queued.id,))
    ]


def test_propagation_flows_down_a_chain(db, plug, reading, enqueued):
    plug("a")
    plug("b", upstreams=["a"], trigger="on_upstream_update")
    plug("c", upstreams=["b"], trigger="on_upstream_update")
    llm = FakeLlm(JUDGE_OK)

    _run(db, "a", llm)
    [b_run] = _queued(db, "b")
    assert _queued(db, "c") == []  # one hop at a time

    # the worker picks up b's run; its success re-requests c
    orchestrator.execute_run(db, llm, b_run.id)
    assert db.get(AgentRun, b_run.id).status == "succeeded"
    [c_run] = _queued(db, "c")
    orchestrator.execute_run(db, llm, c_run.id)

    assert plug.calls == ["a", "b", "c"]
    assert plug.seen["c"]["b"][0]["heading"] == "b output"


def test_inline_upstream_runs_do_not_enqueue_duplicates(db, plug, reading, enqueued):
    # c pulls a and b fresh itself; propagation from those inline runs must
    # not ALSO queue b (it was just refreshed) — that would be a wasted run.
    plug("a")
    plug("b", upstreams=["a"], trigger="on_upstream_update")
    plug("c", upstreams=["b"])

    run = _run(db, "c", FakeLlm(JUDGE_OK))

    assert run.status == "succeeded", run.error
    assert plug.calls == ["a", "b", "c"]
    assert enqueued == []


def test_already_queued_dependent_is_not_queued_twice(db, plug, reading, enqueued):
    plug("a")
    plug("b", upstreams=["a"], trigger="on_upstream_update")
    llm = FakeLlm(JUDGE_OK)

    _run(db, "a", llm)
    _run(db, "a", llm)

    assert len(_queued(db, "b")) == 1
    assert len(enqueued) == 1


def test_cache_hit_does_not_propagate(db, plug, reading, enqueued):
    plug("a")
    plug("b", upstreams=["a"], trigger="on_upstream_update")
    llm = FakeLlm(JUDGE_OK)
    _run(db, "a", llm)
    [b_run] = _queued(db, "b")
    orchestrator.execute_run(db, llm, b_run.id)
    enqueued.clear()

    hit = orchestrator.request_run(db, "a", trigger="on_demand")

    assert hit.from_cache is True
    assert enqueued == []  # no new output → nothing to propagate


def test_failed_run_does_not_propagate(db, plug, reading, registry, enqueued):
    plug("a")
    plug("b", upstreams=["a"], trigger="on_upstream_update")

    def boom(ctx):
        raise RuntimeError("no output this time")

    registry.get("a").module.run = boom
    run = _run(db, "a", FakeLlm(JUDGE_OK))

    assert run.status == "failed"
    assert enqueued == []


def test_propagation_error_does_not_fail_the_upstream_run(
    db, plug, reading, monkeypatch
):
    plug("a")
    plug("b", upstreams=["a"], trigger="on_upstream_update")

    def broken_request_run(*args, **kwargs):
        raise RuntimeError("queue is down")

    monkeypatch.setattr(orchestrator, "request_run", broken_request_run)
    run = _run(db, "a", FakeLlm(JUDGE_OK))

    assert db.get(AgentRun, run.id).status == "succeeded"

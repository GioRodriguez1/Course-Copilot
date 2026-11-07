"""The generic orchestrator (spec §7) — the harness's execution engine.

Multi-tag resolution, triggering, verification, caching/staleness, and
assembly work end to end. Agents may declare `optional_upstream_agents`:
before an agent runs, its transitive upstreams are ordered topologically
(cycles are rejected with DependencyCycleError), any missing or stale
upstream is executed first, and the agent receives its direct upstreams'
verified output. Upstreams that aren't installed resolve to no output.

Staleness and caching follow the whole chain: an agent is stale when its
own inputs, its upstreams' output, or anything further upstream changed.
When a run produces new output, agents with trigger="on_upstream_update"
that depend on it are requested again. Staff-authored mystery agents with
real dependencies are dropped into `app/agents/` at grading time and must
work with ZERO changes required of them — only your harness generalizes.
"""

import hashlib
import json
import logging
from datetime import datetime

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.archetypes import validate_payload
from app.core.llm import BoundLlm, LlmClient
from app.core.manifest import AgentContext, AgentManifest, ResourceItemView
from app.core.registry import get_registry
from app.core.verifier import DEFAULT_POLICY, verify_item
from app.models import AgentRun, OutputItem, ResourceItem, ResourceItemTag

logger = logging.getLogger(__name__)


# ── Resource resolution ──────────────────────────────────────────────────────


def resolve_resources(
    db: Session, manifest: AgentManifest
) -> dict[str, list[ResourceItem]]:
    """Map each required tag to the resource items CURRENTLY carrying it.

    Resolution always runs against live tag state — user tag edits and
    classifier output are indistinguishable here, by design. A tag nobody
    carries maps to an empty list; agents must degrade gracefully.
    """
    resolved: dict[str, list[ResourceItem]] = {}
    for tag in manifest.required_resource_tags:
        rows = db.scalars(
            select(ResourceItem)
            .join(ResourceItemTag)
            .where(ResourceItemTag.tag == tag)
            .order_by(ResourceItem.id)
        ).all()
        resolved[tag] = list(rows)
    return resolved


def _to_view(item: ResourceItem) -> ResourceItemView:
    return ResourceItemView(
        id=item.id,
        resource_id=item.resource_id,
        kind=item.resource.kind,
        locator=item.resource.locator,
        path=item.path,
        title=item.title,
        content=item.content_text,
        tags=item.tags,
        meta=item.meta or {},
    )


# ── Caching / staleness ──────────────────────────────────────────────────────


def compute_fingerprint(
    manifest: AgentManifest,
    resolved: dict[str, list[ResourceItem]],
    upstream_run_ids: dict[str, int],
    request: dict | None,
) -> str:
    """Hash of everything a run's output depends on.

    Two runs with equal fingerprints saw identical inputs, so a `cacheable`
    agent may serve the earlier verified result. Membership changes (a
    resource added, removed, or re-tagged), content changes and metadata
    edits (lecture number, date, ... which agents may filter on) all alter
    the fingerprint; so does a different on_demand request payload.
    """
    state = {
        "agent_id": manifest.agent_id,
        "items": sorted(
            (
                item.id,
                item.content_hash,
                json.dumps(item.meta or {}, sort_keys=True, default=str),
            )
            for items in resolved.values()
            for item in items
        ),
        "upstream": sorted(upstream_run_ids.items()),
        "request": request,
    }
    encoded = json.dumps(state, sort_keys=True, default=str)
    return hashlib.sha256(encoded.encode()).hexdigest()


def _latest_materialized_run(db: Session, agent_id: str) -> AgentRun | None:
    """Latest succeeded run that actually holds output items (not a cache hit)."""
    return db.scalars(
        select(AgentRun)
        .where(
            AgentRun.agent_id == agent_id,
            AgentRun.status == "succeeded",
            AgentRun.from_cache.is_(False),
        )
        .order_by(AgentRun.id.desc())
        .limit(1)
    ).first()


def latest_output_run(db: Session, agent_id: str) -> AgentRun | None:
    """The run whose output the UI should display (resolving cache hits)."""
    latest = db.scalars(
        select(AgentRun)
        .where(AgentRun.agent_id == agent_id, AgentRun.status == "succeeded")
        .order_by(AgentRun.id.desc())
        .limit(1)
    ).first()
    if latest is None:
        return None
    if latest.from_cache and latest.reused_run_id is not None:
        return db.get(AgentRun, latest.reused_run_id)
    return latest


def _own_inputs_changed(db: Session, manifest: AgentManifest) -> bool:
    """True when this agent's own inputs differ from its last materialized run.

    "Own inputs" are its resources plus the upstream runs currently on
    offer, so a dependent goes stale as soon as an upstream produces new
    output. It does NOT look further up the chain; see is_stale for that.
    """
    last = _latest_materialized_run(db, manifest.agent_id)
    if last is None:
        return True
    resolved = resolve_resources(db, manifest)
    upstream_ids = current_upstream_run_ids(db, manifest)
    return compute_fingerprint(
        manifest, resolved, upstream_ids, last.request_payload
    ) != (last.input_fingerprint)


def _upstream_chain_stale(db: Session, manifest: AgentManifest) -> bool:
    """True when any transitive upstream would produce different output now.

    Covers an upstream whose resources changed but which hasn't re-run yet:
    its run id is unchanged, yet everything downstream of it is already out
    of date. A dependency cycle counts as stale (the run is then rejected
    with a clear error rather than served from cache).
    """
    try:
        order = upstream_execution_order(manifest)
    except DependencyCycleError:
        return True
    registry = get_registry()
    return any(
        _own_inputs_changed(db, registry.get(upstream_id).manifest)
        for upstream_id in order
    )


def is_stale(db: Session, agent_id: str) -> bool:
    """True when the agent's latest output no longer reflects current inputs:
    its own resources, its upstreams' current output, or anything further up
    the dependency chain that has changed but not yet re-run."""
    manifest = get_registry().get(agent_id).manifest
    return _own_inputs_changed(db, manifest) or _upstream_chain_stale(db, manifest)


# ── Upstream dependencies ────────────────────────────────────────────────────


class DependencyCycleError(ValueError):
    """The agent dependency graph contains a cycle; no valid run order exists."""

    def __init__(self, cycle: list[str]) -> None:
        self.cycle = cycle
        super().__init__(
            "dependency cycle detected among agents: "
            + " -> ".join(cycle)
            + " (each agent's optional_upstream_agents must form a DAG)"
        )


def _installed_upstreams(manifest: AgentManifest) -> list[str]:
    """Declared upstreams that exist in this installation, de-duplicated.

    "Optional" means an upstream that isn't installed is silently skipped.
    """
    registry = get_registry()
    installed = {a.manifest.agent_id for a in registry.all()}
    seen: list[str] = []
    for upstream_id in manifest.optional_upstream_agents:
        if upstream_id in installed and upstream_id not in seen:
            seen.append(upstream_id)
    return seen


def upstream_execution_order(manifest: AgentManifest) -> list[str]:
    """Transitive upstreams of `manifest`'s agent, dependencies first (topological order).

    The agent itself is not included. Raises DependencyCycleError if any
    cycle is reachable from the agent (including a self-dependency).
    Iterative DFS, so arbitrarily deep chains can't hit the recursion limit.
    """
    registry = get_registry()
    agent_id = manifest.agent_id
    order: list[str] = []
    done: set[str] = set()
    on_path: list[str] = []  # current DFS path, for reporting the cycle
    on_path_set: set[str] = set()

    # stack of (agent_id, iterator over its installed upstreams)
    stack = [(agent_id, iter(_installed_upstreams(manifest)))]
    on_path.append(agent_id)
    on_path_set.add(agent_id)
    while stack:
        node, children = stack[-1]
        child = next(children, None)
        if child is None:
            stack.pop()
            on_path.pop()
            on_path_set.discard(node)
            done.add(node)
            if node != agent_id:
                order.append(node)
            continue
        if child in on_path_set:
            cycle = on_path[on_path.index(child) :] + [child]
            raise DependencyCycleError(cycle)
        if child in done:
            continue
        stack.append((child, iter(_installed_upstreams(registry.get(child).manifest))))
        on_path.append(child)
        on_path_set.add(child)
    return order


def current_upstream_run_ids(db: Session, manifest: AgentManifest) -> dict[str, int]:
    """{upstream_id: id of the run whose output it currently offers}.

    Upstreams that are not installed or have no output yet are omitted.
    Cache hits resolve to the materialized run they reused, so serving an
    upstream from cache does not invalidate its dependents.
    """
    ids: dict[str, int] = {}
    for upstream_id in _installed_upstreams(manifest):
        run = latest_output_run(db, upstream_id)
        if run is not None:
            ids[upstream_id] = run.id
    return ids


def _verified_payloads(run: AgentRun) -> list[dict]:
    return [i.payload for i in run.items if i.verification_status == "verified"]


def resolve_upstream_outputs(
    db: Session, manifest: AgentManifest, llm: LlmClient | None = None
) -> tuple[dict[str, list[dict]], dict[str, int]]:
    """Resolve the outputs this agent's `optional_upstream_agents` provide.

    1. Compute a topological order over the agent's transitive upstreams
       (rejecting cycles with DependencyCycleError before anything runs).
    2. Walk that order; any upstream whose output is missing or stale is
       executed first, inline, so each one sees fresh output from its own
       upstreams. Without an `llm` nothing is executed and existing output
       is used as-is.
    3. Return ({agent_id: [verified payloads]}, {agent_id: run_id}) for the
       agent's DIRECT, installed upstreams. An upstream that isn't
       installed, or that has no output even after trying to run it,
       resolves to no output — never an error.
    """
    order = upstream_execution_order(manifest)

    if llm is not None:
        registry = get_registry()
        # Agents this call refreshes itself; propagation from the inline
        # upstream runs must not also enqueue them (a duplicate run of the
        # same inputs).
        refreshed_here = set(order) | {manifest.agent_id}
        for upstream_id in order:
            # Topological order: everything above upstream_id is already
            # refreshed, so its own inputs are all that matter here.
            if not _own_inputs_changed(db, registry.get(upstream_id).manifest):
                continue
            previous = _latest_materialized_run(db, upstream_id)
            upstream_run = AgentRun(
                agent_id=upstream_id,
                status="queued",
                trigger="upstream_dependency",
                request_payload=previous.request_payload if previous else None,
            )
            db.add(upstream_run)
            db.commit()
            result = execute_run(
                db, llm, upstream_run.id, skip_propagation=refreshed_here
            )
            if result.status != "succeeded":
                # Optional dependency: fall back to whatever output it had
                # before (possibly none) rather than failing the dependent.
                logger.warning(
                    "Upstream %r failed while preparing %r: %s",
                    upstream_id,
                    manifest.agent_id,
                    result.error,
                )

    outputs: dict[str, list[dict]] = {}
    run_ids = current_upstream_run_ids(db, manifest)
    for upstream_id, run_id in run_ids.items():
        outputs[upstream_id] = _verified_payloads(db.get(AgentRun, run_id))
    return outputs, run_ids


def propagate_upstream_update(
    db: Session, agent_id: str, skip: set[str] | None = None
) -> list[AgentRun]:
    """Re-run dependents after `agent_id` produced new output.

    Every installed agent with trigger="on_upstream_update" that declares
    `agent_id` as an upstream is requested again (trigger "upstream_update").
    request_run's fingerprint check decides whether it really runs; when it
    does and succeeds, its own execute_run propagates further, so updates
    flow down chains of any depth one hop at a time.

    Skipped: agents in `skip` (refreshed inline by the caller), and agents
    that already have a queued run: that run resolves upstream output when
    it executes, so it will pick up this new output anyway.
    """
    skip = skip or set()
    runs: list[AgentRun] = []
    for agent in get_registry().all():
        manifest = agent.manifest
        if manifest.trigger != "on_upstream_update":
            continue
        if agent_id not in manifest.optional_upstream_agents:
            continue
        if manifest.agent_id in skip:
            continue
        already_queued = db.scalars(
            select(AgentRun.id)
            .where(
                AgentRun.agent_id == manifest.agent_id,
                AgentRun.status == "queued",
            )
            .limit(1)
        ).first()
        if already_queued is not None:
            continue
        runs.append(request_run(db, manifest.agent_id, trigger="upstream_update"))
    return runs


# ── Triggering ───────────────────────────────────────────────────────────────


def resource_change_event(db: Session, changed_tags: set[str]) -> list[AgentRun]:
    """A resource was added, edited, re-tagged, or removed.

    Deterministic tag matching only — NO LLM call. This fires on every
    resource edit, so it has to stay cheap; the fingerprint check inside
    request_run() then decides whether anything actually needs to run.
    """
    runs: list[AgentRun] = []
    for agent in get_registry().all():
        manifest = agent.manifest
        if manifest.trigger != "on_resource_change":
            continue
        if changed_tags & set(manifest.required_resource_tags):
            runs.append(request_run(db, manifest.agent_id, trigger="resource_change"))
    return runs


# ── Run lifecycle ────────────────────────────────────────────────────────────


def request_run(
    db: Session,
    agent_id: str,
    trigger: str,
    request: dict | None = None,
    force: bool = False,
) -> AgentRun:
    """Entry point for all run requests (any trigger path).

    Applies the caching policy synchronously: a `cacheable` agent whose
    current input fingerprint matches its last verified run is served from
    cache (recorded as an AgentRun with from_cache=True — the §13 report
    counts these). Otherwise the run is enqueued for the worker.

    `force=True` skips the cache check and always regenerates — the
    semantics of an explicit user "run/check now" button. Automatic
    triggers (resource-change events) never force, so caching still does
    its §13 job there.
    """
    from app import worker  # local import: worker imports this module too

    manifest = get_registry().get(agent_id).manifest

    if manifest.cacheable and not force:
        last = _latest_materialized_run(db, agent_id)
        if last is not None:
            resolved = resolve_resources(db, manifest)
            upstream_ids = current_upstream_run_ids(db, manifest)
            fingerprint = compute_fingerprint(manifest, resolved, upstream_ids, request)
            # A hit also needs everything further up the chain to be
            # current; otherwise the reused output reflects stale data.
            if fingerprint == last.input_fingerprint and not (
                _upstream_chain_stale(db, manifest)
            ):
                hit = AgentRun(
                    agent_id=agent_id,
                    status="succeeded",
                    trigger=trigger,
                    input_fingerprint=fingerprint,
                    from_cache=True,
                    reused_run_id=last.id,
                    request_payload=request,
                    verification_summary=last.verification_summary,
                    finished_at=datetime.utcnow(),
                )
                db.add(hit)
                db.commit()
                return hit

    run = AgentRun(
        agent_id=agent_id,
        status="queued",
        trigger=trigger,
        request_payload=request,
    )
    db.add(run)
    db.commit()

    from app.core.queue import enqueue

    enqueue("agents", worker.run_agent_job, run.id)
    return run


def execute_run(
    db: Session,
    llm: LlmClient,
    run_id: int,
    skip_propagation: set[str] | None = None,
) -> AgentRun:
    """Execute one queued agent run: resolve → run → validate → verify → store.

    On success, dependents with trigger="on_upstream_update" are requested,
    except those in `skip_propagation` (which the caller refreshes itself).
    """
    run = db.get(AgentRun, run_id)
    if run is None:
        raise KeyError(f"no AgentRun with id {run_id}")
    agent = get_registry().get(run.agent_id)
    manifest = agent.manifest

    run.status = "running"
    run.started_at = datetime.utcnow()
    db.commit()

    try:
        resolved = resolve_resources(db, manifest)
        upstream_outputs, upstream_run_ids = resolve_upstream_outputs(db, manifest, llm)
        run.input_fingerprint = compute_fingerprint(
            manifest, resolved, upstream_run_ids, run.request_payload
        )

        ctx = AgentContext(
            resources={
                tag: [_to_view(i) for i in items] for tag, items in resolved.items()
            },
            upstream=upstream_outputs,
            request=run.request_payload,
            llm=BoundLlm(client=llm, db=db, agent_run_id=run.id),
            allowed_tools=list(manifest.tools),
        )
        drafts = agent.run(ctx)

        # Structural validation: archetype conformance + source_refs present.
        # A malformed item is an agent bug, not a grounding failure — fail
        # the run loudly rather than dropping quietly.
        payloads = [validate_payload(manifest.output_archetype, d) for d in drafts]

        run.status = "verifying"
        db.commit()

        dropped_notes: list[str] = []
        for position, payload in enumerate(payloads):
            verdict = verify_item(db, llm, payload, run.id, DEFAULT_POLICY)
            db.add(
                OutputItem(
                    agent_run_id=run.id,
                    archetype=manifest.output_archetype,
                    position=position,
                    payload=payload,
                    verification_status=verdict.status,
                    verification_attempts=verdict.attempts,
                    verifier_note=verdict.note,
                )
            )
            if verdict.status == "dropped":
                dropped_notes.append(verdict.note or "unsupported")

        summary = {
            "items_total": len(payloads),
            "items_dropped": len(dropped_notes),
            "notes": dropped_notes,
        }
        # Run-level disclosures the agent recorded in ctx.notes. They are
        # stored here, never in an output item, so the grounding verifier
        # never judges them as facts. `empty_message` becomes the run's
        # notice when no item survives verification (whether the agent
        # returned nothing or the verifier dropped everything).
        if ctx.notes:
            summary["agent_notes"] = ctx.notes
            empty_message = ctx.notes.get("empty_message")
            if empty_message and len(dropped_notes) == len(payloads):
                summary["notice"] = str(empty_message)
        run.verification_summary = summary
        run.status = "succeeded"
        run.finished_at = datetime.utcnow()
        db.commit()
    except Exception as exc:
        db.rollback()
        run.status = "failed"
        run.error = str(exc)
        run.finished_at = datetime.utcnow()
        db.commit()
        logger.exception("Agent run %s (%s) failed", run.id, run.agent_id)
        return run

    # Outside the try: the run already succeeded, and a problem requesting
    # its dependents must not retroactively mark it failed.
    try:
        propagate_upstream_update(db, run.agent_id, skip=skip_propagation)
    except Exception:
        db.rollback()
        logger.exception("Propagating update from run %s failed", run.id)
    return run

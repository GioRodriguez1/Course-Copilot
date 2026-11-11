import { ChevronDown, ChevronRight, RefreshCw } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";
import { SourceRefs } from "../archetypes/SourceRefs";
import {
  api,
  ApiError,
  type AgentRun,
  type AgentSummary,
  type OutputItem,
  type SourceRef,
  type ToolCallTrace,
} from "../lib/api";
import { isSecretPath, redactText, redactValue, safeToolResult, HIDDEN_FILE } from "../lib/redact";

/**
 * Assignment Tracker page (T5).
 *
 * One card per assignment the Repo Progress agent tracked: its status, due
 * date, what the repository shows, and the tool results that status is
 * grounded in. Expanding a card shows the run's tool-call trace
 * (GET /api/runs/{id}/tool-calls), with the steps the card cites marked.
 * "Check now" forces a fresh run — the agent isn't cacheable anyway, but
 * `force` makes the intent explicit and survives a manifest change.
 *
 * Everything that came out of a repo tool is passed through lib/redact
 * before it is shown: tool output is raw repository text and may contain a
 * committed secret.
 */

export const AGENT = "repo_progress_agent";
const DONE = new Set(["succeeded", "failed"]);
const RUN_WAIT_MS = 5 * 60_000;

const card =
  "rounded-xl border border-slate-200 bg-white p-4 shadow-sm dark:border-slate-800 dark:bg-slate-900";
const button =
  "inline-flex items-center gap-1.5 rounded-md bg-slate-900 px-3 py-1.5 text-sm text-white hover:bg-slate-700 disabled:opacity-50 dark:bg-white dark:text-slate-900 dark:hover:bg-slate-200";
const subtleButton =
  "rounded-md border border-slate-300 px-2 py-1 text-xs hover:bg-slate-100 disabled:opacity-50 dark:border-slate-700 dark:hover:bg-slate-800";
const banner = {
  error:
    "rounded border border-red-200 bg-red-50 p-3 text-sm text-red-700 dark:border-red-900 dark:bg-red-950/40 dark:text-red-300",
  warn: "rounded border border-amber-200 bg-amber-50 p-3 text-sm text-amber-800 dark:border-amber-900 dark:bg-amber-950/40 dark:text-amber-300",
};

const STATES: Record<string, { label: string; style: string }> = {
  on_track: {
    label: "On track",
    style: "bg-emerald-100 text-emerald-700 dark:bg-emerald-900/50 dark:text-emerald-300",
  },
  done: { label: "Done", style: "bg-sky-100 text-sky-700 dark:bg-sky-900/50 dark:text-sky-300" },
  at_risk: {
    label: "At risk",
    style: "bg-amber-100 text-amber-700 dark:bg-amber-900/50 dark:text-amber-300",
  },
  behind: { label: "Behind", style: "bg-red-100 text-red-700 dark:bg-red-900/50 dark:text-red-300" },
};

const CALL_STATUS: Record<string, string> = {
  ok: "bg-emerald-100 text-emerald-700 dark:bg-emerald-900/50 dark:text-emerald-300",
  refused: "bg-amber-100 text-amber-700 dark:bg-amber-900/50 dark:text-amber-300",
  not_allowed: "bg-red-100 text-red-700 dark:bg-red-900/50 dark:text-red-300",
  error: "bg-red-100 text-red-700 dark:bg-red-900/50 dark:text-red-300",
};

// --- payload helpers -------------------------------------------------------------

interface CitedResult {
  step: number;
  tool: string;
  args: Record<string, unknown>;
  result: unknown;
}

interface Evidence {
  repository?: string;
  head_commit?: string;
  tool_results: CitedResult[];
}

/** The repo evidence the agent attached to an item (its first evidence ref). */
export function evidenceOf(item: OutputItem): Evidence | null {
  for (const ref of item.payload.source_refs ?? []) {
    const ev = ref.evidence as Record<string, unknown> | undefined;
    if (ev && Array.isArray(ev.tool_results)) {
      return {
        repository: typeof ev.repository === "string" ? ev.repository : undefined,
        head_commit: typeof ev.head_commit === "string" ? ev.head_commit : undefined,
        tool_results: (ev.tool_results as CitedResult[]).filter(
          (r) => r && typeof r.step === "number",
        ),
      };
    }
  }
  return null;
}

/** Source refs with every tool result made safe to show. */
function safeRefs(refs: SourceRef[]): SourceRef[] {
  return refs.map((ref) => {
    if (!ref.evidence) return redactValue(ref);
    const ev = ref.evidence as Record<string, unknown>;
    const results = Array.isArray(ev.tool_results)
      ? (ev.tool_results as CitedResult[]).map((r) => ({
          ...redactValue(r),
          result: safeToolResult(r.args, r.result),
        }))
      : ev.tool_results;
    return { ...redactValue(ref), evidence: { ...redactValue(ev), tool_results: results } };
  });
}

/**
 * Split a run's trace into one segment per tool loop. The agent runs one
 * loop per repository and each loop numbers its steps from 1, so rows are
 * put back in insertion order (id) and a new segment starts whenever the
 * step number stops increasing.
 */
export function traceSegments(calls: ToolCallTrace[]): ToolCallTrace[][] {
  const segments: ToolCallTrace[][] = [];
  for (const call of [...calls].sort((a, b) => a.id - b.id)) {
    const current = segments[segments.length - 1];
    if (!current || call.step <= current[current.length - 1].step) segments.push([call]);
    else current.push(call);
  }
  return segments;
}

/** The segment whose successful calls match every step this item cites
 * (step number and tool name); the whole trace when none matches. */
export function traceFor(calls: ToolCallTrace[], cited: CitedResult[]): ToolCallTrace[] {
  const segments = traceSegments(calls);
  if (segments.length <= 1 || cited.length === 0) return segments.flat();
  const match = segments.find((segment) =>
    cited.every((c) =>
      segment.some((row) => row.step === c.step && row.name === c.tool && row.status === "ok"),
    ),
  );
  return match ?? segments.flat();
}

function errorMessage(e: unknown): string {
  if (e instanceof ApiError) return e.detail ?? e.message;
  return e instanceof Error ? e.message : String(e);
}

function formatTime(iso: string | null | undefined): string {
  if (!iso) return "unknown time";
  // The backend sends naive UTC timestamps.
  const date = new Date(/[zZ]|[+-]\d\d:?\d\d$/.test(iso) ? iso : `${iso}Z`);
  return isNaN(date.getTime()) ? iso : date.toLocaleString();
}

function compactArgs(args: Record<string, unknown>): string {
  const entries = Object.entries(redactValue(args ?? {}));
  if (entries.length === 0) return "";
  return entries.map(([k, v]) => `${k}=${typeof v === "string" ? v : JSON.stringify(v)}`).join(", ");
}

function previewOf(call: ToolCallTrace): string {
  if (call.status === "ok" && isSecretPath(call.args?.path)) return HIDDEN_FILE;
  return redactText(call.result_preview);
}

function resultText(result: unknown): string {
  return typeof result === "string" ? result : JSON.stringify(result, null, 1);
}

// --- page ------------------------------------------------------------------------

interface PageData {
  summary: AgentSummary | null;
  run: AgentRun | null; // the run whose verified output is shown
  items: OutputItem[];
}

type TraceState =
  | { status: "loading" }
  | { status: "loaded"; calls: ToolCallTrace[] }
  | { status: "error"; error: string };

export function AssignmentTracker({ pollMs = 1500 }: { pollMs?: number }) {
  const [data, setData] = useState<PageData | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [checking, setChecking] = useState(false);
  const [checkError, setCheckError] = useState<string | null>(null);
  const [expanded, setExpanded] = useState<Set<number>>(new Set());
  const [traces, setTraces] = useState<Record<number, TraceState>>({});
  const mounted = useRef(true);

  const load = useCallback(async (): Promise<PageData | null> => {
    try {
      const [agents, output] = await Promise.all([api.agents(), api.agentOutput(AGENT)]);
      const next: PageData = {
        summary: agents.find((a) => a.manifest.agent_id === AGENT) ?? null,
        run: output.run,
        items: [...output.items].sort((a, b) => a.position - b.position),
      };
      if (mounted.current) {
        setData(next);
        setLoadError(null);
      }
      return next;
    } catch (e) {
      if (mounted.current) setLoadError(errorMessage(e));
      return null;
    }
  }, []);

  /** Poll a run until it finishes (or we give up waiting), then reload. */
  const follow = useCallback(
    async (start: AgentRun) => {
      setChecking(true);
      setCheckError(null);
      try {
        let run = start;
        const deadline = Date.now() + RUN_WAIT_MS;
        while (!DONE.has(run.status) && Date.now() < deadline && mounted.current) {
          await new Promise((resolve) => setTimeout(resolve, pollMs));
          run = await api.run(run.id);
        }
        if (!mounted.current) return;
        if (run.status === "failed")
          setCheckError(`The check failed: ${run.error ?? "no error message was recorded"}`);
        else if (!DONE.has(run.status))
          setCheckError("The check is still running. Results will appear when you reload.");
      } catch (e) {
        if (mounted.current) setCheckError(`Couldn't follow the check: ${errorMessage(e)}`);
      } finally {
        if (mounted.current) {
          setChecking(false);
          setExpanded(new Set());
          await load();
        }
      }
    },
    [load, pollMs],
  );

  useEffect(() => {
    mounted.current = true;
    load().then((first) => {
      // A check started elsewhere (or before a reload) is still running:
      // keep the button busy and pick up its results when it ends.
      const latest = first?.summary?.latest_run;
      if (latest && !DONE.has(latest.status) && mounted.current) follow(latest);
    });
    return () => {
      mounted.current = false;
    };
  }, [load, follow]);

  async function checkNow() {
    setChecking(true);
    setCheckError(null);
    let run: AgentRun;
    try {
      run = await api.triggerRun(AGENT, undefined, true);
    } catch (e) {
      if (mounted.current) {
        setChecking(false);
        setCheckError(`Couldn't start a check: ${errorMessage(e)}`);
      }
      return;
    }
    await follow(run);
  }

  async function loadTrace(runId: number) {
    setTraces((prev) => ({ ...prev, [runId]: { status: "loading" } }));
    try {
      const calls = await api.toolCalls(runId);
      if (mounted.current) setTraces((prev) => ({ ...prev, [runId]: { status: "loaded", calls } }));
    } catch (e) {
      if (mounted.current)
        setTraces((prev) => ({ ...prev, [runId]: { status: "error", error: errorMessage(e) } }));
    }
  }

  function toggle(itemId: number) {
    const opening = !expanded.has(itemId);
    setExpanded((prev) => {
      const next = new Set(prev);
      if (opening) next.add(itemId);
      else next.delete(itemId);
      return next;
    });
    // One trace per run, fetched the first time any card is opened.
    if (opening && data?.run && !traces[data.run.id]) loadTrace(data.run.id);
  }

  const run = data?.run ?? null;
  const latest = data?.summary?.latest_run ?? null;
  const summary = run?.verification_summary;
  const agentNotes = summary?.agent_notes ?? {};
  const notes = Array.isArray(agentNotes.repo_progress)
    ? (agentNotes.repo_progress as unknown[]).map((n) => redactText(String(n)))
    : [];

  // Why what's on screen may be out of date.
  const staleReasons: string[] = [];
  if (run) {
    if (latest && latest.status === "failed" && latest.id !== run.id)
      staleReasons.push(
        `The most recent check failed${latest.error ? ` (${redactText(latest.error)})` : ""}; these results are from an earlier check.`,
      );
    if (data?.summary?.stale)
      staleReasons.push(
        "Deadlines or repository resources changed since this check. Press Check now to refresh.",
      );
    if (notes.some((n) => /last fetched copy/i.test(n)))
      staleReasons.push(
        "The repository couldn't be updated, so this check used the last fetched copy.",
      );
  }

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <h1 className="text-2xl font-semibold">Assignment Tracker</h1>
          <p className="text-sm text-slate-600 dark:text-slate-400">
            Whether your project repository is on track for each upcoming deadline, based on the
            commits and files the Repo Progress agent inspected.
          </p>
          {run && (
            <p className="mt-1 text-xs text-slate-500 dark:text-slate-400">
              Last checked {formatTime(run.finished_at ?? run.created_at)}
            </p>
          )}
        </div>
        <button
          className={button}
          onClick={checkNow}
          disabled={checking || data === null}
          title="Inspect the repository again now (forces a fresh run)"
        >
          <RefreshCw size={14} aria-hidden="true" className={checking ? "animate-spin" : ""} />
          {checking ? "Checking…" : "Check now"}
        </button>
      </div>

      {checking && (
        <p role="status" className="text-sm text-slate-500 dark:text-slate-400">
          Inspecting the repository… this can take a minute.
        </p>
      )}
      {loadError && (
        <div role="alert" className={`${banner.error} flex items-center justify-between gap-3`}>
          <span>Couldn't load the tracker: {loadError}</span>
          <button className={subtleButton} onClick={() => load()}>
            Retry
          </button>
        </div>
      )}
      {checkError && (
        <div role="alert" className={banner.error}>
          {redactText(checkError)}
        </div>
      )}
      {staleReasons.length > 0 && (
        <div className={banner.warn} aria-label="Stale results">
          <p className="font-medium">These results may be out of date.</p>
          <ul className="mt-1 list-disc pl-5">
            {staleReasons.map((r) => (
              <li key={r}>{r}</li>
            ))}
          </ul>
        </div>
      )}

      {data === null && !loadError && (
        <p className="text-sm text-slate-500 dark:text-slate-400">Loading assignments…</p>
      )}

      {data !== null && (
        <EmptyState data={data} latest={latest} checking={checking} />
      )}

      {data !== null && data.items.length > 0 && run && (
        <ul className="space-y-3" aria-label="Tracked assignments">
          {data.items.map((item) => (
            <li key={item.id}>
              <AssignmentCard
                item={item}
                open={expanded.has(item.id)}
                onToggle={() => toggle(item.id)}
                trace={traces[run.id]}
                onRetryTrace={() => loadTrace(run.id)}
              />
            </li>
          ))}
        </ul>
      )}

      {(notes.length > 0 || (summary?.items_dropped ?? 0) > 0) && (
        <section className="rounded bg-slate-100 p-3 text-xs text-slate-600 dark:bg-slate-800/60 dark:text-slate-300">
          <h2 className="mb-1 font-medium">About this check</h2>
          <ul className="list-disc pl-5">
            {summary && summary.items_dropped > 0 && (
              <li>
                {summary.items_dropped} of {summary.items_total} assessments failed grounding
                verification and were left out.
              </li>
            )}
            {notes.map((n) => (
              <li key={n}>{n}</li>
            ))}
          </ul>
        </section>
      )}
    </div>
  );
}

function EmptyState({
  data,
  latest,
  checking,
}: {
  data: PageData;
  latest: AgentRun | null;
  checking: boolean;
}) {
  if (data.items.length > 0 || checking) return null;
  if (!data.run) {
    if (latest?.status === "failed")
      return (
        <div className={banner.error}>
          The last check failed: {redactText(latest.error ?? "no error message was recorded")}
        </div>
      );
    return (
      <div className={`${card} text-sm text-slate-600 dark:text-slate-300`}>
        No check has run yet. Make sure your team's repository is added on the Resources page and
        tagged <code>project-code</code>, then press <strong>Check now</strong>.
      </div>
    );
  }
  const summary = data.run.verification_summary;
  const message =
    summary?.notice ??
    (typeof summary?.agent_notes?.empty_message === "string"
      ? summary.agent_notes.empty_message
      : null) ??
    "The last check found no assignment status it could ground in the repository.";
  return (
    <div className={`${card} text-sm text-slate-600 dark:text-slate-300`}>
      {redactText(message)}
    </div>
  );
}

function AssignmentCard({
  item,
  open,
  onToggle,
  trace,
  onRetryTrace,
}: {
  item: OutputItem;
  open: boolean;
  onToggle: () => void;
  trace: TraceState | undefined;
  onRetryTrace: () => void;
}) {
  const p = item.payload;
  const label = String(p.label ?? "");
  const state = String(p.state ?? "");
  const badge = STATES[state];
  const dueDate = typeof p.due_date === "string" ? p.due_date : null;
  const evidence = evidenceOf(item);
  const cited = evidence?.tool_results ?? [];
  const scheduleRef = (p.source_refs ?? []).find((r) => !r.evidence && r.excerpt);
  const detailsId = `assignment-${item.id}-details`;

  return (
    <article className={card} aria-label={label}>
      <header className="flex flex-wrap items-center gap-2">
        <h2 className="font-semibold">{label}</h2>
        <span
          className={`rounded-full px-2 py-0.5 text-xs ${
            badge?.style ?? "bg-slate-100 text-slate-600 dark:bg-slate-800 dark:text-slate-300"
          }`}
        >
          {badge?.label ?? state}
        </span>
        {dueDate && (
          <span className="ml-auto text-sm text-slate-500 dark:text-slate-400">Due {dueDate}</span>
        )}
      </header>

      <p className="mt-2 text-sm text-slate-700 dark:text-slate-300">
        {redactText(String(p.detail ?? ""))}
      </p>

      {evidence && (
        <div className="mt-2 text-xs text-slate-500 dark:text-slate-400">
          <span className="font-medium">Evidence:</span>{" "}
          {cited.map((c, i) => (
            <span key={c.step}>
              {i > 0 && "; "}
              step {c.step} · {c.tool}
              {compactArgs(c.args) && ` (${compactArgs(c.args)})`}
            </span>
          ))}
          {evidence.head_commit && (
            <span>
              {" "}
              — at commit <code>{evidence.head_commit.slice(0, 8)}</code>
            </span>
          )}
        </div>
      )}
      {scheduleRef && (
        <p className="mt-1 text-xs italic text-slate-500 dark:text-slate-400">
          Schedule: “{redactText(scheduleRef.excerpt ?? "")}”
        </p>
      )}
      <SourceRefs refs={safeRefs(p.source_refs ?? [])} />

      <button
        className="mt-3 inline-flex items-center gap-1 text-sm text-slate-600 hover:text-slate-900 dark:text-slate-300 dark:hover:text-white"
        aria-expanded={open}
        aria-controls={detailsId}
        onClick={onToggle}
      >
        {open ? <ChevronDown size={14} aria-hidden="true" /> : <ChevronRight size={14} aria-hidden="true" />}
        {open ? "Hide details" : "Show details"}
      </button>

      {open && (
        <div id={detailsId} className="mt-2 space-y-3 border-t border-slate-100 pt-3 dark:border-slate-800">
          {cited.length > 0 && (
            <section>
              <h3 className="mb-1 text-sm font-medium">What the cited tool calls returned</h3>
              <ul className="space-y-2">
                {cited.map((c) => (
                  <li key={c.step}>
                    <p className="text-xs text-slate-500 dark:text-slate-400">
                      Step {c.step} · {c.tool}
                      {compactArgs(c.args) && ` (${compactArgs(c.args)})`}
                    </p>
                    <pre className="max-h-48 overflow-auto whitespace-pre-wrap rounded bg-slate-50 p-2 text-xs dark:bg-slate-800">
                      {resultText(safeToolResult(c.args, c.result))}
                    </pre>
                  </li>
                ))}
              </ul>
            </section>
          )}
          <TraceView trace={trace} cited={cited} onRetry={onRetryTrace} />
        </div>
      )}
    </article>
  );
}

function TraceView({
  trace,
  cited,
  onRetry,
}: {
  trace: TraceState | undefined;
  cited: CitedResult[];
  onRetry: () => void;
}) {
  if (!trace || trace.status === "loading")
    return <p className="text-xs text-slate-500">Loading tool-call trace…</p>;
  if (trace.status === "error")
    return (
      <div role="alert" className="flex items-center gap-2 text-xs text-red-600 dark:text-red-400">
        <span>Couldn't load the tool-call trace: {trace.error}</span>
        <button className={subtleButton} onClick={onRetry}>
          Retry
        </button>
      </div>
    );
  const rows = traceFor(trace.calls, cited);
  if (rows.length === 0)
    return <p className="text-xs text-slate-500">This run made no tool calls.</p>;
  const citedSteps = new Set(cited.map((c) => c.step));
  return (
    <section>
      <h3 className="mb-1 text-sm font-medium">Tool-call trace</h3>
      <ol className="space-y-1.5" aria-label="Tool-call trace">
        {rows.map((call) => (
          <li
            key={call.id}
            className="rounded border border-slate-100 p-2 text-xs dark:border-slate-800"
          >
            <div className="flex flex-wrap items-center gap-2">
              <span className="font-mono">
                #{call.step} {redactText(call.name)}({compactArgs(call.args)})
              </span>
              <span className={`rounded-full px-1.5 py-0.5 ${CALL_STATUS[call.status] ?? ""}`}>
                {call.status}
              </span>
              {call.status === "ok" && citedSteps.has(call.step) && (
                <span className="rounded-full bg-blue-100 px-1.5 py-0.5 text-blue-700 dark:bg-blue-900/50 dark:text-blue-300">
                  cited
                </span>
              )}
            </div>
            {call.result_preview && (
              <pre className="mt-1 whitespace-pre-wrap break-all text-slate-600 dark:text-slate-300">
                {previewOf(call)}
              </pre>
            )}
          </li>
        ))}
      </ol>
    </section>
  );
}

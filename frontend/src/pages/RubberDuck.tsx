import { Lightbulb } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { SourceRefs } from "../archetypes/SourceRefs";
import { api, type AgentRun, type OutputItem, type SourceRef } from "../lib/api";

/**
 * Rubber Duck page (T8, docs/custom-agent.md).
 *
 * Pick a lecture (or search a topic) → pick a topic from its outline →
 * explain it → see each point marked correct / missing / misconception,
 * with a hint for every gap → revise and re-check → reveal the cited
 * correct point → move on to the next topic in slide order.
 *
 * Uses only the generic run API: POST a run, poll it, read the agent's
 * verified output. One run at a time.
 */

const AGENT = "rubber_duck_agent";
const CHECKING = "Checking your explanation…";
const MATERIAL_TAGS = ["slides", "personal-notes", "reading"];

const card =
  "rounded-lg border border-slate-200 bg-white p-4 dark:border-slate-800 dark:bg-slate-900";
const button =
  "rounded-md bg-slate-900 px-3 py-1.5 text-sm text-white hover:bg-slate-700 disabled:opacity-50 dark:bg-white dark:text-slate-900 dark:hover:bg-slate-200";
const subtleButton =
  "rounded-md border border-slate-300 px-3 py-1.5 text-sm hover:bg-slate-100 disabled:opacity-50 dark:border-slate-700 dark:hover:bg-slate-800";
const input =
  "rounded-md border border-slate-300 bg-white px-2 py-1.5 text-sm dark:border-slate-700 dark:bg-slate-950";

const stateStyles: Record<string, string> = {
  correct: "bg-emerald-100 text-emerald-700 dark:bg-emerald-900/50 dark:text-emerald-300",
  missing: "bg-amber-100 text-amber-700 dark:bg-amber-900/50 dark:text-amber-300",
  misconception: "bg-red-100 text-red-700 dark:bg-red-900/50 dark:text-red-300",
};

interface Topic {
  label: string;
  detail: string;
  source_refs: SourceRef[];
}

interface Result {
  items: OutputItem[];
  notes: Record<string, unknown>;
  notice: string | null;
  dropped: number; // dropped by the harness's own verification pass
}

/** Start a run, wait for it, and return its verified output. */
async function runDuck(payload: Record<string, unknown>, pollMs: number): Promise<Result> {
  let run: AgentRun = await api.triggerRun(AGENT, payload);
  while (run.status !== "succeeded" && run.status !== "failed") {
    await new Promise((resolve) => setTimeout(resolve, pollMs));
    run = await api.run(run.id);
  }
  if (run.status === "failed") throw new Error(run.error ?? "The run failed.");
  const output = await api.agentOutput(AGENT);
  const expected = run.reused_run_id ?? run.id;
  if (!output.run || output.run.id !== expected) {
    throw new Error("Another Rubber Duck run finished first. Please try again.");
  }
  const summary = output.run.verification_summary;
  return {
    items: [...output.items].sort((a, b) => a.position - b.position),
    notes: summary?.agent_notes ?? {},
    notice: summary?.notice ?? null,
    dropped: summary?.items_dropped ?? 0,
  };
}

const words = (text: string) => (text.toLowerCase().match(/[a-z0-9]+/g) ?? []).join(" ");

/** Sentences of the explanation that no feedback point quotes. */
export function uncheckedSentences(explanation: string, quotes: string[]): Set<number> {
  const quoted = quotes.flatMap((q) => q.split(/\.{3}|…/)).map(words).filter(Boolean);
  const out = new Set<number>();
  splitSentences(explanation).forEach((sentence, i) => {
    const w = words(sentence);
    if (w && !quoted.some((q) => w.includes(q) || q.includes(w))) out.add(i);
  });
  return out;
}

function splitSentences(text: string): string[] {
  return text.match(/[^.!?\n]+[.!?]*\s*/g) ?? [];
}

const toTopic = (item: OutputItem): Topic => ({
  label: String(item.payload.label ?? ""),
  detail: String(item.payload.detail ?? ""),
  source_refs: item.payload.source_refs,
});

export function RubberDuck({ pollMs = 1500 }: { pollMs?: number }) {
  const [lectures, setLectures] = useState<number[]>([]);
  const [lecture, setLecture] = useState<number | null>(null);
  const [query, setQuery] = useState("");
  const [outline, setOutline] = useState<Topic[]>([]);
  const [outlineNotice, setOutlineNotice] = useState<string | null>(null);
  const [topic, setTopic] = useState<Topic | null>(null);
  const [explanation, setExplanation] = useState("");
  const [checked, setChecked] = useState("");
  const [feedback, setFeedback] = useState<Result | null>(null);
  const [revealed, setRevealed] = useState<Set<number>>(new Set());
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const mounted = useRef(true);

  useEffect(() => {
    mounted.current = true;
    api
      .resources()
      .then((resources) => {
        const numbers = new Set<number>();
        for (const r of resources)
          for (const item of r.items) {
            const n = Number(item.meta?.lecture_number);
            if (item.tags.some((t) => MATERIAL_TAGS.includes(t)) && Number.isInteger(n))
              numbers.add(n);
          }
        if (mounted.current) setLectures([...numbers].sort((a, b) => a - b));
      })
      .catch(() => mounted.current && setLectures([]));
    return () => {
      mounted.current = false;
    };
  }, []);

  async function go<T>(label: string, work: () => Promise<T>): Promise<T | undefined> {
    setBusy(label);
    setError(null);
    try {
      return await work();
    } catch (e) {
      if (mounted.current) setError(e instanceof Error ? e.message : String(e));
      return undefined;
    } finally {
      if (mounted.current) setBusy(null);
    }
  }

  function chooseTopic(next: Topic | null) {
    setTopic(next);
    setExplanation("");
    setChecked("");
    setFeedback(null);
    setRevealed(new Set());
  }

  async function loadOutline(payload: Record<string, unknown>) {
    chooseTopic(null);
    const result = await go("Finding topics…", () =>
      runDuck({ mode: "outline", ...payload }, pollMs),
    );
    if (!result || !mounted.current) return;
    setOutline(result.items.map(toTopic));
    setOutlineNotice(result.items.length ? null : result.notice ?? "No topics found.");
  }

  async function check() {
    if (!topic || !explanation.trim()) return;
    const text = explanation.trim();
    const payload: Record<string, unknown> = {
      mode: "evaluate",
      concept: topic.label,
      explanation: text,
    };
    if (lecture !== null) payload.lecture = lecture;
    const result = await go(CHECKING, () => runDuck(payload, pollMs));
    if (!result || !mounted.current) return;
    setFeedback(result);
    setChecked(text);
    setRevealed(new Set());
  }

  const index = topic ? outline.findIndex((t) => t.label === topic.label) : -1;
  const nextTopic = index >= 0 ? outline[index + 1] ?? null : null;
  const gaps = feedback?.items.filter((i) => i.payload.state !== "correct") ?? [];
  const allRevealed = gaps.every((g) => revealed.has(g.id));

  return (
    <div className="space-y-4">
      <div>
        <h1 className="text-xl font-semibold">Rubber Duck</h1>
        <p className="text-sm text-slate-600 dark:text-slate-400">
          Explain a topic in your own words. Each point is checked against your course
          materials, with a hint for anything missing or wrong.
        </p>
      </div>

      <section className={card}>
        <div className="flex flex-wrap items-end gap-3">
          <label className="text-sm">
            <span className="mb-1 block font-medium">Lecture</span>
            <select
              aria-label="Lecture"
              className={input}
              value={lecture ?? ""}
              onChange={(e) => setLecture(e.target.value === "" ? null : Number(e.target.value))}
            >
              <option value="">Choose…</option>
              {lectures.map((n) => (
                <option key={n} value={n}>
                  Lecture {n}
                </option>
              ))}
            </select>
          </label>
          <button
            className={button}
            disabled={lecture === null || busy !== null}
            onClick={() => loadOutline({ lecture })}
          >
            Show topics
          </button>
          <span className="text-sm text-slate-500">or</span>
          <form
            className="flex gap-2"
            onSubmit={(e) => {
              e.preventDefault();
              if (query.trim()) {
                setLecture(null);
                loadOutline({ query: query.trim() });
              }
            }}
          >
            <input
              aria-label="Search a topic"
              className={input}
              placeholder="Search a topic, e.g. queues"
              value={query}
              onChange={(e) => setQuery(e.target.value)}
            />
            <button className={subtleButton} disabled={!query.trim() || busy !== null}>
              Search
            </button>
          </form>
        </div>
        {lectures.length === 0 && (
          <p className="mt-2 text-xs text-slate-500">
            No slides, notes or readings have a lecture number yet. You can still search a
            topic.
          </p>
        )}

        {outlineNotice && <p className="mt-3 text-sm text-amber-700">{outlineNotice}</p>}
        {outline.length > 0 && (
          <ol className="mt-3 flex flex-wrap gap-2" aria-label="Topics in slide order">
            {outline.map((t, i) => (
              <li key={t.label}>
                <button
                  onClick={() => chooseTopic(t)}
                  className={`rounded-full border px-3 py-1 text-sm ${
                    topic?.label === t.label
                      ? "border-slate-900 bg-slate-900 text-white dark:border-white dark:bg-white dark:text-slate-900"
                      : "border-slate-300 hover:bg-slate-100 dark:border-slate-700 dark:hover:bg-slate-800"
                  }`}
                >
                  {i + 1}. {t.label}
                </button>
              </li>
            ))}
          </ol>
        )}
      </section>

      {busy && (
        <p role="status" className="text-sm text-slate-500">
          {busy}
        </p>
      )}
      {error && (
        <p role="alert" className="text-sm text-red-600">
          {error}
        </p>
      )}

      {topic && (
        <section className={card}>
          <h2 className="mb-2 font-semibold">Explain: {topic.label}</h2>
          <textarea
            aria-label="Your explanation"
            className={`${input} h-32 w-full`}
            placeholder={`Explain ${topic.label} as if teaching a rubber duck…`}
            value={explanation}
            onChange={(e) => setExplanation(e.target.value)}
          />
          <div className="mt-2 flex gap-2">
            <button
              className={button}
              disabled={!explanation.trim() || busy !== null}
              onClick={check}
            >
              {busy === CHECKING ? "Checking…" : feedback ? "Re-check" : "Explain"}
            </button>
          </div>
        </section>
      )}

      {topic && feedback && (
        <Feedback
          result={feedback}
          explanation={checked}
          revealed={revealed}
          onReveal={(id) => setRevealed((prev) => new Set(prev).add(id))}
        />
      )}

      {topic && feedback && allRevealed && nextTopic && (
        <button className={subtleButton} onClick={() => chooseTopic(nextTopic)}>
          Explain <strong>{nextTopic.label}</strong> next?
        </button>
      )}
    </div>
  );
}

const plural = (n: number, one: string, many: string) => `${n} ${n === 1 ? one : many}`;

/**
 * Plain-language account of feedback points the duck found but isn't
 * showing, and why — instead of a bare "1 of 5 points could be verified".
 */
export function leftOutReasons(result: Result): string[] {
  const n = (key: string) => Number(result.notes[key] ?? 0) || 0;
  const badQuotes = Object.values(
    (result.notes.rejected_by_code as Record<string, number> | undefined) ?? {},
  ).reduce((a, b) => a + (Number(b) || 0), 0);
  const unsure = n("label_disagreements");
  const unsupported = Math.max(0, n("failed_precheck") - n("repaired")) + result.dropped;
  const reasons: string[] = [];
  if (badQuotes)
    reasons.push(
      `${plural(badQuotes, "point", "points")} quoted your materials or your explanation inaccurately.`,
    );
  if (unsure)
    reasons.push(
      `${plural(unsure, "point", "points")}: a second check couldn't agree whether you got ${
        unsure === 1 ? "it" : "them"
      } right, so the duck didn't guess.`,
    );
  if (unsupported)
    reasons.push(
      `${plural(unsupported, "point wasn't", "points weren't")} fully backed up by what your materials say.`,
    );
  return reasons;
}

function LeftOut({ result, considered }: { result: Result; considered: number }) {
  const hidden = considered - result.items.length;
  if (hidden <= 0) return null;
  const reasons = leftOutReasons(result);
  const unsure = Number(result.notes.label_disagreements ?? 0) > 0;
  return (
    <div className="rounded-md bg-slate-50 p-3 text-sm text-slate-600 dark:bg-slate-800/60 dark:text-slate-300">
      <p>
        The duck found {considered} points about your explanation and is showing the{" "}
        {result.items.length} it could confirm against your materials.{" "}
        {plural(hidden, "point was", "points were")} left out:
      </p>
      {reasons.length > 0 && (
        <ul className="mt-1 list-disc pl-5">
          {reasons.map((r) => (
            <li key={r}>{r}</li>
          ))}
        </ul>
      )}
      {unsure && (
        <p className="mt-1">
          Tip: say what each idea <em>is</em> or <em>does</em>, not just its name. A list of
          terms is hard to check.
        </p>
      )}
    </div>
  );
}

function Summary({ items }: { items: OutputItem[] }) {
  const count = (state: string) => items.filter((i) => i.payload.state === state).length;
  const correct = count("correct");
  const missing = count("missing");
  const wrong = count("misconception");
  return (
    <div className="mb-3 text-sm">
      <p className="font-medium">
        {correct} correct · {missing} missing · {wrong} {wrong === 1 ? "misconception" : "misconceptions"}
      </p>
      <p className="text-slate-500">
        {missing + wrong > 0
          ? "Each missing or wrong point has a hint. Try revising your explanation and click Re-check, or click Reveal to see what your materials say."
          : "No gaps found: your materials don't state anything about this topic that your explanation missed."}
      </p>
    </div>
  );
}

function Feedback({
  result,
  explanation,
  revealed,
  onReveal,
}: {
  result: Result;
  explanation: string;
  revealed: Set<number>;
  onReveal: (id: number) => void;
}) {
  const { items, notes, notice } = result;
  const considered = Number(notes.points_considered ?? items.length);
  const quotes = items.map((i) => String(i.payload.student_quote ?? "")).filter(Boolean);
  const unchecked = uncheckedSentences(explanation, quotes);
  const sentences = splitSentences(explanation);

  return (
    <section className={card} aria-label="Feedback">
      <h2 className="mb-2 font-semibold">Feedback</h2>
      {items.length > 0 && <Summary items={items} />}
      {items.length === 0 && (
        <p className="text-sm text-amber-700">{notice ?? "Nothing could be checked."}</p>
      )}
      <LeftOut result={result} considered={considered} />
      {items.length > 0 && <div className="mb-3" />}

      <ul className="space-y-3">
        {items.map((item) => {
          const state = String(item.payload.state ?? "");
          const quote = item.payload.student_quote as string | undefined;
          const hint = item.payload.hint as string | undefined;
          const isGap = state !== "correct";
          const shown = !isGap || revealed.has(item.id);
          return (
            <li key={item.id} className="border-b border-slate-100 pb-3 last:border-b-0 dark:border-slate-800">
              <div className="flex items-center gap-2">
                <span className="font-medium">{String(item.payload.label ?? "")}</span>
                <span className={`rounded-full px-2 py-0.5 text-xs ${stateStyles[state] ?? ""}`}>
                  {state}
                </span>
              </div>
              {quote && (
                <p className="mt-1 text-sm italic text-slate-600 dark:text-slate-300">
                  You wrote: “{quote}”
                </p>
              )}
              {hint && (
                <p className="mt-1 flex items-start gap-1.5 text-sm">
                  <Lightbulb
                    size={16}
                    aria-hidden="true"
                    className="mt-0.5 shrink-0 text-amber-500"
                  />
                  <span>Hint: {hint}</span>
                </p>
              )}
              {shown ? (
                <>
                  <p className="mt-1 text-sm text-slate-600 dark:text-slate-300">
                    {String(item.payload.detail ?? "")}
                  </p>
                  <SourceRefs refs={item.payload.source_refs} />
                </>
              ) : (
                <button className={`${subtleButton} mt-2`} onClick={() => onReveal(item.id)}>
                  Reveal
                </button>
              )}
            </li>
          );
        })}
      </ul>

      {unchecked.size > 0 && (
        <div className="mt-4 text-sm">
          <h3 className="mb-1 font-medium">Your explanation</h3>
          <p>
            {sentences.map((s, i) =>
              unchecked.has(i) ? (
                <span
                  key={i}
                  className="bg-slate-100 text-slate-500 dark:bg-slate-800"
                  title="Not checked against your materials"
                >
                  {s}
                </span>
              ) : (
                <span key={i}>{s}</span>
              ),
            )}
          </p>
          <p className="mt-1 text-xs text-slate-500">
            Greyed-out parts were not checked against your materials.
          </p>
        </div>
      )}
    </section>
  );
}

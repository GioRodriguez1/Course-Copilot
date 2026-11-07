import { CheckCircle2, Loader2, XCircle } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";
import { SourceRefs } from "../archetypes/SourceRefs";
import {
  api,
  type QuizAttempt,
  type QuizAttemptSummary,
  type QuizRun,
} from "../lib/api";

// Quiz page (T6): one free-text box → a quiz → take it → server-side score →
// review wrong answers with their cited source excerpts. Every attempt is
// saved by the backend (quiz_attempts / quiz_attempt_questions).

const DONE = new Set(["succeeded", "failed"]);
const EXAMPLE = "Quiz me on lectures 4 and 5 with 10 multiple choice questions";

type Stage =
  | { kind: "idle" }
  | { kind: "waiting"; run: QuizRun }
  | { kind: "taking"; run: QuizRun }
  | { kind: "empty"; run: QuizRun }
  | { kind: "review"; attempt: QuizAttempt; run?: QuizRun };

const card =
  "rounded-lg border border-slate-200 bg-white p-4 dark:border-slate-800 dark:bg-slate-900";
const primary =
  "rounded-md bg-slate-900 px-3 py-1.5 text-sm text-white hover:bg-slate-700 disabled:opacity-50 dark:bg-white dark:text-slate-900 dark:hover:bg-slate-200";
const secondary =
  "rounded-md border border-slate-300 px-3 py-1.5 text-sm hover:bg-slate-100 dark:border-slate-700 dark:hover:bg-slate-800";

const letter = (i: number) => String.fromCharCode(65 + i);

function errorText(err: unknown): string {
  if (err && typeof err === "object" && "detail" in err && err.detail) {
    return String(err.detail);
  }
  return err instanceof Error ? err.message : "Something went wrong.";
}

export function Quiz({ pollMs = 1500 }: { pollMs?: number }) {
  const [text, setText] = useState("");
  const [stage, setStage] = useState<Stage>({ kind: "idle" });
  const [answers, setAnswers] = useState<Record<number, number>>({});
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [history, setHistory] = useState<QuizAttemptSummary[]>([]);
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);

  const loadHistory = useCallback(() => {
    api
      .quizAttempts()
      .then(setHistory)
      .catch(() => setHistory([]));
  }, []);

  useEffect(() => {
    loadHistory();
    return () => {
      if (timer.current) clearTimeout(timer.current);
    };
  }, [loadHistory]);

  const settle = useCallback((run: QuizRun) => {
    if (!DONE.has(run.status)) {
      setStage({ kind: "waiting", run });
      return false;
    }
    setAnswers({});
    setStage(
      run.status === "succeeded" && run.questions.length > 0
        ? { kind: "taking", run }
        : { kind: "empty", run },
    );
    return true;
  }, []);

  const poll = useCallback(
    (runId: number) => {
      timer.current = setTimeout(async () => {
        try {
          const run = await api.quizRun(runId);
          if (!settle(run)) poll(runId);
        } catch (err) {
          setError(errorText(err));
          setStage({ kind: "idle" });
        }
      }, pollMs);
    },
    [pollMs, settle],
  );

  async function start(force = false) {
    const request = text.trim();
    if (!request) return;
    setError(null);
    setBusy(true);
    try {
      const run = await api.startQuiz(request, force);
      if (!settle(run)) poll(run.run_id);
    } catch (err) {
      setError(errorText(err));
    } finally {
      setBusy(false);
    }
  }

  async function submit(run: QuizRun) {
    setError(null);
    setBusy(true);
    try {
      const attempt = await api.submitQuiz(
        run.run_id,
        run.questions.map((q) => ({
          item_id: q.item_id,
          answer_index: answers[q.item_id] ?? null,
        })),
      );
      setStage({ kind: "review", attempt, run });
      loadHistory();
    } catch (err) {
      setError(errorText(err));
    } finally {
      setBusy(false);
    }
  }

  async function openAttempt(id: number) {
    setError(null);
    try {
      setStage({ kind: "review", attempt: await api.quizAttempt(id) });
    } catch (err) {
      setError(errorText(err));
    }
  }

  function reset() {
    if (timer.current) clearTimeout(timer.current);
    setStage({ kind: "idle" });
    setAnswers({});
  }

  return (
    <div className="space-y-4">
      <h1 className="text-xl font-semibold">Quiz</h1>

      <form
        className={card}
        onSubmit={(e) => {
          e.preventDefault();
          start();
        }}
      >
        <label htmlFor="quiz-request" className="mb-1 block text-sm font-medium">
          What do you want to be quizzed on?
        </label>
        <textarea
          id="quiz-request"
          value={text}
          onChange={(e) => setText(e.target.value)}
          placeholder={EXAMPLE}
          rows={2}
          maxLength={1000}
          className="w-full rounded-md border border-slate-300 bg-white p-2 text-sm dark:border-slate-700 dark:bg-slate-950"
        />
        <div className="mt-2 flex items-center gap-2">
          <button type="submit" className={primary} disabled={busy || !text.trim()}>
            Make my quiz
          </button>
          <span className="text-xs text-slate-500">
            Say the scope, how many questions, and multiple choice or true/false.
          </span>
        </div>
      </form>

      {error && (
        <div
          role="alert"
          className="rounded-md border border-red-300 bg-red-50 p-3 text-sm text-red-800 dark:border-red-900 dark:bg-red-950/50 dark:text-red-300"
        >
          {error}
        </div>
      )}

      {stage.kind === "waiting" && (
        <div className={`${card} flex items-center gap-2 text-sm`} role="status">
          <Loader2 size={16} className="animate-spin" />
          Writing and checking your questions against your notes…
        </div>
      )}

      {stage.kind === "empty" && (
        <EmptyQuiz run={stage.run} onRetry={() => start(true)} onReset={reset} />
      )}

      {stage.kind === "taking" && (
        <TakeQuiz
          run={stage.run}
          answers={answers}
          onAnswer={(id, i) => setAnswers((a) => ({ ...a, [id]: i }))}
          onSubmit={() => submit(stage.run)}
          busy={busy}
        />
      )}

      {stage.kind === "review" && (
        <Review attempt={stage.attempt} run={stage.run} onReset={reset} />
      )}

      <History history={history} onOpen={openAttempt} />
    </div>
  );
}

function Disclosures({ run }: { run: QuizRun }) {
  const verified = run.questions.length;
  const short = run.requested !== null && verified < run.requested && verified > 0;
  if (!short && run.adjustments.length === 0) return null;
  return (
    <div className="mb-3 space-y-1 rounded-md bg-amber-50 p-2 text-sm text-amber-900 dark:bg-amber-950/40 dark:text-amber-200">
      {short && (
        <p>
          {verified} of {run.requested} requested questions could be verified against
          your materials.
        </p>
      )}
      {run.adjustments.map((a) => (
        <p key={a}>{a}</p>
      ))}
    </div>
  );
}

function EmptyQuiz({
  run,
  onRetry,
  onReset,
}: {
  run: QuizRun;
  onRetry: () => void;
  onReset: () => void;
}) {
  const message =
    run.notice ??
    (run.status === "failed"
      ? `The quiz couldn't be made: ${run.error ?? "unknown error"}`
      : "No quiz: no questions could be verified for this request.");
  return (
    <div className={card}>
      <p className="text-sm" role="status">
        {message}
      </p>
      {run.adjustments.map((a) => (
        <p key={a} className="mt-1 text-sm text-slate-500">
          {a}
        </p>
      ))}
      <div className="mt-3 flex gap-2">
        <button className={secondary} onClick={onRetry}>
          Try again
        </button>
        <button className={secondary} onClick={onReset}>
          Change request
        </button>
      </div>
    </div>
  );
}

function TakeQuiz({
  run,
  answers,
  onAnswer,
  onSubmit,
  busy,
}: {
  run: QuizRun;
  answers: Record<number, number>;
  onAnswer: (itemId: number, index: number) => void;
  onSubmit: () => void;
  busy: boolean;
}) {
  const unanswered = run.questions.filter((q) => answers[q.item_id] === undefined).length;
  return (
    <form
      className={card}
      onSubmit={(e) => {
        e.preventDefault();
        onSubmit();
      }}
    >
      <Disclosures run={run} />
      <ol className="space-y-4">
        {run.questions.map((q, n) => (
          <li key={q.item_id}>
            <fieldset>
              <legend className="font-medium">
                {n + 1}. {q.question}
              </legend>
              <div className="mt-1 space-y-1">
                {q.choices.map((choice, i) => (
                  <label
                    key={i}
                    className="flex cursor-pointer items-center gap-2 rounded px-2 py-1 text-sm hover:bg-slate-50 dark:hover:bg-slate-800"
                  >
                    <input
                      type="radio"
                      name={`q-${q.item_id}`}
                      checked={answers[q.item_id] === i}
                      onChange={() => onAnswer(q.item_id, i)}
                    />
                    {letter(i)}. {choice}
                  </label>
                ))}
              </div>
            </fieldset>
          </li>
        ))}
      </ol>
      <div className="mt-4 flex items-center gap-3">
        <button type="submit" className={primary} disabled={busy}>
          Submit answers
        </button>
        {unanswered > 0 && (
          <span className="text-xs text-slate-500">
            {unanswered} unanswered — they'll count as wrong.
          </span>
        )}
      </div>
    </form>
  );
}

function Review({
  attempt,
  run,
  onReset,
}: {
  attempt: QuizAttempt;
  run?: QuizRun;
  onReset: () => void;
}) {
  const wrong = attempt.questions.filter((q) => !q.is_correct);
  return (
    <div className={card}>
      <div className="mb-3 flex items-baseline justify-between gap-4">
        <h2 className="text-lg font-semibold">
          Score: {attempt.score} / {attempt.total}
        </h2>
        <button className={secondary} onClick={onReset}>
          New quiz
        </button>
      </div>
      <p className="mb-3 text-sm text-slate-500">“{attempt.raw_request}”</p>
      {run && <Disclosures run={run} />}
      {wrong.length === 0 ? (
        <p className="text-sm">All correct. Nice work.</p>
      ) : (
        <h3 className="mb-2 text-sm font-medium">
          Review the {wrong.length} you missed:
        </h3>
      )}
      <ol className="space-y-3">
        {attempt.questions.map((q, n) => (
          <li
            key={n}
            className={`rounded-md border p-3 ${
              q.is_correct
                ? "border-emerald-200 dark:border-emerald-900"
                : "border-red-200 dark:border-red-900"
            }`}
          >
            <div className="flex items-start gap-2">
              {q.is_correct ? (
                <CheckCircle2 size={16} className="mt-0.5 shrink-0 text-emerald-600" />
              ) : (
                <XCircle size={16} className="mt-0.5 shrink-0 text-red-600" />
              )}
              <div className="min-w-0">
                <div className="font-medium">
                  {n + 1}. {q.question}
                </div>
                {q.is_correct ? (
                  <p className="text-sm text-slate-500">
                    {letter(q.correct_index)}. {q.choices[q.correct_index]}
                  </p>
                ) : (
                  <WrongAnswer q={q} />
                )}
              </div>
            </div>
          </li>
        ))}
      </ol>
    </div>
  );
}

function WrongAnswer({ q }: { q: QuizAttempt["questions"][number] }) {
  const yours =
    q.student_answer_index === null
      ? "not answered"
      : `${letter(q.student_answer_index)}. ${q.choices[q.student_answer_index] ?? ""}`;
  return (
    <div className="mt-1 space-y-1 text-sm">
      <p>
        <span className="text-slate-500">Your answer:</span> {yours}
      </p>
      <p>
        <span className="text-slate-500">Correct answer:</span>{" "}
        {letter(q.correct_index)}. {q.choices[q.correct_index]}
      </p>
      {q.topic && <p className="text-xs text-slate-500">Topic: {q.topic}</p>}
      {q.source_refs.map(
        (ref, i) =>
          ref.excerpt && (
            <blockquote
              key={i}
              className="border-l-4 border-blue-300 bg-blue-50 p-2 italic dark:border-blue-800 dark:bg-blue-950/50"
            >
              “{ref.excerpt}”
            </blockquote>
          ),
      )}
      <SourceRefs refs={q.source_refs} />
    </div>
  );
}

function History({
  history,
  onOpen,
}: {
  history: QuizAttemptSummary[];
  onOpen: (id: number) => void;
}) {
  if (history.length === 0) return null;
  return (
    <section className={card}>
      <h2 className="mb-2 text-sm font-medium">Past attempts</h2>
      <ul className="divide-y divide-slate-100 dark:divide-slate-800">
        {history.map((h) => (
          <li key={h.id}>
            <button
              className="flex w-full items-center justify-between gap-4 py-1.5 text-left text-sm hover:underline"
              onClick={() => onOpen(h.id)}
            >
              <span className="truncate">{h.raw_request}</span>
              <span className="shrink-0 text-slate-500">
                {h.score} / {h.total}
              </span>
            </button>
          </li>
        ))}
      </ul>
    </section>
  );
}

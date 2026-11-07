import { cleanup, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { QuizAttempt, QuizRun } from "../lib/api";
import { fakeFetch, type Reply } from "../test/fakeFetch";
import { Quiz } from "./Quiz";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

const QUESTIONS = [
  {
    item_id: 11,
    question: "What does push do?",
    choices: ["adds to top", "removes", "sorts", "copies"],
    topic: "stacks",
    source_refs: [{ resource_item_id: 4, excerpt: "push adds to the top" }],
  },
  {
    item_id: 12,
    question: "What does dequeue do?",
    choices: ["adds", "removes the front", "sorts", "peeks"],
    topic: "queues",
    source_refs: [{ resource_item_id: 5, excerpt: "dequeue removes the front" }],
  },
];

function run(overrides: Partial<QuizRun> = {}): QuizRun {
  return {
    run_id: 7,
    status: "succeeded",
    from_cache: false,
    request_text: "quiz me",
    requested: 2,
    adjustments: [],
    notice: null,
    error: null,
    items_dropped: 0,
    questions: QUESTIONS,
    ...overrides,
  };
}

const ATTEMPT: QuizAttempt = {
  id: 3,
  run_id: 7,
  raw_request: "quiz me on stacks and queues",
  resolved_scope: { scope: "stacks and queues" },
  score: 1,
  total: 2,
  completed_at: "2026-11-07T12:00:00",
  questions: [
    { ...QUESTIONS[0], correct_index: 0, student_answer_index: 0, is_correct: true },
    { ...QUESTIONS[1], correct_index: 1, student_answer_index: 3, is_correct: false },
  ],
};

/** Route the quiz API; `poll` replies to GET /api/quiz/runs/7 in order. */
function setup({
  start,
  poll = [],
  attempt = ATTEMPT,
}: {
  start: QuizRun;
  poll?: QuizRun[];
  attempt?: QuizAttempt;
}) {
  const polls = [...poll];
  const fetchMock = fakeFetch((url, init): Reply | undefined => {
    const method = init?.method ?? "GET";
    if (url === "/api/quiz/attempts" && method === "GET") return { body: [] };
    if (url === "/api/quiz/runs" && method === "POST") return { status: 202, body: start };
    if (url === "/api/quiz/runs/7") return { body: polls.length > 1 ? polls.shift() : polls[0] };
    if (url === "/api/quiz/attempts" && method === "POST") return { status: 201, body: attempt };
    return undefined;
  });
  render(<Quiz pollMs={0} />);
  return fetchMock;
}

async function ask(text = "quiz me on stacks and queues") {
  await userEvent.type(screen.getByLabelText(/What do you want to be quizzed on/), text);
  await userEvent.click(screen.getByRole("button", { name: "Make my quiz" }));
}

function bodyOf(fetchMock: ReturnType<typeof fakeFetch>, url: string) {
  const call = fetchMock.mock.calls.find(
    ([u, init]) => u === url && init?.method === "POST",
  );
  return JSON.parse(String(call?.[1]?.body));
}

describe("Quiz page", () => {
  it("has only a free-text box for the request", () => {
    setup({ start: run() });
    expect(screen.getByRole("textbox")).toBeTruthy();
    expect(screen.queryByRole("combobox")).toBeNull();
    expect(screen.queryByRole("spinbutton")).toBeNull();
  });

  it("sends the free text and polls until the quiz is ready", async () => {
    const fetchMock = setup({
      start: run({ status: "queued", questions: [] }),
      poll: [run({ status: "running", questions: [] }), run()],
    });
    await ask();

    expect(await screen.findByText("1. What does push do?")).toBeTruthy();
    expect(bodyOf(fetchMock, "/api/quiz/runs")).toEqual({
      text: "quiz me on stacks and queues",
      force: false,
    });
  });

  it("submits the chosen answers, unanswered ones as null", async () => {
    const fetchMock = setup({ start: run() });
    await ask();
    await screen.findByText("1. What does push do?");

    await userEvent.click(screen.getByLabelText("A. adds to top"));
    expect(screen.getByText(/1 unanswered/)).toBeTruthy();
    await userEvent.click(screen.getByRole("button", { name: "Submit answers" }));

    expect(bodyOf(fetchMock, "/api/quiz/attempts")).toEqual({
      run_id: 7,
      answers: [
        { item_id: 11, answer_index: 0 },
        { item_id: 12, answer_index: null },
      ],
    });
  });

  it("shows the score and reviews wrong answers with the cited excerpt", async () => {
    setup({ start: run() });
    await ask();
    await screen.findByText("1. What does push do?");
    await userEvent.click(screen.getByRole("button", { name: "Submit answers" }));

    expect(await screen.findByText("Score: 1 / 2")).toBeTruthy();
    expect(screen.getByText("Review the 1 you missed:")).toBeTruthy();
    const missed = screen.getByText("2. What does dequeue do?").closest("li")!;
    expect(within(missed).getByText(/D\. peeks/)).toBeTruthy(); // their answer
    expect(within(missed).getByText(/B\. removes the front/)).toBeTruthy();
    expect(within(missed).getByText("“dequeue removes the front”")).toBeTruthy();
    // link back to the full source
    expect(within(missed).getByRole("button", { name: "source #5" })).toBeTruthy();
  });

  it("says how many of the requested questions could be verified", async () => {
    setup({ start: run({ requested: 5 }) });
    await ask();
    expect(
      await screen.findByText(/2 of 5 requested questions could be verified/),
    ).toBeTruthy();
  });

  it("shows what the agent adjusted from the request", async () => {
    const note = "You asked for 50 questions; quizzes are capped at 30, so 30 were requested.";
    setup({ start: run({ adjustments: [note] }) });
    await ask();
    expect(await screen.findByText(note)).toBeTruthy();
  });

  it("shows the No quiz notice and can retry without the cache", async () => {
    const notice =
      'No quiz: 0 of 5 requested questions. No notes, slides or readings matched the scope "lecture 12".';
    const fetchMock = setup({ start: run({ questions: [], notice }) });
    await ask("quiz me on lecture 12");

    expect(await screen.findByText(notice)).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Submit answers" })).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: "Try again" }));
    const posts = fetchMock.mock.calls.filter(
      ([u, init]) => u === "/api/quiz/runs" && init?.method === "POST",
    );
    expect(JSON.parse(String(posts[1][1]?.body)).force).toBe(true);
  });

  it("explains a failed run", async () => {
    setup({ start: run({ status: "failed", questions: [], error: "LLM unavailable" }) });
    await ask();
    expect(await screen.findByText(/couldn't be made: LLM unavailable/)).toBeTruthy();
  });

  it("shows the server's message when the request is rejected", async () => {
    fakeFetch((url, init) => {
      if (url === "/api/quiz/attempts") return { body: [] };
      if (url === "/api/quiz/runs" && init?.method === "POST")
        return { status: 422, body: { detail: "Type what you want to be quizzed on." } };
      return undefined;
    });
    render(<Quiz pollMs={0} />);
    await ask("x");
    expect((await screen.findByRole("alert")).textContent).toBe(
      "Type what you want to be quizzed on.",
    );
  });

  it("lists past attempts and opens one for review", async () => {
    fakeFetch((url) => {
      if (url === "/api/quiz/attempts")
        return {
          body: [
            { id: 3, raw_request: "quiz me on stacks and queues", score: 1, total: 2, completed_at: null },
          ],
        };
      if (url === "/api/quiz/attempts/3") return { body: ATTEMPT };
      return undefined;
    });
    render(<Quiz pollMs={0} />);

    await userEvent.click(await screen.findByRole("button", { name: /quiz me on stacks and queues/ }));
    expect(await screen.findByText("Score: 1 / 2")).toBeTruthy();
  });
});

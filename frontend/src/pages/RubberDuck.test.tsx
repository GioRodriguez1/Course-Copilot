import { cleanup, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { AgentRun, OutputItem } from "../lib/api";
import { fakeFetch, type Reply } from "../test/fakeFetch";
import { leftOutReasons, RubberDuck, uncheckedSentences } from "./RubberDuck";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

const RESOURCES = [
  {
    id: 1,
    kind: "file",
    locator: "/course",
    title: "Course",
    discovered_from_id: null,
    credential_ref: null,
    ingest_status: "ready",
    ingest_error: null,
    created_at: "2026-11-07T10:00:00",
    items: [
      { id: 4, path: "s4.pdf", title: "", tags: ["slides"], meta: { lecture_number: 4 }, content_preview: "" },
      { id: 5, path: "s5.pdf", title: "", tags: ["slides"], meta: { lecture_number: 5 }, content_preview: "" },
      { id: 6, path: "syl.md", title: "", tags: ["syllabus"], meta: { lecture_number: 9 }, content_preview: "" },
    ],
  },
];

function item(id: number, position: number, payload: Record<string, unknown>): OutputItem {
  return {
    id,
    archetype: "status_item",
    position,
    verification_status: "verified",
    verifier_note: null,
    payload: { source_refs: [{ resource_item_id: 5, excerpt: "A queue is FIFO" }], ...payload },
  };
}

const OUTLINE = [
  item(1, 0, { label: "FIFO order", detail: "A queue is FIFO." }),
  item(2, 1, { label: "Enqueue", detail: "Enqueue adds at the back." }),
];

const FEEDBACK = [
  item(10, 0, {
    label: "FIFO order",
    detail: "A queue is FIFO.",
    state: "correct",
    student_quote: "A queue is first in, first out.",
  }),
  item(11, 1, {
    label: "Where enqueue adds",
    detail: "Enqueue adds at the back.",
    state: "misconception",
    student_quote: "You enqueue at the front",
    hint: "Which end does a new element join?",
  }),
];

function run(id: number, notes: Record<string, unknown>, extra: Partial<AgentRun> = {}): AgentRun {
  return {
    id,
    agent_id: "rubber_duck_agent",
    status: "succeeded",
    trigger: "on_demand",
    from_cache: false,
    reused_run_id: null,
    verification_summary: { items_total: 2, items_dropped: 0, notes: [], agent_notes: notes },
    error: null,
    created_at: "2026-11-07T10:00:00",
    finished_at: "2026-11-07T10:00:01",
    ...extra,
  };
}

function setup() {
  const posted: Record<string, unknown>[] = [];
  let current: { run: AgentRun; items: OutputItem[] } = { run: run(0, {}), items: [] };
  const fetchMock = fakeFetch((url, init): Reply | undefined => {
    if (url === "/api/resources") return { body: RESOURCES };
    if (url === "/api/agents/rubber_duck_agent/runs") {
      const payload = JSON.parse(String(init?.body)).payload;
      posted.push(payload);
      const id = posted.length;
      current =
        payload.mode === "outline"
          ? { run: run(id, { mode: "outline" }), items: OUTLINE }
          : {
              run: run(id, { mode: "evaluate", points_considered: 3, label_disagreements: 1 }),
              items: FEEDBACK,
            };
      // first poll still running, to exercise the wait loop
      return { status: 202, body: { ...current.run, status: "queued" } };
    }
    if (url.startsWith("/api/runs/")) return { body: current.run };
    if (url === "/api/agents/rubber_duck_agent/output") return { body: current };
    return undefined;
  });
  render(<RubberDuck pollMs={0} />);
  return { fetchMock, posted };
}

describe("RubberDuck page", () => {
  it("lists only lectures that have course materials", async () => {
    setup();
    const select = screen.getByLabelText("Lecture");
    await within(select).findByText("Lecture 4");
    expect(within(select).getByText("Lecture 5")).toBeTruthy();
    expect(within(select).queryByText("Lecture 9")).toBeNull();
  });

  it("walks outline → explain → hints → reveal → next topic", async () => {
    const user = userEvent.setup();
    const { posted } = setup();
    await screen.findByText("Lecture 5");
    await user.selectOptions(screen.getByLabelText("Lecture"), "5");
    await user.click(screen.getByText("Show topics"));

    const topics = await screen.findByLabelText("Topics in slide order");
    expect(posted[0]).toEqual({ mode: "outline", lecture: 5 });
    await user.click(within(topics).getByText("1. FIFO order"));

    await user.type(
      screen.getByLabelText("Your explanation"),
      "A queue is first in, first out. You enqueue at the front. Queues are fast.",
    );
    await user.click(screen.getByText("Explain"));

    const feedback = await screen.findByLabelText("Feedback");
    expect(posted[1]).toMatchObject({ mode: "evaluate", concept: "FIFO order", lecture: 5 });
    expect(
      within(feedback).getByText(/The duck found 3 points about your explanation and is showing the 2/),
    ).toBeTruthy();
    expect(within(feedback).getByText(/a second check couldn't agree whether you got it right/)).toBeTruthy();
    expect(within(feedback).getByText(/not just its name/)).toBeTruthy();
    expect(within(feedback).getByText("1 correct · 0 missing · 1 misconception")).toBeTruthy();
    expect(within(feedback).getByText(/Each missing or wrong point has a hint/)).toBeTruthy();
    expect(within(feedback).getByText("Hint: Which end does a new element join?")).toBeTruthy();
    // the gap's answer stays hidden until revealed
    expect(within(feedback).queryByText("Enqueue adds at the back.")).toBeNull();
    // the unquoted sentence is marked as not checked
    expect(within(feedback).getByTitle("Not checked against your materials").textContent).toContain(
      "Queues are fast.",
    );
    expect(screen.queryByText(/next\?/)).toBeNull();

    await user.click(within(feedback).getByText("Reveal"));
    expect(within(feedback).getByText("Enqueue adds at the back.")).toBeTruthy();

    await user.click(await screen.findByText(/next\?/));
    expect(screen.getByText("Explain: Enqueue")).toBeTruthy();
    expect((screen.getByLabelText("Your explanation") as HTMLTextAreaElement).value).toBe("");
  });

  it("shows the agent's notice when nothing could be checked", async () => {
    const user = userEvent.setup();
    fakeFetch((url): Reply | undefined => {
      if (url === "/api/resources") return { body: [] };
      if (url === "/api/agents/rubber_duck_agent/runs")
        return { status: 202, body: run(1, {}) };
      if (url === "/api/agents/rubber_duck_agent/output")
        return {
          body: {
            run: run(1, {}, {
              verification_summary: {
                items_total: 0,
                items_dropped: 0,
                notes: [],
                notice: "No topics: no slides, notes or readings matched \"heaps\".",
              },
            }),
            items: [],
          },
        };
      return undefined;
    });
    render(<RubberDuck pollMs={0} />);
    await user.type(screen.getByLabelText("Search a topic"), "heaps");
    await user.click(screen.getByText("Search"));
    expect(await screen.findByText(/No topics: no slides/)).toBeTruthy();
  });

  it("shows a failed run's error", async () => {
    const user = userEvent.setup();
    fakeFetch((url): Reply | undefined => {
      if (url === "/api/resources") return { body: [] };
      if (url === "/api/agents/rubber_duck_agent/runs")
        return { status: 202, body: run(1, {}, { status: "failed", error: "boom" }) };
      return undefined;
    });
    render(<RubberDuck pollMs={0} />);
    await user.type(screen.getByLabelText("Search a topic"), "heaps");
    await user.click(screen.getByText("Search"));
    expect((await screen.findByRole("alert")).textContent).toBe("boom");
  });
});

describe("uncheckedSentences", () => {
  it("marks sentences no quote covers, ignoring case and punctuation", () => {
    const text = "A queue is FIFO. Enqueue adds at the back! Queues are fast.";
    expect([...uncheckedSentences(text, ["a queue is fifo", "enqueue ... the back"])]).toEqual([2]);
  });
});

describe("leftOutReasons", () => {
  it("explains each kind of left-out point in plain words", () => {
    const reasons = leftOutReasons({
      items: [],
      notice: null,
      dropped: 1,
      notes: {
        rejected_by_code: { "excerpt not found verbatim in item 3": 1 },
        label_disagreements: 3,
        failed_precheck: 2,
        repaired: 1,
      },
    });
    expect(reasons).toEqual([
      "1 point quoted your materials or your explanation inaccurately.",
      "3 points: a second check couldn't agree whether you got them right, so the duck didn't guess.",
      "2 points weren't fully backed up by what your materials say.",
    ]);
  });
});

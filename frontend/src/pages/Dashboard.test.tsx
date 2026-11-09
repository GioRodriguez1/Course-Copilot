import { cleanup, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { AgentRun, DashboardCard, OutputItem } from "../lib/api";
import { fakeFetch, type Reply } from "../test/fakeFetch";
import { Dashboard } from "./Dashboard";

beforeEach(() => {
  // Saturday 2026-11-07: "this week" is Nov 2–8, "next week" Nov 9–15.
  vi.useFakeTimers({ toFake: ["Date"] });
  vi.setSystemTime(new Date("2026-11-07T12:00:00"));
});

afterEach(() => {
  cleanup();
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

function run(status = "succeeded", id = 1): AgentRun {
  return {
    id,
    agent_id: "deadline_agent",
    status,
    trigger: "on_demand",
    from_cache: false,
    reused_run_id: null,
    verification_summary: { items_total: 0, items_dropped: 0, notes: [] },
    error: null,
    created_at: "2026-11-07T10:00:00",
    finished_at: null,
  };
}

function deadline(id: number, date: string, title: string): OutputItem {
  return {
    id,
    archetype: "timeline_item",
    position: id,
    verification_status: "verified",
    verifier_note: null,
    payload: { date, title, description: "", source_refs: [{ resource_item_id: 4, excerpt: title }] },
  };
}

function card(items: OutputItem[]): DashboardCard {
  return {
    manifest: {
      agent_id: "deadline_agent",
      display_name: "Deadlines",
      description: "Course deadlines.",
      required_resource_tags: ["schedule", "project-spec"],
      optional_upstream_agents: [],
      output_archetype: "timeline_item",
      trigger: "on_resource_change",
      cacheable: true,
      dashboard_widget: true,
    },
    run: run(),
    items,
    stale: false,
  };
}

const DEADLINES = [
  deadline(1, "2026-11-04", "P4 Team Schedule Due"),
  deadline(2, "2026-11-11", "Final Project Teams Lock"),
  deadline(3, "2026-12-08", "Final Project Due"),
];

function setup(items: OutputItem[], polls: AgentRun[] = []) {
  const queue = [...polls];
  const fetchMock = fakeFetch((url, init): Reply | undefined => {
    if (url === "/api/dashboard") return { body: [card(items)] };
    if (url === "/api/costs/summary")
      return {
        body: {
          total_cost_usd: 0,
          total_calls: 0,
          by_purpose: {},
          by_agent: [],
          runs_requested: 0,
          runs_from_cache: 0,
        },
      };
    if (url === "/api/agents/deadline_agent/runs" && init?.method === "POST")
      return { status: 202, body: run("queued", 9) };
    if (url === "/api/runs/9") return { body: queue.length > 1 ? queue.shift() : queue[0] };
    return undefined;
  });
  render(<Dashboard pollMs={0} />);
  return fetchMock;
}

describe("Dashboard", () => {
  it("filters dated items by this week and next week", async () => {
    const user = userEvent.setup();
    setup(DEADLINES);
    await screen.findByText("Final Project Due");

    await user.click(screen.getByText("This week"));
    expect(screen.getByText("P4 Team Schedule Due")).toBeTruthy();
    expect(screen.queryByText("Final Project Teams Lock")).toBeNull();

    await user.click(screen.getByText("Next week"));
    expect(screen.getByText("Final Project Teams Lock")).toBeTruthy();
    expect(screen.queryByText("P4 Team Schedule Due")).toBeNull();

    await user.click(screen.getByText("All"));
    expect(screen.getAllByText(/Due|Lock/)).toHaveLength(3);
  });

  it("says when a week has nothing, instead of a bare 'No items'", async () => {
    const user = userEvent.setup();
    setup([deadline(3, "2026-12-08", "Final Project Due")]);
    await screen.findByText("Final Project Due");
    await user.click(screen.getByText("Next week"));
    expect(screen.getByText("Nothing next week.")).toBeTruthy();
  });

  it("explains an empty run in terms of the resource tags it needs", async () => {
    setup([]);
    expect(await screen.findByText(/This agent reads resources tagged schedule, project-spec/)).toBeTruthy();
  });

  it("shows the run in progress until it finishes", async () => {
    const user = userEvent.setup();
    const fetchMock = setup(DEADLINES, [run("running", 9), run("succeeded", 9)]);
    const section = (await screen.findByText("Deadlines")).closest("section")!;
    await user.click(within(section).getByText("run"));

    const posted = fetchMock.mock.calls.find(([u]) => u === "/api/agents/deadline_agent/runs");
    expect(JSON.parse(String(posted?.[1]?.body))).toEqual({ payload: null, force: true });
    // polled until done, then the button is usable again
    expect(await within(section).findByText("run")).toBeTruthy();
    expect(fetchMock.mock.calls.filter(([u]) => u === "/api/runs/9").length).toBeGreaterThanOrEqual(2);
  });
});

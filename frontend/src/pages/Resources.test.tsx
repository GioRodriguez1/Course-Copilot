import { cleanup, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import { credentialStatus, fakeFetch } from "../test/fakeFetch";
import { Resources } from "./Resources";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

function renderWithToken(status: "missing" | "configured" | "unusable") {
  fakeFetch((url) => {
    if (url === "/api/credentials/gitlab-pat") return { body: credentialStatus(status) };
    if (url === "/api/resources" || url === "/api/tags") return { body: [] };
    return undefined;
  });
  render(
    <MemoryRouter>
      <Resources />
    </MemoryRouter>,
  );
}

async function chooseRepo() {
  await userEvent.selectOptions(screen.getByRole("combobox"), "repo");
}

describe("Resources private-repo notice", () => {
  it("points to Settings when no token is saved", async () => {
    renderWithToken("missing");
    await chooseRepo();
    expect(await screen.findByText(/No GitLab token is saved yet/)).toBeTruthy();
    const link = screen.getByRole("link", { name: /Add your token in Settings/ });
    expect(link.getAttribute("href")).toBe("/settings");
  });

  it("asks for re-entry when the saved token is unusable", async () => {
    renderWithToken("unusable");
    await chooseRepo();
    expect(await screen.findByText(/must be entered again/)).toBeTruthy();
  });

  it("confirms the saved token is used when one is configured", async () => {
    renderWithToken("configured");
    await chooseRepo();
    expect(await screen.findByText(/Fetched with your saved GitLab token/)).toBeTruthy();
    expect(screen.queryByText(/No GitLab token is saved yet/)).toBeNull();
  });

  it("shows no token notice for a public repo", async () => {
    renderWithToken("missing");
    await chooseRepo();
    await screen.findByText(/No GitLab token is saved yet/);
    await userEvent.click(screen.getByRole("checkbox"));
    expect(screen.queryByText(/No GitLab token is saved yet/)).toBeNull();
  });
});

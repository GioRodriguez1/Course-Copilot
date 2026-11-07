import { cleanup, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { credentialStatus, fakeFetch } from "../test/fakeFetch";
import { GitLabTokenPanel } from "./GitLabTokenPanel";

// Built at runtime and short, so the CI secret scan never flags it.
const TOKEN = "glpat-" + "ui-test-1";

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
});

function tokenInput() {
  return screen.getByPlaceholderText("glpat-…") as HTMLInputElement;
}

describe("GitLabTokenPanel", () => {
  it("shows the missing state with a Save button", async () => {
    fakeFetch(() => ({ body: credentialStatus("missing", "No GitLab token saved.") }));
    render(<GitLabTokenPanel />);
    expect(await screen.findByTestId("token-status")).toHaveProperty(
      "textContent",
      "Not configured",
    );
    expect(screen.getByText("No GitLab token saved.")).toBeTruthy();
    expect(screen.getByRole("button", { name: "Save token" })).toBeTruthy();
  });

  it("shows the configured state with a Replace button and no token", async () => {
    fakeFetch(() => ({ body: credentialStatus("configured") }));
    const { container } = render(<GitLabTokenPanel />);
    expect((await screen.findByTestId("token-status")).textContent).toBe("Configured");
    expect(screen.getByRole("button", { name: "Replace token" })).toBeTruthy();
    expect(screen.getByText(/replaces the saved one/)).toBeTruthy();
    expect(screen.getByText(/^saved /)).toBeTruthy();
    expect(tokenInput().value).toBe("");
    expect(container.innerHTML).not.toContain("glpat-ui");
  });

  it("shows the unusable state and its fix", async () => {
    fakeFetch(() => ({
      body: credentialStatus("unusable", "Enter the token again to replace it."),
    }));
    render(<GitLabTokenPanel />);
    expect((await screen.findByTestId("token-status")).textContent).toBe(
      "Needs re-entry",
    );
    expect(screen.getByRole("status").textContent).toContain("Enter the token again");
    expect(screen.getByRole("button", { name: "Replace token" })).toBeTruthy();
  });

  it("masks the input and keeps it out of autofill", async () => {
    fakeFetch(() => ({ body: credentialStatus("missing") }));
    render(<GitLabTokenPanel />);
    await screen.findByTestId("token-status");
    const input = tokenInput();
    expect(input.type).toBe("password");
    expect(input.getAttribute("autocomplete")).toBe("off");
    expect(input.getAttribute("spellcheck")).toBe("false");
  });

  it("saves the token, clears the input and never renders the token", async () => {
    const onSaved = vi.fn();
    const fetchMock = fakeFetch((_url, init) =>
      init?.method === "PUT"
        ? { body: credentialStatus("configured") }
        : { body: credentialStatus("missing") },
    );
    const { container } = render(<GitLabTokenPanel onSaved={onSaved} />);
    await screen.findByTestId("token-status");

    await userEvent.type(tokenInput(), TOKEN);
    await userEvent.click(screen.getByRole("button", { name: "Save token" }));

    expect(await screen.findByText(/Token saved/)).toBeTruthy();
    expect(screen.getByTestId("token-status").textContent).toBe("Configured");
    expect(tokenInput().value).toBe("");
    expect(container.innerHTML).not.toContain(TOKEN);
    expect(onSaved).toHaveBeenCalledWith(expect.objectContaining({ status: "configured" }));

    const put = fetchMock.mock.calls.find(([, init]) => init?.method === "PUT");
    expect(put?.[0]).toBe("/api/credentials/gitlab-pat");
    expect(JSON.parse(String(put?.[1]?.body))).toEqual({ token: TOKEN });
    expect(new Headers(put?.[1]?.headers).get("Content-Type")).toBe("application/json");
  });

  it("says 'replaced' when a token was already configured", async () => {
    fakeFetch(() => ({ body: credentialStatus("configured") }));
    render(<GitLabTokenPanel />);
    await screen.findByTestId("token-status");
    await userEvent.type(tokenInput(), TOKEN);
    await userEvent.click(screen.getByRole("button", { name: "Replace token" }));
    expect(await screen.findByText(/Token replaced/)).toBeTruthy();
  });

  it("refuses an empty token without calling the API", async () => {
    const fetchMock = fakeFetch(() => ({ body: credentialStatus("missing") }));
    render(<GitLabTokenPanel />);
    await screen.findByTestId("token-status");
    await userEvent.type(tokenInput(), "   ");
    await userEvent.click(screen.getByRole("button", { name: "Save token" }));
    expect(screen.getByRole("alert").textContent).toMatch(/Paste a GitLab personal/);
    expect(fetchMock.mock.calls.some(([, init]) => init?.method === "PUT")).toBe(false);
  });

  it("shows the server's error and keeps the status unchanged", async () => {
    fakeFetch((_url, init) =>
      init?.method === "PUT"
        ? {
            status: 422,
            body: { detail: "That token can't be used: the token contains spaces." },
          }
        : { body: credentialStatus("missing") },
    );
    const { container } = render(<GitLabTokenPanel />);
    await screen.findByTestId("token-status");
    await userEvent.type(tokenInput(), "glpat-has space");
    await userEvent.click(screen.getByRole("button", { name: "Save token" }));
    await waitFor(() =>
      expect(screen.getByRole("alert").textContent).toContain("contains spaces"),
    );
    expect(screen.getByTestId("token-status").textContent).toBe("Not configured");
    expect(container.innerHTML).not.toContain("glpat-has space");
  });

  it("explains when the backend can't be reached", async () => {
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => {
        throw new TypeError("Failed to fetch");
      }),
    );
    render(<GitLabTokenPanel />);
    expect((await screen.findByRole("alert")).textContent).toMatch(
      /Couldn't check whether a token is saved/,
    );
  });
});

import { afterEach, describe, expect, it, vi } from "vitest";
import { fakeFetch } from "../test/fakeFetch";
import { api, ApiError } from "./api";

afterEach(() => vi.unstubAllGlobals());

describe("api errors", () => {
  it("keep the original message format and expose status and detail", async () => {
    fakeFetch(() => ({ status: 422, body: { detail: "That token can't be used." } }));
    const error = await api.saveCredential("x").catch((e: unknown) => e);
    expect(error).toBeInstanceOf(ApiError);
    expect(error).toBeInstanceOf(Error);
    const apiError = error as ApiError;
    expect(apiError.status).toBe(422);
    expect(apiError.detail).toBe("That token can't be used.");
    // Unchanged for existing callers that show String(e).
    expect(apiError.message).toBe(
      '422 Error: {"detail":"That token can\'t be used."}',
    );
  });

  it("leave detail unset for non-string details", async () => {
    fakeFetch(() => ({ status: 422, body: { detail: [{ msg: "bad" }] } }));
    const error = (await api.resources().catch((e: unknown) => e)) as ApiError;
    expect(error.detail).toBeUndefined();
  });
});

describe("credential endpoints", () => {
  it("check status with GET and save with PUT, never asking for the token", async () => {
    const fetchMock = fakeFetch(() => ({ body: {} }));
    await api.credentialStatus();
    await api.saveCredential("tok");
    expect(fetchMock.mock.calls[0][0]).toBe("/api/credentials/gitlab-pat");
    expect(fetchMock.mock.calls[0][1]?.method).toBeUndefined();
    expect(fetchMock.mock.calls[1][1]?.method).toBe("PUT");
  });
});

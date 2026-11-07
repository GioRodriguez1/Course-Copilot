import { vi } from "vitest";

export type Reply = { status?: number; body?: unknown };
export type Route = (url: string, init?: RequestInit) => Reply | undefined;

/** Stub global fetch: each call goes to `route`, which returns a reply (or
 * undefined for a 404). Returns the mock so tests can inspect calls. */
export function fakeFetch(route: Route) {
  const mock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = typeof input === "string" ? input : input.toString();
    const reply = route(url, init) ?? { status: 404, body: { detail: "not found" } };
    const status = reply.status ?? 200;
    return new Response(reply.body === undefined ? null : JSON.stringify(reply.body), {
      status,
      statusText: status === 200 ? "OK" : "Error",
      headers: { "Content-Type": "application/json" },
    });
  });
  vi.stubGlobal("fetch", mock);
  return mock;
}

export function credentialStatus(
  status: "missing" | "configured" | "unusable",
  message = `status is ${status}`,
) {
  return {
    credential_ref: "gitlab-pat",
    status,
    updated_at: status === "missing" ? null : "2026-11-07T10:00:00",
    message,
  };
}

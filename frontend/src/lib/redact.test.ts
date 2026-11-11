import { describe, expect, it } from "vitest";
import {
  HIDDEN_FILE,
  isSecretPath,
  REDACTED,
  redactText,
  redactValue,
  safeToolResult,
} from "./redact";

describe("redactText", () => {
  it("removes common token formats", () => {
    const text =
      "pat glpat-abcdefghijklmnopqrst12 gh ghp_abcdefghijklmnopqrstuvwxyz0123456789 aws AKIAABCDEFGHIJKLMNOP";
    const out = redactText(text);
    expect(out).not.toMatch(/glpat-|ghp_|AKIA/);
    expect(out.match(/\[redacted\]/g)).toHaveLength(3);
  });

  it("removes credentials embedded in URLs and headers", () => {
    expect(redactText("https://oauth2:s3cretvalue@gitlab.com/team/repo.git")).toBe(
      `https://${REDACTED}@gitlab.com/team/repo.git`,
    );
    expect(redactText("Authorization: Bearer abc.def.ghi")).toBe(`Authorization: ${REDACTED}`);
    expect(redactText("PRIVATE-TOKEN: xyz123")).toBe(`PRIVATE-TOKEN: ${REDACTED}`);
  });

  it("removes secret-named assignments, in env and JSON styles", () => {
    expect(redactText("DB_PASSWORD=hunter2\nAPI_KEY = abc123")).toBe(
      `DB_PASSWORD=${REDACTED}\nAPI_KEY = ${REDACTED}`,
    );
    expect(redactText('{"client_secret": "shh", "name": "ok"}')).toBe(
      `{"client_secret": "${REDACTED}", "name": "ok"}`,
    );
  });

  it("removes private key blocks, even when cut off", () => {
    expect(redactText("a\n-----BEGIN RSA PRIVATE KEY-----\nMIIE...")).toBe(`a\n${REDACTED}`);
  });

  it("leaves ordinary text alone", () => {
    const text = "Added tests for the tool loop; 12 files changed in src/app.py";
    expect(redactText(text)).toBe(text);
  });
});

describe("secret files", () => {
  it("recognises files that usually hold secrets", () => {
    for (const p of [".env", "backend/.env.local", "id_rsa", "certs/server.pem", ".git-credentials"])
      expect(isSecretPath(p)).toBe(true);
    for (const p of ["README.md", "src/env.ts", "docs/secrets-policy.md", undefined])
      expect(isSecretPath(p)).toBe(false);
  });

  it("hides a secret file's contents and redacts other results deeply", () => {
    expect(safeToolResult({ path: ".env" }, { path: ".env", content: "X=1" })).toBe(HIDDEN_FILE);
    expect(redactValue({ list: ["token=abc"], n: 3 })).toEqual({ list: [`token=${REDACTED}`], n: 3 });
  });
});

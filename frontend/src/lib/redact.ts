/**
 * Display-side redaction for tool output (Assignment Tracker).
 *
 * Repo tools return raw slices of repository files and commit messages, and
 * those slices are stored as-is in tool-call traces and evidence. A repo can
 * contain a committed secret (a `.env`, a key, a token pasted into a config),
 * so anything from tool output passes through here before it is shown.
 * This over-redacts on purpose: hiding a harmless value is cheap, showing a
 * real credential is not.
 */

export const REDACTED = "[redacted]";
export const HIDDEN_FILE = "(contents hidden: this file may hold secrets)";

const PATTERNS: [RegExp, string][] = [
  // PEM private key blocks (possibly cut off by a preview limit).
  [/-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?(?:-----END [A-Z ]*PRIVATE KEY-----|$)/g, REDACTED],
  // GitLab tokens (glpat-, gldt-, glrt-, gloas-, ...), GitHub, AWS, Slack, Google.
  [/\bgl[a-z]{2,5}-[A-Za-z0-9_-]{16,}/g, REDACTED],
  [/\bgh[pousr]_[A-Za-z0-9]{20,}/g, REDACTED],
  [/\bgithub_pat_[A-Za-z0-9_]{20,}/g, REDACTED],
  [/\b(?:AKIA|ASIA)[0-9A-Z]{16}\b/g, REDACTED],
  [/\bxox[abprs]-[A-Za-z0-9-]{10,}/g, REDACTED],
  [/\bAIza[0-9A-Za-z_-]{35}\b/g, REDACTED],
  // Credentials embedded in URLs: https://user:secret@host
  [/([a-z][a-z0-9+.-]*:\/\/)[^\s/:@"']+:[^\s/@"']+@/gi, `$1${REDACTED}@`],
  // Authorization / PRIVATE-TOKEN headers.
  [/((?:authorization|private-token|x-api-key)["']?\s*[:=]\s*["']?)(?:(?:bearer|basic|token)\s+)?[^\s"',}]+/gi, `$1${REDACTED}`],
  // KEY=value / "key": "value" where the key names a secret.
  [
    /([A-Za-z0-9_.-]*(?:secret|token|passw(?:or)?d|pwd|api[_-]?key|private[_-]?key|access[_-]?key|credential)[A-Za-z0-9_.-]*["']?\s*[:=]\s*["']?)(?!\[redacted\])[^\s"',}]+/gi,
    `$1${REDACTED}`,
  ],
];

/** Redact credential-looking substrings from a piece of text. */
export function redactText(text: string): string {
  return PATTERNS.reduce((out, [pattern, replacement]) => out.replace(pattern, replacement), text);
}

const SECRET_FILE =
  /(?:^|\/)(?:\.env(?:\..*)?|\.netrc|\.npmrc|\.pypirc|\.git-credentials|id_(?:rsa|dsa|ecdsa|ed25519)|credentials(?:\.[a-z]+)?|secrets?(?:\.[a-z]+)?|[^/]*\.(?:pem|key|p12|pfx|keystore|jks))$/i;

/** Whether a path names a file that commonly holds secrets. */
export function isSecretPath(path: unknown): boolean {
  return typeof path === "string" && SECRET_FILE.test(path.trim());
}

/** Deep-redact every string in a JSON-like value. */
export function redactValue<T>(value: T): T {
  if (typeof value === "string") return redactText(value) as T;
  if (Array.isArray(value)) return value.map(redactValue) as T;
  if (value && typeof value === "object") {
    const out: Record<string, unknown> = {};
    for (const [k, v] of Object.entries(value)) out[k] = redactValue(v);
    return out as T;
  }
  return value;
}

/** A tool result made safe to show: hidden entirely when the tool read a
 * secret-looking file, otherwise redacted. */
export function safeToolResult(args: unknown, result: unknown): unknown {
  const path = args && typeof args === "object" ? (args as Record<string, unknown>).path : undefined;
  const resultPath =
    result && typeof result === "object" ? (result as Record<string, unknown>).path : undefined;
  if (isSecretPath(path) || isSecretPath(resultPath)) return HIDDEN_FILE;
  return redactValue(result);
}

import { KeyRound } from "lucide-react";
import { type FormEvent, useEffect, useRef, useState } from "react";
import { api, ApiError, type CredentialStatus } from "../lib/api";

// GitLab can pre-fill the new-token form: name and the one scope we need.
const NEW_TOKEN_URL =
  "https://git.doit.wisc.edu/-/user_settings/personal_access_tokens" +
  "?name=Course+Copilot&scopes=read_repository";

const badge: Record<CredentialStatus["status"], { label: string; className: string }> = {
  missing: {
    label: "Not configured",
    className: "bg-slate-100 text-slate-600 dark:bg-slate-800 dark:text-slate-300",
  },
  configured: {
    label: "Configured",
    className:
      "bg-emerald-100 text-emerald-700 dark:bg-emerald-900/50 dark:text-emerald-300",
  },
  unusable: {
    label: "Needs re-entry",
    className: "bg-red-100 text-red-700 dark:bg-red-900/50 dark:text-red-300",
  },
};

type Notice = { kind: "success" | "error"; text: string };

/**
 * Save or replace the GitLab PAT. The token is write-only: once saved it is
 * encrypted by the backend and never sent back, so this panel only ever
 * shows whether one is configured. The input is cleared after each save.
 *
 * The input is deliberately uncontrolled (read through a ref): React mirrors
 * a controlled input's value into the DOM `value` attribute, which would put
 * the typed token into the page's HTML for anything that reads the DOM.
 */
export function GitLabTokenPanel({
  onSaved,
}: {
  onSaved?: (status: CredentialStatus) => void;
}) {
  const [status, setStatus] = useState<CredentialStatus | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const tokenInput = useRef<HTMLInputElement>(null);
  const [saving, setSaving] = useState(false);
  const [notice, setNotice] = useState<Notice | null>(null);

  useEffect(() => {
    api
      .credentialStatus()
      .then((s) => {
        setStatus(s);
        setLoadError(null);
      })
      .catch(() =>
        setLoadError("Couldn't check whether a token is saved. Is the backend running?"),
      );
  }, []);

  const replacing = status !== null && status.status !== "missing";

  async function save(event: FormEvent) {
    event.preventDefault();
    const token = tokenInput.current?.value ?? "";
    if (!token.trim()) {
      setNotice({ kind: "error", text: "Paste a GitLab personal access token first." });
      return;
    }
    setSaving(true);
    setNotice(null);
    try {
      const saved = await api.saveCredential(token);
      setStatus(saved);
      if (tokenInput.current) tokenInput.current.value = "";
      setNotice({
        kind: "success",
        text: replacing
          ? "Token replaced. Re-ingest private repos to fetch with it."
          : "Token saved. Private repos will be fetched with it.",
      });
      onSaved?.(saved);
    } catch (e) {
      setNotice({
        kind: "error",
        text:
          e instanceof ApiError && e.detail
            ? e.detail
            : "Couldn't save the token. Is the backend running?",
      });
    } finally {
      setSaving(false);
    }
  }

  return (
    <section
      aria-labelledby="gitlab-token-heading"
      className="rounded-xl border border-slate-200 bg-white p-4 shadow-sm dark:border-slate-800 dark:bg-slate-900"
    >
      <div className="mb-2 flex flex-wrap items-center gap-2">
        <KeyRound size={16} className="text-slate-500" aria-hidden />
        <h2 id="gitlab-token-heading" className="font-semibold">
          GitLab access token
        </h2>
        {status && (
          <span
            data-testid="token-status"
            className={`rounded-full px-2 py-0.5 text-xs ${badge[status.status].className}`}
          >
            {badge[status.status].label}
          </span>
        )}
        {status?.updated_at && status.status !== "missing" && (
          <span className="text-xs text-slate-400 dark:text-slate-500">
            saved {new Date(status.updated_at).toLocaleString()}
          </span>
        )}
      </div>

      <p className="text-sm text-slate-600 dark:text-slate-300">
        Private GitLab repos are fetched with a personal access token. It is
        encrypted before it is stored and is never shown again, here or
        anywhere else.{" "}
        <a
          href={NEW_TOKEN_URL}
          target="_blank"
          rel="noreferrer"
          className="text-blue-600 underline hover:text-blue-700 dark:text-blue-400"
        >
          Create one
        </a>{" "}
        with only the <code className="text-xs">read_repository</code> scope.
      </p>

      {status && status.status !== "configured" && (
        <p
          role="status"
          className={`mt-2 text-xs ${
            status.status === "unusable"
              ? "text-red-700 dark:text-red-300"
              : "text-amber-700 dark:text-amber-300"
          }`}
        >
          {status.message}
        </p>
      )}
      {loadError && (
        <p role="alert" className="mt-2 text-xs text-red-600 dark:text-red-400">
          {loadError}
        </p>
      )}

      <form onSubmit={save} className="mt-3 flex flex-wrap items-end gap-2">
        <label className="flex min-w-64 flex-1 flex-col gap-1 text-xs text-slate-600 dark:text-slate-300">
          {replacing ? "New token (replaces the saved one)" : "Personal access token"}
          <input
            type="password"
            name="gitlab-token"
            ref={tokenInput}
            placeholder="glpat-…"
            autoComplete="off"
            spellCheck={false}
            autoCapitalize="off"
            autoCorrect="off"
            // Keep password managers from saving or filling it.
            data-1p-ignore=""
            data-lpignore="true"
            className="rounded border border-slate-300 px-2 py-1.5 font-mono text-sm dark:border-slate-600 dark:bg-slate-800"
          />
        </label>
        <button
          type="submit"
          disabled={saving}
          className="rounded bg-blue-600 px-4 py-1.5 text-sm text-white hover:bg-blue-700 disabled:opacity-60"
        >
          {saving ? "Saving…" : replacing ? "Replace token" : "Save token"}
        </button>
      </form>

      {notice && (
        <p
          role={notice.kind === "error" ? "alert" : "status"}
          className={`mt-2 text-xs ${
            notice.kind === "error"
              ? "text-red-600 dark:text-red-400"
              : "text-emerald-700 dark:text-emerald-300"
          }`}
        >
          {notice.text}
        </p>
      )}
    </section>
  );
}

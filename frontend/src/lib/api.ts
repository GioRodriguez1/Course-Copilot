// API client + shared types (mirrors backend/app/schemas/api.py)

export interface SourceRef {
  resource_item_id: number;
  excerpt?: string;
  evidence?: Record<string, unknown>;
}

// Archetype payloads all carry source_refs plus their own fields; extra
// fields (like status_item's optional `state`) are allowed by design.
export interface ItemPayload {
  source_refs: SourceRef[];
  [key: string]: unknown;
}

export interface OutputItem {
  id: number;
  archetype: string;
  position: number;
  payload: ItemPayload;
  verification_status: string;
  verifier_note: string | null;
}

export interface Manifest {
  agent_id: string;
  display_name: string;
  description: string;
  required_resource_tags: string[];
  optional_upstream_agents: string[];
  output_archetype: string;
  trigger: string;
  cacheable: boolean;
  dashboard_widget: boolean;
}

export interface AgentRun {
  id: number;
  agent_id: string;
  status: string;
  trigger: string;
  from_cache: boolean;
  reused_run_id: number | null;
  verification_summary: {
    items_total: number;
    items_dropped: number;
    notes: string[];
  } | null;
  error: string | null;
  created_at: string;
  finished_at: string | null;
}

export interface DashboardCard {
  manifest: Manifest;
  run: AgentRun | null;
  items: OutputItem[];
  stale: boolean;
}

export interface ResourceItem {
  id: number;
  path: string;
  title: string;
  tags: string[];
  meta: Record<string, unknown>;
  content_preview: string;
}

export interface Resource {
  id: number;
  kind: string;
  locator: string;
  title: string;
  discovered_from_id: number | null;
  credential_ref: string | null;
  ingest_status: string;
  ingest_error: string | null;
  created_at: string;
  items: ResourceItem[];
}

export interface CostSummary {
  total_cost_usd: number;
  total_calls: number;
  by_purpose: Record<string, number>;
  by_agent: {
    agent_id: string;
    calls: number;
    input_tokens: number;
    output_tokens: number;
    cost_usd: number;
  }[];
  runs_requested: number;
  runs_from_cache: number;
}

export interface ResourceItemFull {
  id: number;
  resource_id: number;
  title: string;
  path: string;
  locator: string;
  kind: string;
  tags: string[];
  meta: Record<string, unknown>;
  content: string;
}

// Whether a credential is stored — the API never returns the credential.
export interface CredentialStatus {
  credential_ref: string;
  status: "missing" | "configured" | "unusable";
  updated_at: string | null;
  message: string;
}

// Same message format as before; also carries the status and FastAPI's
// `detail` string (when there is one) for UIs that show it directly.
export class ApiError extends Error {
  detail?: string;

  constructor(
    public status: number,
    statusText: string,
    body: string,
  ) {
    super(`${status} ${statusText}: ${body}`);
    this.name = "ApiError";
    try {
      const parsed = JSON.parse(body) as { detail?: unknown };
      if (typeof parsed.detail === "string") this.detail = parsed.detail;
    } catch {
      // not JSON — leave detail unset
    }
  }
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(path, {
    headers: { "Content-Type": "application/json" },
    ...init,
  });
  if (!response.ok) {
    const body = await response.text();
    throw new ApiError(response.status, response.statusText, body);
  }
  if (response.status === 204) return undefined as T;
  return response.json() as Promise<T>;
}

export const api = {
  tags: () => request<string[]>("/api/tags"),
  resources: () => request<Resource[]>("/api/resources"),
  createResource: (body: {
    kind: string;
    locator: string;
    title?: string;
    credential_ref?: string;
  }) => request<Resource>("/api/resources", { method: "POST", body: JSON.stringify(body) }),
  // File-picker path: uploads picked files (or a whole picked folder) and
  // registers them as one `file` resource.
  uploadResource: async (files: File[], title: string) => {
    const form = new FormData();
    for (const file of files) form.append("files", file);
    form.append(
      "relative_paths",
      JSON.stringify(
        files.map((f) => (f as File & { webkitRelativePath?: string }).webkitRelativePath || f.name),
      ),
    );
    form.append("title", title);
    const response = await fetch("/api/resources/upload", { method: "POST", body: form });
    if (!response.ok) {
      throw new Error(`${response.status} ${response.statusText}: ${await response.text()}`);
    }
    return response.json() as Promise<Resource>;
  },
  deleteResource: (id: number) =>
    request<void>(`/api/resources/${id}`, { method: "DELETE" }),
  reingestResource: (id: number) =>
    request<Resource>(`/api/resources/${id}/reingest`, { method: "POST" }),
  bulkUpdateTags: (resourceId: number, pathPrefix: string, tags: string[]) =>
    request<Resource>(`/api/resources/${resourceId}/bulk-tags`, {
      method: "PUT",
      body: JSON.stringify({ path_prefix: pathPrefix, tags }),
    }),
  updateItemTags: (itemId: number, tags: string[]) =>
    request<ResourceItem>(`/api/resource-items/${itemId}/tags`, {
      method: "PUT",
      body: JSON.stringify({ tags }),
    }),
  resourceItem: (id: number) => request<ResourceItemFull>(`/api/resource-items/${id}`),
  dashboard: () => request<DashboardCard[]>("/api/dashboard"),
  triggerRun: (agentId: string, payload?: Record<string, unknown>, force = false) =>
    request<AgentRun>(`/api/agents/${agentId}/runs`, {
      method: "POST",
      body: JSON.stringify({ payload: payload ?? null, force }),
    }),
  costs: () => request<CostSummary>("/api/costs/summary"),
  // The GitLab PAT is write-only: it can be saved or replaced, and its
  // status checked, but never read back.
  credentialStatus: (ref = "gitlab-pat") =>
    request<CredentialStatus>(`/api/credentials/${ref}`),
  saveCredential: (token: string, ref = "gitlab-pat") =>
    request<CredentialStatus>(`/api/credentials/${ref}`, {
      method: "PUT",
      body: JSON.stringify({ token }),
    }),
};

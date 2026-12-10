// Thin wrapper around fetch for the gateway's admin and OpenAI APIs.

export class ApiError extends Error {
  status: number;
  code: string | null;

  constructor(message: string, status: number, code: string | null = null) {
    super(message);
    this.status = status;
    this.code = code;
  }
}

const ADMIN_TOKEN_KEY = "gw.adminToken";
const PLAYGROUND_KEY = "gw.playgroundKey";

function read(key: string): string {
  try {
    return localStorage.getItem(key) ?? "";
  } catch {
    return "";
  }
}

function write(key: string, value: string) {
  try {
    if (value) localStorage.setItem(key, value);
    else localStorage.removeItem(key);
  } catch {
    // private mode etc., the value just won't survive a reload
  }
}

export const storage = {
  adminToken: () => read(ADMIN_TOKEN_KEY),
  setAdminToken: (v: string) => write(ADMIN_TOKEN_KEY, v),
  playgroundKey: () => read(PLAYGROUND_KEY),
  setPlaygroundKey: (v: string) => write(PLAYGROUND_KEY, v),
};

export async function errorFromResponse(response: Response): Promise<ApiError> {
  let message = `Request failed with HTTP ${response.status}`;
  let code: string | null = null;
  try {
    const body = await response.json();
    if (body?.error?.message) {
      message = body.error.message;
      code = body.error.code ?? null;
    }
  } catch {
    // not JSON (e.g. a proxy error page), keep the generic message
  }
  return new ApiError(message, response.status, code);
}

async function request<T>(
  path: string,
  init: RequestInit = {},
  token = storage.adminToken(),
): Promise<T> {
  let response: Response;
  try {
    response = await fetch(path, {
      ...init,
      headers: {
        "Content-Type": "application/json",
        Authorization: `Bearer ${token}`,
        ...(init.headers ?? {}),
      },
    });
  } catch {
    throw new ApiError(
      "Can't reach the gateway. Is the backend running?",
      0,
      "network_error",
    );
  }
  if (!response.ok) throw await errorFromResponse(response);
  if (response.status === 204) return undefined as T;
  return response.json() as Promise<T>;
}

// ---------------------------------------------------------------- types

export interface ApiKey {
  id: string;
  name: string;
  prefix: string;
  created_at: string;
  last_used_at: string | null;
  revoked_at: string | null;
}

export interface CreatedKey extends ApiKey {
  key: string;
}

export interface UsageNumbers {
  requests: number;
  errors: number;
  attempts: number;
  input_tokens: number;
  output_tokens: number;
  cost: string;
}

export interface UsageReport {
  range: { start: string; end: string };
  group_by: string;
  totals: UsageNumbers;
  series: (UsageNumbers & { bucket: string; label?: string })[];
  providers: {
    provider: string;
    attempts: number;
    errors: number;
    error_rate: number;
  }[];
}

export interface RequestLog {
  id: string;
  request_id: string;
  attempt: number;
  is_final: boolean;
  api_key_id: string | null;
  api_key_name?: string | null;
  model: string;
  deployment: string | null;
  provider: string | null;
  upstream_model: string | null;
  stream: boolean;
  input_tokens: number;
  output_tokens: number;
  usage_estimated: boolean;
  cost: string;
  latency_ms: number;
  status: "success" | "error" | "cancelled";
  status_code: number;
  error: string | null;
  created_at: string;
}

export interface Deployment {
  name: string;
  alias: string;
  provider: string;
  upstream_model: string;
  input_price_per_1m: string;
  output_price_per_1m: string;
  position: number;
  breaker: "closed" | "open" | "half_open";
  consecutive_failures: number;
  total_failures: number;
  total_successes: number;
  retry_in_seconds: number | null;
  fault: {
    status_code: number | null;
    timeout: boolean;
    remaining: number | null;
    delay_ms: number;
  } | null;
}

// ---------------------------------------------------------------- calls

function query(
  params: Record<string, string | boolean | number | undefined | null>,
): string {
  const q = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) {
    if (v !== undefined && v !== null && v !== "") q.set(k, String(v));
  }
  const s = q.toString();
  return s ? `?${s}` : "";
}

export const api = {
  checkAdmin: (token: string) =>
    request<{ data: ApiKey[] }>("/admin/keys", {}, token),

  listKeys: () => request<{ data: ApiKey[] }>("/admin/keys"),
  createKey: (name: string) =>
    request<CreatedKey>("/admin/keys", {
      method: "POST",
      body: JSON.stringify({ name }),
    }),
  revokeKey: (id: string) =>
    request<ApiKey>(`/admin/keys/${id}`, { method: "DELETE" }),

  usage: (p: {
    start?: string;
    end?: string;
    key_id?: string;
    model?: string;
    group_by?: string;
  }) => request<UsageReport>(`/admin/usage${query(p)}`),
  requests: (p: {
    start?: string;
    end?: string;
    key_id?: string;
    model?: string;
    status?: string;
    limit?: number;
  }) => request<{ data: RequestLog[] }>(`/admin/requests${query(p)}`),
  request: (id: string) =>
    request<{ request_id: string; attempts: RequestLog[] }>(
      `/admin/requests/${id}`,
    ),

  deployments: () => request<{ data: Deployment[] }>("/admin/deployments"),
  setFault: (
    name: string,
    fault: { status_code?: number; timeout?: boolean; remaining?: number },
  ) =>
    request(`/admin/faults/${name}`, {
      method: "PUT",
      body: JSON.stringify(fault),
    }),
  clearFault: (name: string) =>
    request<void>(`/admin/faults/${name}`, { method: "DELETE" }),
  resetBreaker: (name: string) =>
    request<void>(`/admin/deployments/${name}/reset`, { method: "POST" }),
};

// ---------------------------------------------------------------- formatting

export function formatCost(value: string | number): string {
  const n = typeof value === "number" ? value : Number(value);
  if (!n) return "$0";
  if (n < 0.01) return `$${n.toFixed(6)}`;
  return `$${n.toFixed(4)}`;
}

export function formatDate(iso: string | null): string {
  if (!iso) return "—";
  // sqlite returns timestamps without a zone, they are UTC
  const date = new Date(/[zZ]|[+-]\d\d:\d\d$/.test(iso) ? iso : `${iso}Z`);
  return date.toLocaleString();
}

export function formatNumber(n: number): string {
  return n.toLocaleString();
}

export function vendorOf(upstreamModel: string | null): string {
  if (!upstreamModel) return "—";
  return upstreamModel.includes("/")
    ? upstreamModel.split("/")[0]
    : upstreamModel;
}

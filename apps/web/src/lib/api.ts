import type { RowError } from "./types";

export class ApiError extends Error {
  constructor(
    public status: number,
    public code: string,
    message: string,
    public rows?: RowError[],
  ) {
    super(message);
  }
}

/** Only a path on this site may be returned to after login. */
export function safeNext(next: string | null): string {
  if (!next || !next.startsWith("/")) return "/";
  const url = new URL(next, window.location.origin);
  if (url.origin !== window.location.origin || url.pathname.startsWith("//")) return "/";
  if (url.pathname === "/login") return "/";
  return url.pathname + url.search;
}

let leaving = false;

function goToLogin(): void {
  if (leaving || window.location.pathname === "/login") return;
  leaving = true;
  const next = window.location.pathname + window.location.search;
  // A full load, so nothing fetched for the old session stays in memory.
  // eslint-disable-next-line @next/next/no-location-assign-relative-destination
  window.location.assign(`/login?next=${encodeURIComponent(next)}`);
}

interface Options {
  method?: "GET" | "POST" | "PATCH" | "DELETE";
  json?: unknown;
  form?: FormData;
  headers?: Record<string, string>;
}

export async function api<T>(path: string, options: Options = {}): Promise<T> {
  const method = options.method ?? "GET";
  const headers: Record<string, string> = { ...options.headers };
  if (method !== "GET") headers["X-Requested-With"] = "realestate-os";
  if (options.json !== undefined) headers["Content-Type"] = "application/json";

  let response: Response;
  try {
    response = await fetch(`/api${path}`, {
      method,
      headers,
      body: options.form ?? (options.json === undefined ? undefined : JSON.stringify(options.json)),
      cache: "no-store",
    });
  } catch {
    throw new ApiError(0, "network", "Could not reach the server. Check your connection.");
  }
  if (response.status === 204) return undefined as T;
  const body = await response.json().catch(() => null);
  if (response.ok && body !== null) return body as T;

  if (response.status === 401 && path !== "/auth/login") goToLogin();
  const error = body?.error;
  if (error?.message) {
    throw new ApiError(response.status, error.code, error.message, error.rows);
  }
  if (response.status === 404 || response.status === 405) {
    throw new ApiError(response.status, "unavailable", "This is not available on the server yet.");
  }
  throw new ApiError(response.status, "server", "The server could not answer. Please try again.");
}

export function errorMessage(error: unknown): string {
  return error instanceof ApiError ? error.message : "Something went wrong. Please try again.";
}

export function query(params: Record<string, string | number | boolean | null | undefined>): string {
  const search = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value !== undefined && value !== null && value !== "") search.set(key, String(value));
  }
  const text = search.toString();
  return text ? `?${text}` : "";
}

export function newKey(): string {
  const bytes = crypto.getRandomValues(new Uint8Array(16));
  return Array.from(bytes, (b) => b.toString(16).padStart(2, "0")).join("");
}

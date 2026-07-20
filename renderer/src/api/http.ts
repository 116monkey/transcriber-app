/**
 * Shared HTTP helper for the renderer's backend clients.
 *
 * Owns the BASE URL, the BackendError class, and the request / textRequest
 * primitives. Domain-specific clients (backendClient, modelsClient, ...)
 * import `request` / `textRequest` from here so every call shares the
 * same error semantics and JSON parsing.
 */

export const BASE = 'http://127.0.0.1:8765';

/**
 * Thrown by every http helper on non-2xx replies or transport
 * failures. `status` is the HTTP status code, or 0 if the request never
 * reached the server. `detail` is the parsed JSON body when present,
 * the raw text otherwise, or null for empty bodies.
 */
export class BackendError extends Error {
  readonly status: number;
  readonly detail: unknown;

  constructor(status: number, detail: unknown, message?: string) {
    super(message ?? formatMessage(status, detail));
    this.name = 'BackendError';
    this.status = status;
    this.detail = detail;
  }
}

function formatMessage(status: number, detail: unknown): string {
  if (status === 0) {
    return typeof detail === 'string'
      ? `Network error: ${detail}`
      : 'Network error: backend unreachable';
  }
  // FastAPI's default error shape is { "detail": ... } — unwrap one level.
  // Inner may be a string (legacy) or a structured object like
  // { error, message, ... } from recording.py / export.py; surface
  // inner.message when present so the UI shows a human-readable line
  // instead of a bare "Backend <code>".
  if (detail && typeof detail === 'object' && 'detail' in detail) {
    const inner = (detail as { detail: unknown }).detail;
    if (typeof inner === 'string') return `Backend ${status}: ${inner}`;
    if (inner && typeof inner === 'object' && 'message' in inner) {
      const message = (inner as { message: unknown }).message;
      if (typeof message === 'string' && message.trim().length > 0) {
        // A structured human-readable message needs no technical prefix —
        // "Backend 409: Запись уже идёт" reads like a stack trace,
        // "Запись уже идёт" reads like an answer.
        return message;
      }
    }
  }
  return `Backend ${status}`;
}

type HttpMethod = 'GET' | 'POST' | 'PATCH' | 'DELETE';

interface RequestOptions {
  method: HttpMethod;
  path: string;
  body?: unknown;
}

export async function request<T>(opts: RequestOptions): Promise<T> {
  const init: RequestInit = {
    method: opts.method,
    headers:
      opts.body !== undefined ? { 'Content-Type': 'application/json' } : undefined,
    body: opts.body !== undefined ? JSON.stringify(opts.body) : undefined,
  };

  let response: Response;
  try {
    response = await fetch(BASE + opts.path, init);
  } catch (e) {
    throw new BackendError(0, e instanceof Error ? e.message : String(e));
  }

  if (response.status === 204) {
    return undefined as T;
  }

  const text = await response.text();
  const parsed: unknown = text.length === 0 ? null : safeParseJson(text);

  if (!response.ok) {
    throw new BackendError(response.status, parsed);
  }
  return parsed as T;
}

export async function textRequest(method: HttpMethod, path: string): Promise<string> {
  let response: Response;
  try {
    response = await fetch(BASE + path, { method });
  } catch (e) {
    throw new BackendError(0, e instanceof Error ? e.message : String(e));
  }
  const body = await response.text();
  if (!response.ok) {
    const detail = body.length === 0 ? null : safeParseJson(body);
    throw new BackendError(response.status, detail);
  }
  return body;
}

function safeParseJson(text: string): unknown {
  try {
    return JSON.parse(text);
  } catch {
    return text;
  }
}

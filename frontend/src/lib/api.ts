/* Thin fetch wrapper for the local FastAPI backend. Same-origin, so it works in a browser, in the
   packaged desktop webview, and offline. */
export class ApiError extends Error {
  status: number;
  constructor(msg: string, status: number) { super(msg); this.status = status; }
}

export async function api<T = any>(path: string, opts: RequestInit = {}): Promise<T> {
  const res = await fetch(path, opts);
  if (res.status === 204) return null as T;
  const body = await res.json().catch(() => ({}));
  if (!res.ok) throw new ApiError((body && body.detail) || res.statusText || "Request failed", res.status);
  return body as T;
}
export const getJSON = <T = any>(p: string) => api<T>(p);
export const sendJSON = <T = any>(p: string, method: string, data: unknown) =>
  api<T>(p, { method, headers: { "Content-Type": "application/json" }, body: JSON.stringify(data) });
export async function uploadFile<T = any>(path: string, file: File, extra?: Record<string, string>) {
  const fd = new FormData();
  fd.append("file", file);
  if (extra) for (const [k, v] of Object.entries(extra)) fd.append(k, v);
  return api<T>(path, { method: "POST", body: fd });
}
export function qs(params: Record<string, string | number | null | undefined | object>): string {
  const p = new URLSearchParams();
  for (const [k, v] of Object.entries(params)) {
    if (v == null || v === "") continue;
    p.set(k, typeof v === "object" ? JSON.stringify(v) : String(v));
  }
  const s = p.toString();
  return s ? `?${s}` : "";
}

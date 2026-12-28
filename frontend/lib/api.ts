"use client";
import { useCallback, useEffect, useRef, useState } from "react";
import type { components } from "./api-types";

export type Schemas = components["schemas"];
export interface Problem { code: string; message: string }
export interface Page<T> { items: T[]; next_cursor?: string | null; total: number; total_is_minimum: boolean; as_of: string }
export interface Loaded<T> { data: T | null; problem: Problem | null; loading: boolean; receivedAt: number | null; refresh: () => void }

export type Parameters = Record<string, string | number | boolean | null | undefined>;

export function address(path: string, parameters: Parameters = {}): string {
  const query = new URLSearchParams();
  for (const [key, value] of Object.entries(parameters)) if (value !== null && value !== undefined && value !== "") query.set(key, String(value));
  const text = query.toString();
  return `/api/console/v1/${path}${text ? `?${text}` : ""}`;
}

/** Polling must not keep a session alive for ever. Requests say whether somebody used the page in the last minute. */
let usedAt = Date.now();
if (typeof window !== "undefined") for (const kind of ["pointerdown", "keydown", "wheel", "touchstart"]) window.addEventListener(kind, () => { usedAt = Date.now(); }, { passive: true });

/** The session of this page. The shell sets it; the cookie itself is out of reach for scripts. */
const session = { csrf: "", ended: () => {} };
export const setSession = (csrf: string, ended: () => void) => { session.csrf = csrf; session.ended = ended; };

async function ask<T>(url: string, options: RequestInit): Promise<T> {
  const signal = options.signal;
  let answer: Response;
  try {
    answer = await fetch(url, { ...options, headers: { accept: "application/json", ...(Date.now() - usedAt < 60_000 ? { "x-user-active": "1" } : {}), ...options.headers } });
  } catch (error) {
    if (signal?.aborted) throw error;
    throw { code: "frontend_unavailable", message: "The frontend server does not answer" } satisfies Problem;
  }
  const body: unknown = await answer.json().catch(() => null);
  if (answer.ok && body !== null) return body as T;
  const found = body as Partial<Problem> | null;
  if (answer.status === 401 && found?.code === "signed_out") session.ended();
  throw { code: found?.code ?? "error", message: found?.message ?? `The request failed (${answer.status})` } satisfies Problem;
}

export const read = <T>(url: string, signal?: AbortSignal) => ask<T>(url, { signal });

/** Asks for one change. With `key`, repeating the call after a lost answer cannot do the same thing twice. */
export const change = <T>(path: string, body: unknown = {}, key?: string) => ask<T>(address(path), {
  method: "POST", body: JSON.stringify(body), signal: AbortSignal.timeout(20_000),
  headers: { "content-type": "application/json", "x-csrf-token": session.csrf, ...(key ? { "idempotency-key": key } : {}) },
});

/** One change at a time, with the state a form or dialog needs. */
export function useChange() {
  const [busy, setBusy] = useState(false);
  const [problem, setProblem] = useState<Problem | null>(null);
  const run = useCallback(async <T,>(action: () => Promise<T>): Promise<T | null> => {
    setBusy(true); setProblem(null);
    try { return await action(); } catch (error) {
      setProblem(error && typeof error === "object" && "message" in error ? { code: "error", ...(error as object), message: String((error as Problem).message) } as Problem : { code: "error", message: "The request failed" });
      return null;
    } finally { setBusy(false); }
  }, []);
  return { busy, problem, run, clear: useCallback(() => setProblem(null), []) };
}

/**
 * Reads one address and, with `every`, repeats it while the page is visible. After a failure the last good data stays, together with
 * the problem and its age, so a page can say that it is old instead of going blank. A null address reads nothing.
 */
export function useApi<T>(url: string | null, every?: number): Loaded<T> {
  const [state, setState] = useState<{ url: string | null; data: T | null; problem: Problem | null; receivedAt: number | null }>({ url: null, data: null, problem: null, receivedAt: null });
  const [round, setRound] = useState(0);
  const running = useRef<AbortController | null>(null);
  useEffect(() => {
    if (!url) return;
    const load = async () => {
      running.current?.abort();
      const controller = running.current = new AbortController();
      try {
        const data = await read<T>(url, controller.signal);
        if (!controller.signal.aborted) setState({ url, data, problem: null, receivedAt: Date.now() });
      } catch (problem) {
        if (!controller.signal.aborted) setState((old) => ({ url, data: old.url === url ? old.data : null, receivedAt: old.url === url ? old.receivedAt : null, problem: problem as Problem }));
      }
    };
    void load();
    const timer = every ? setInterval(() => { if (!document.hidden) void load(); }, every) : undefined;
    return () => { clearInterval(timer); running.current?.abort(); };
  }, [url, every, round]);
  const refresh = useCallback(() => setRound((value) => value + 1), []);
  const current = state.url === url;
  return { data: current ? state.data : null, problem: current ? state.problem : null, loading: url !== null && !current, receivedAt: current ? state.receivedAt : null, refresh };
}

/** One page at a time. The cursors already visited allow going back without repeating or losing a row. */
export function usePages<T>(path: string, parameters: Parameters = {}, limit = 25, every?: number) {
  const base = address(path, { ...parameters, limit });
  const [place, setPlace] = useState<{ base: string; cursors: string[] }>({ base, cursors: [] });
  const cursors = place.base === base ? place.cursors : [];
  const loaded = useApi<Page<T>>(address(path, { ...parameters, limit, cursor: cursors.at(-1) }), every);
  const next = loaded.data?.next_cursor;
  return {
    ...loaded, start: cursors.length * limit,
    pager: loaded.data && {
      shown: loaded.data.items.length, total: loaded.data.total, minimum: loaded.data.total_is_minimum, start: cursors.length * limit, hasNext: Boolean(next),
      onBack: () => setPlace({ base, cursors: cursors.slice(0, -1) }), onNext: () => { if (next) setPlace({ base, cursors: [...cursors, next] }); },
    },
  };
}

export function useNow(every = 5000): number {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => { const timer = setInterval(() => setNow(Date.now()), every); return () => clearInterval(timer); }, [every]);
  return now;
}

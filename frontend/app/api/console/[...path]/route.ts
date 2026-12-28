import { changePath, FORWARDED, loopback, upstreamPath } from "@/lib/gateway";

export const dynamic = "force-dynamic";
const MAX_BODY = 32 * 1024;

const problem = (status: number, code: string, message: string) => Response.json({ code, message }, { status, headers: { "cache-control": "no-store" } });

/** Passes a known request to the console API, which checks session, origin, confirmation token and role. Nothing is decided here. */
async function forward(request: Request, path: string | null, body?: string): Promise<Response> {
  if (!path) return problem(404, "not_found", "Unknown console route");
  const base = loopback(process.env.TENSORRAMP_CONSOLE_API ?? "http://127.0.0.1:8010");
  if (!base) return problem(500, "configuration", "TENSORRAMP_CONSOLE_API must be a plain loopback address");
  const target = new URL(path, base);
  target.search = new URL(request.url).search;
  const headers = new Headers({ accept: "application/json" });
  for (const name of FORWARDED) { const value = request.headers.get(name); if (value) headers.set(name, value); }
  try {
    const answer = await fetch(target, { method: request.method, headers, body, cache: "no-store", redirect: "error", signal: AbortSignal.timeout(15_000) });
    const result = new Headers({ "content-type": "application/json", "cache-control": "no-store" });
    for (const cookie of answer.headers.getSetCookie()) result.append("set-cookie", cookie);
    const wait = answer.headers.get("retry-after");
    if (wait) result.set("retry-after", wait);
    return new Response(await answer.text(), { status: answer.status, headers: result });
  } catch {
    return problem(502, "console_api_unavailable", "The console API is not running");
  }
}

type Context = { params: Promise<{ path: string[] }> };

export async function GET(request: Request, context: Context) {
  return forward(request, upstreamPath((await context.params).path));
}

/** Next.js answers every other method with 405. */
export async function POST(request: Request, context: Context) {
  const path = changePath((await context.params).path);
  if (!path) return problem(404, "not_found", "Unknown console route");
  if (Number(request.headers.get("content-length") ?? NaN) > MAX_BODY) return problem(413, "too_large", "The request is too large");
  const body = await request.text();
  if (body.length > MAX_BODY) return problem(413, "too_large", "The request is too large");
  return forward(request, path, body);
}

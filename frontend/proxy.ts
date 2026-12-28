import { NextResponse, type NextRequest } from "next/server";
import { contentPolicy, servedHost } from "@/lib/gateway";

const development = process.env.NODE_ENV === "development";

export function proxy(request: NextRequest) {
  if (!servedHost(request.headers.get("host"), process.env.TENSORRAMP_PUBLIC_ORIGIN)) return new NextResponse("This address is not served here.", { status: 421 });
  const policy = contentPolicy(Buffer.from(crypto.getRandomValues(new Uint8Array(16))).toString("base64"), development);
  const headers = new Headers(request.headers);
  headers.set("content-security-policy", policy);  // Next.js reads the number from here and puts it on its own scripts
  headers.set("x-nonce", /nonce-([^']+)/.exec(policy)![1]!);
  const response = NextResponse.next({ request: { headers } });
  response.headers.set("content-security-policy", policy);
  return response;
}

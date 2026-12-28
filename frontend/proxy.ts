import { NextResponse, type NextRequest } from "next/server";
import { localHost } from "@/lib/gateway";

export function proxy(request: NextRequest) {
  return localHost(request.headers.get("host")) ? NextResponse.next() : new NextResponse("This frontend is only available on this machine.", { status: 421 });
}

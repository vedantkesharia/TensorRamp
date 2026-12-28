import type { NextConfig } from "next";
import path from "node:path";

const development = process.env.NODE_ENV === "development";
// Next.js places small inline scripts in every page, so inline scripts stay allowed. Nothing may load from or connect to another host.
const policy = [
  "default-src 'self'", `script-src 'self' 'unsafe-inline'${development ? " 'unsafe-eval'" : ""}`, "style-src 'self' 'unsafe-inline'",
  "img-src 'self' data:", "font-src 'self'", `connect-src 'self'${development ? " ws://127.0.0.1:3100" : ""}`, "object-src 'none'",
  "base-uri 'self'", "form-action 'none'", "frame-ancestors 'none'",
].join("; ");

const config: NextConfig = {
  poweredByHeader: false,
  reactStrictMode: true,
  devIndicators: false,
  outputFileTracingRoot: path.join(import.meta.dirname),
  turbopack: { root: import.meta.dirname },
  images: { unoptimized: true },
  headers: async () => [{
    source: "/:path*",
    headers: [
      { key: "Content-Security-Policy", value: policy }, { key: "X-Content-Type-Options", value: "nosniff" },
      { key: "Referrer-Policy", value: "no-referrer" }, { key: "X-Frame-Options", value: "DENY" },
      { key: "Permissions-Policy", value: "camera=(), microphone=(), geolocation=()" }, { key: "Cross-Origin-Resource-Policy", value: "same-origin" },
    ],
  }],
};
export default config;

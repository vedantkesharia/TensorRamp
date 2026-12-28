import type { Metadata, Viewport } from "next";
import { headers } from "next/headers";
import type { ReactNode } from "react";
import "@fontsource-variable/archivo/wdth.css";
import "@fontsource-variable/jetbrains-mono/wght.css";
import "./globals.css";

export const metadata: Metadata = {
  title: { default: "TensorRamp", template: "%s · TensorRamp" },
  description: "ML infrastructure for training that survives lost workers: scheduling, checkpoint recovery and LoRA serving benchmarks.",
};
export const viewport: Viewport = { width: "device-width", initialScale: 1 };

// Runs before the first paint, so that a stored choice does not flash.
const theme = `try{var t=localStorage.getItem("tensorramp-theme")}catch(e){}document.documentElement.dataset.theme=t==="dark"||t==="light"?t:matchMedia("(prefers-color-scheme: dark)").matches?"dark":"light"`;

export default async function RootLayout({ children }: { children: ReactNode }) {
  const nonce = (await headers()).get("x-nonce") ?? undefined;
  return (
    <html lang="en" suppressHydrationWarning>
      <head><script nonce={nonce} suppressHydrationWarning dangerouslySetInnerHTML={{ __html: theme }} /></head>
      <body>
        <a href="#main" className="sr-only z-50 bg-ink px-3 py-2 text-on-ink focus:not-sr-only focus:fixed focus:left-3 focus:top-3">Skip to content</a>
        {children}
      </body>
    </html>
  );
}

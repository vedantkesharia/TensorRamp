import type { Metadata } from "next";
import { Suspense, type ReactNode } from "react";
import { Shell } from "@/components/console/shell";
import { Loading } from "@/components/ui/states";

export const metadata: Metadata = { title: { default: "Console", template: "%s · TensorRamp console" }, robots: { index: false } };

export default function ConsoleLayout({ children }: { children: ReactNode }) {
  return <Shell><Suspense fallback={<Loading />}>{children}</Suspense></Shell>;
}

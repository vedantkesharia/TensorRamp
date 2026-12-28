"use client";
import { Panel } from "@/components/ui/panel";
import { Failure } from "@/components/ui/states";

export default function ConsoleError({ reset }: { error: Error; reset: () => void }) {
  return <Panel flush><Failure problem={{ code: "page", message: "This page could not be drawn. The rest of the console still works." }} retry={reset} /></Panel>;
}

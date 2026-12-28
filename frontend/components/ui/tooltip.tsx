"use client";
import * as Radix from "@radix-ui/react-tooltip";
import type { ReactNode } from "react";

/** Extra detail for an element that already makes sense without it. */
export function Tip({ text, children }: { text: ReactNode; children: ReactNode }) {
  return (
    <Radix.Provider delayDuration={250}>
      <Radix.Root>
        <Radix.Trigger asChild>{children}</Radix.Trigger>
        <Radix.Portal>
          <Radix.Content sideOffset={6} collisionPadding={12} className="fade z-50 max-w-72 rounded-md bg-ink px-2.5 py-1.5 text-xs leading-relaxed text-on-ink">{text}</Radix.Content>
        </Radix.Portal>
      </Radix.Root>
    </Radix.Provider>
  );
}

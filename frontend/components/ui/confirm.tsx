"use client";
import * as Dialog from "@radix-ui/react-dialog";
import type { ReactNode } from "react";
import type { Problem } from "@/lib/api";
import { Button } from "./button";
import { Notice } from "./form";

/** Asks before something that cannot be undone. The safe answer has the focus. */
export function Confirm({ open, onClose, title, children, action, onConfirm, busy, problem, danger, back = "Go back" }: {
  open: boolean; onClose: () => void; title: string; children: ReactNode; action: string; onConfirm: () => void; busy: boolean; problem: Problem | null; danger?: boolean; back?: string;
}) {
  return (
    <Dialog.Root open={open} onOpenChange={(next) => { if (!next && !busy) onClose(); }}>
      <Dialog.Portal>
        <Dialog.Overlay className="fade fixed inset-0 z-40 bg-black/45" />
        <Dialog.Content className="fade fixed left-1/2 top-1/2 z-50 max-h-[90dvh] w-[27rem] max-w-[calc(100vw-2rem)] -translate-x-1/2 -translate-y-1/2 overflow-y-auto rounded-lg border border-line-strong bg-surface p-5">
          <Dialog.Title className="heading text-[1.0625rem]">{title}</Dialog.Title>
          <Dialog.Description asChild><div className="mt-2 space-y-2 text-soft">{children}</div></Dialog.Description>
          <Notice problem={problem} className="mt-3" />
          <div className="mt-5 flex flex-wrap justify-end gap-2">
            <Dialog.Close asChild><Button size="md" disabled={busy}>{back}</Button></Dialog.Close>
            <Button size="md" variant={danger ? "danger" : "solid"} disabled={busy} onClick={onConfirm}>{busy ? "Working…" : action}</Button>
          </div>
        </Dialog.Content>
      </Dialog.Portal>
    </Dialog.Root>
  );
}

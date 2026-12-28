"use client";
import { Ban, RotateCcw } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { useRef, useState } from "react";
import { Button } from "@/components/ui/button";
import { Confirm } from "@/components/ui/confirm";
import { change, useChange, type Schemas } from "@/lib/api";
import { short } from "@/lib/format";

const link = "underline decoration-line-strong underline-offset-2 hover:decoration-ink";

/** Shows only what the API allows for this job and account at this moment. */
export function JobActions({ detail, refresh }: { detail: Schemas["JobDetail"]; refresh: () => void }) {
  const router = useRouter();
  const { job, actions, submission } = detail;
  const [open, setOpen] = useState<"cancel" | "retry" | null>(null);
  const { busy, problem, run, clear } = useChange();
  const key = useRef("");  // one key per opened dialog: a second click cannot create a second job
  const show = (what: "cancel" | "retry") => { clear(); key.current = crypto.randomUUID(); setOpen(what); };
  const cancel = async () => { if (await run(() => change<Schemas["Cancelled"]>(`jobs/${job.id}/cancel`))) { setOpen(null); refresh(); } };
  const retry = async () => { const made = await run(() => change<Schemas["Submitted"]>(`jobs/${job.id}/retry`, {}, key.current)); if (made) { setOpen(null); router.push(`/console/jobs/${made.job_id}`); } };
  const held = job.status === "cancelled" && detail.reservations.some((row) => row.state !== "released");
  return (
    <>
      {held && <p role="status" className="border-l-2 border-warn pl-3 text-[0.8125rem] text-soft"><strong className="font-semibold text-ink">Cancelled, capacity still held.</strong> It is released once the end of the container has been verified.</p>}
      {(submission?.retry_of || submission?.retried_as) && (
        <p className="text-[0.8125rem] text-soft">
          {submission.retry_of && <>Repeats job <Link className={link} href={`/console/jobs/${submission.retry_of}`}>{short(submission.retry_of)}</Link>. </>}
          {submission.retried_as && <>Was submitted again as <Link className={link} href={`/console/jobs/${submission.retried_as}`}>{short(submission.retried_as)}</Link>.</>}
        </p>
      )}
      {actions.length > 0 && (
        <div className="flex flex-wrap gap-2">
          {actions.includes("cancel") && <Button size="md" onClick={() => show("cancel")}><Ban aria-hidden="true" />Cancel job</Button>}
          {actions.includes("retry") && <Button size="md" onClick={() => show("retry")}><RotateCcw aria-hidden="true" />Submit again</Button>}
        </div>
      )}
      <Confirm open={open === "cancel"} onClose={() => setOpen(null)} title="Cancel this job?" action="Cancel job" back="Keep it" danger busy={busy} problem={problem} onConfirm={() => void cancel()}>
        <p>{job.status === "queued" ? "It leaves the queue and does not start." : "Its worker loses the right to write at once, and the container is stopped. Work since the last accepted checkpoint is lost."}</p>
        <p>This cannot be undone. Checkpoints and history stay.</p>
      </Confirm>
      <Confirm open={open === "retry"} onClose={() => setOpen(null)} title="Submit this job again?" action="Submit again" busy={busy} problem={problem} onConfirm={() => void retry()}>
        <p>A new job with the same settings starts from step 0. It does not continue from a checkpoint of this one.</p>
        <p>This job and its history stay as they are.</p>
      </Confirm>
    </>
  );
}

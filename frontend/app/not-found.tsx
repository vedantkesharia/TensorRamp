import Link from "next/link";
import { Logo } from "@/components/logo";
import { buttonStyle } from "@/components/ui/button";

export default function NotFound() {
  return <main id="main" className="mx-auto flex min-h-dvh max-w-xl flex-col items-start justify-center gap-4 px-6"><Logo /><h1 className="heading text-2xl">This page does not exist</h1><p className="text-soft">The address may be mistyped, or the record belongs to another environment.</p><Link href="/console" className={buttonStyle({})}>Open console</Link></main>;
}

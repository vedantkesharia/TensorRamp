import type { Metadata } from "next";
import Link from "next/link";
import { Suspense } from "react";
import { Logo } from "@/components/logo";
import { LoginForm } from "@/components/console/login-form";
import { ThemeToggle } from "@/components/theme-toggle";

export const metadata: Metadata = { title: "Sign in", robots: { index: false } };

export default function LoginPage() {
  return (
    <div className="flex min-h-dvh flex-col">
      <header className="flex h-16 items-center justify-between px-5 sm:px-8"><Link href="/" aria-label="TensorRamp home"><Logo /></Link><ThemeToggle /></header>
      <main id="main" className="mx-auto flex w-full max-w-[22rem] flex-1 flex-col justify-center px-5 pb-28">
        <Suspense><LoginForm /></Suspense>
      </main>
    </div>
  );
}

"use client";
import { usePathname, useSearchParams } from "next/navigation";
import { useCallback } from "react";

/** Filters live in the address, so that a view can be reloaded, shared and left with the back button. */
export function useQuery(): [URLSearchParams, (changes: Record<string, string | null>) => void] {
  const parameters = useSearchParams(), path = usePathname();
  const change = useCallback((changes: Record<string, string | null>) => {
    const next = new URLSearchParams(window.location.search);
    for (const [key, value] of Object.entries(changes)) if (value) next.set(key, value); else next.delete(key);
    // Changes the address at once. The router does it a moment later, and a second change in between would undo the first.
    window.history.replaceState(null, "", next.size ? `${path}?${next}` : path);
  }, [path]);
  return [parameters, change];
}

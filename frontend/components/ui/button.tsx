import { cva, type VariantProps } from "class-variance-authority";
import type { ComponentProps } from "react";
import { cn } from "@/lib/cn";

export const buttonStyle = cva(
  "inline-flex shrink-0 items-center justify-center gap-1.5 whitespace-nowrap rounded-md font-medium transition-colors disabled:opacity-45 [&_svg]:size-4 [&_svg]:shrink-0",
  {
    variants: {
      variant: {
        solid: "bg-ink text-on-ink hover:bg-soft",
        outline: "border border-line-strong bg-surface text-ink hover:border-ink",
        danger: "bg-bad text-white hover:opacity-90 dark:text-black",
        quiet: "text-soft hover:bg-sunken hover:text-ink",
      },
      size: { sm: "h-8 px-2.5 text-[0.8125rem]", md: "h-9 px-3.5 text-sm", lg: "h-11 px-5 text-[0.9375rem]", icon: "size-9" },
    },
    defaultVariants: { variant: "outline", size: "sm" },
  },
);

export function Button({ className, variant, size, type = "button", ...props }: ComponentProps<"button"> & VariantProps<typeof buttonStyle>) {
  return <button type={type} className={cn(buttonStyle({ variant, size }), className)} {...props} />;
}

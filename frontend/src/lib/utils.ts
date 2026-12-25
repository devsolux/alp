import { clsx, type ClassValue } from "clsx"
import { extendTailwindMerge } from "tailwind-merge"

// index.css adds the `footnote`, `callout` and `title` sizes to the type scale. Without
// this, tailwind-merge reads `text-footnote` as a colour and drops it whenever a
// `text-fg*` class follows.
const twMerge = extendTailwindMerge({
  extend: { theme: { text: ["footnote", "callout", "title"] } },
})

export function cn(...inputs: ClassValue[]) {
  return twMerge(clsx(inputs))
}

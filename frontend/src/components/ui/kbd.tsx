import * as React from "react"

import { cn } from "@/lib/utils"

/** A keyboard key or shortcut, such as `<Kbd>{shortcutLabel('K')}</Kbd>`. */
function Kbd({ className, ...props }: React.ComponentProps<"kbd">) {
  return (
    <kbd
      dir="ltr"
      data-slot="kbd"
      className={cn(
        "inline-flex h-5 min-w-5 items-center justify-center rounded-[5px] border border-line bg-fill-1 px-1 font-sans text-footnote font-medium text-fg-2 tabular-nums",
        className,
      )}
      {...props}
    />
  )
}

export { Kbd }

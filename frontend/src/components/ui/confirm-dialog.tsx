import * as React from "react"
import { AlertDialog as AlertDialogPrimitive } from "@base-ui/react/alert-dialog"

import { cn } from "@/lib/utils"
import { Button } from "@/components/ui/button"
import { useTranslation } from '@/lib/i18n'

/**
 * A confirmation for an action that cannot be undone, such as deleting a
 * model or an agent. It is an alert dialog: focus starts on Cancel, so
 * Return never deletes by accident, and Escape cancels.
 *
 * Use it only for irreversible actions. Anything that can be undone should
 * act at once and offer Undo in a toast instead.
 */
function ConfirmDialog({
  open,
  onOpenChange,
  title,
  description,
  confirmLabel,
  cancelLabel,
  destructive = false,
  onConfirm,
}: {
  open: boolean
  onOpenChange: (open: boolean) => void
  title: string
  description?: React.ReactNode
  /** Names the action: "Delete Model", never "OK". */
  confirmLabel: string
  cancelLabel?: string
  destructive?: boolean
  onConfirm: () => void | Promise<void>
}) {
  const t = useTranslation()
  const cancelRef = React.useRef<HTMLButtonElement>(null)
  const [busy, setBusy] = React.useState(false)

  const handleConfirm = async () => {
    setBusy(true)
    try {
      await onConfirm()
      onOpenChange(false)
    } finally {
      setBusy(false)
    }
  }

  return (
    <AlertDialogPrimitive.Root open={open} onOpenChange={(next) => !busy && onOpenChange(next)}>
      <AlertDialogPrimitive.Portal>
        <AlertDialogPrimitive.Backdrop
          className="fixed inset-0 z-50 bg-black/30 duration-150 dark:bg-black/55 data-open:animate-in data-open:fade-in-0 data-closed:animate-out data-closed:fade-out-0"
        />
        <AlertDialogPrimitive.Popup
          initialFocus={cancelRef}
          className={cn(
            "fixed top-1/2 left-1/2 z-50 grid w-full max-w-[calc(100%-2rem)] -translate-x-1/2 -translate-y-1/2 gap-3 rounded-xl bg-elevated p-5 text-sm text-fg shadow-overlay ring-1 ring-line outline-none sm:max-w-md",
            "duration-150 data-open:animate-in data-open:fade-in-0 data-open:zoom-in-95 data-closed:animate-out data-closed:fade-out-0 data-closed:zoom-out-95",
          )}
        >
          <AlertDialogPrimitive.Title className="text-base leading-snug font-semibold">
            {title}
          </AlertDialogPrimitive.Title>
          {description && (
            <AlertDialogPrimitive.Description className="text-sm text-fg-2">
              {description}
            </AlertDialogPrimitive.Description>
          )}
          <div className="mt-2 flex flex-col-reverse gap-2 sm:flex-row sm:justify-end">
            <AlertDialogPrimitive.Close
              ref={cancelRef}
              disabled={busy}
              render={<Button variant="outline" size="lg" className="px-4" />}
            >
              {cancelLabel ?? t('Cancel')}
            </AlertDialogPrimitive.Close>
            <Button
              variant={destructive ? "destructive" : "default"}
              size="lg"
              className="px-4"
              disabled={busy}
              onClick={handleConfirm}
            >
              {confirmLabel}
            </Button>
          </div>
        </AlertDialogPrimitive.Popup>
      </AlertDialogPrimitive.Portal>
    </AlertDialogPrimitive.Root>
  )
}

export { ConfirmDialog }

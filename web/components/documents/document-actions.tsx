"use client"

import { MoreHorizontalIcon, RotateCwIcon, Trash2Icon } from "lucide-react"
import { useState } from "react"

import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from "@/components/ui/alert-dialog"
import { Button } from "@/components/ui/button"
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuGroup,
  DropdownMenuItem,
  DropdownMenuTrigger,
} from "@/components/ui/dropdown-menu"
import { toast } from "@/components/ui/toast"
import { ApiError } from "@/lib/api/client"
import { useDeleteDocument, useRetryDocument } from "@/lib/api/queries"
import type { Document } from "@/lib/api/types"

function failed(title: string, error: unknown) {
  toast.add({
    title,
    description: error instanceof ApiError ? error.message : "Try again shortly.",
    type: "error",
  })
}

export function DocumentActions({
  document,
  onDeleted,
}: {
  document: Document
  onDeleted?: () => void
}) {
  const retry = useRetryDocument()
  const remove = useDeleteDocument()
  const [confirming, setConfirming] = useState(false)
  const canRetry = document.status === "failed" || document.status === "completed_with_issues"

  return (
    <>
      <DropdownMenu>
        <DropdownMenuTrigger
          render={<Button variant="ghost" size="icon" aria-label={`Actions for ${document.filename}`} />}
        >
          <MoreHorizontalIcon />
        </DropdownMenuTrigger>
        <DropdownMenuContent align="end">
          <DropdownMenuGroup>
            {canRetry && (
              <DropdownMenuItem
                disabled={retry.isPending}
                onClick={() =>
                  retry.mutate(document.id, {
                    onSuccess: () => toast.add({ title: "Retrying the parts that failed" }),
                    onError: (error) => failed("Could not retry", error),
                  })
                }
              >
                <RotateCwIcon />
                Retry failed parts
              </DropdownMenuItem>
            )}
            <DropdownMenuItem variant="destructive" onClick={() => setConfirming(true)}>
              <Trash2Icon />
              Delete
            </DropdownMenuItem>
          </DropdownMenuGroup>
        </DropdownMenuContent>
      </DropdownMenu>
      <AlertDialog open={confirming} onOpenChange={setConfirming}>
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>Delete {document.filename}?</AlertDialogTitle>
            <AlertDialogDescription>
              The file and everything read from it are removed. This cannot be undone.
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel>Cancel</AlertDialogCancel>
            <AlertDialogAction
              variant="destructive"
              disabled={remove.isPending}
              onClick={() =>
                remove.mutate(document.id, {
                  onSuccess: () => {
                    setConfirming(false)
                    onDeleted?.()
                  },
                  onError: (error) => failed("Could not delete", error),
                })
              }
            >
              Delete
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </>
  )
}

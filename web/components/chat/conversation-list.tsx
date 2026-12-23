"use client"

import { PlusIcon, Trash2Icon } from "lucide-react"
import Link from "next/link"
import { useRouter } from "next/navigation"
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
import { Skeleton } from "@/components/ui/skeleton"
import { toast } from "@/components/ui/toast"
import { LoadError } from "@/components/load-error"
import { ApiError } from "@/lib/api/client"
import { useConversations, useDeleteConversation } from "@/lib/api/queries"
import type { Conversation } from "@/lib/api/types"
import { cn } from "@/lib/utils"

export function ConversationList({ activeId, onNavigate }: { activeId: string | null; onNavigate?: () => void }) {
  const router = useRouter()
  const conversations = useConversations()
  const remove = useDeleteConversation()
  const [deleting, setDeleting] = useState<Conversation | null>(null)

  function confirmDelete(id: string) {
    remove.mutate(id, {
      onSuccess: () => {
        setDeleting(null)
        if (id === activeId) router.push("/chat")
      },
      onError: (error) =>
        toast.add({
          title: "Could not delete the conversation",
          description: error instanceof ApiError ? error.message : "Try again shortly.",
          type: "error",
        }),
    })
  }

  return (
    <nav aria-label="Conversations" className="flex min-h-0 flex-1 flex-col gap-4 p-3">
      <Button variant="outline" className="bg-card" nativeButton={false} render={<Link href="/chat" onClick={onNavigate} />}>
        <PlusIcon data-icon="inline-start" />
        New conversation
      </Button>
      {conversations.isError && (
        <LoadError title="Conversations could not be loaded" error={conversations.error} onRetry={conversations.refetch} />
      )}
      <ul className="flex min-h-0 flex-1 flex-col gap-0.5 overflow-y-auto">
        {conversations.isPending &&
          [0, 1, 2].map((key) => (
            <li key={key}>
              <Skeleton className="h-8 w-full" />
            </li>
          ))}
        {conversations.data?.items.map((conversation) => (
          <li key={conversation.id} className="group flex items-center gap-1 rounded-md transition-colors hover:bg-sidebar-accent has-aria-[current=page]:bg-sidebar-accent">
            <Link
              href={`/chat/${conversation.id}`}
              onClick={onNavigate}
              aria-current={conversation.id === activeId ? "page" : undefined}
              className={cn(
                "min-w-0 flex-1 truncate rounded-md px-2 py-1.5 text-sm text-muted-foreground outline-none focus-visible:ring-3 focus-visible:ring-ring/50",
                conversation.id === activeId && "font-medium text-foreground"
              )}
            >
              {conversation.title || "New conversation"}
            </Link>
            <Button
              variant="ghost"
              size="icon-sm"
              className="opacity-0 transition-opacity group-hover:opacity-100 focus-visible:opacity-100 max-md:opacity-100"
              aria-label={`Delete ${conversation.title || "conversation"}`}
              onClick={() => setDeleting(conversation)}
            >
              <Trash2Icon />
            </Button>
          </li>
        ))}
      </ul>
      <AlertDialog open={deleting !== null} onOpenChange={(open) => !open && setDeleting(null)}>
        <AlertDialogContent>
          <AlertDialogHeader>
            <AlertDialogTitle>Delete this conversation?</AlertDialogTitle>
            <AlertDialogDescription>
              {deleting?.title ? `"${deleting.title}" and its answers are removed.` : "Its questions and answers are removed."}{" "}
              This cannot be undone.
            </AlertDialogDescription>
          </AlertDialogHeader>
          <AlertDialogFooter>
            <AlertDialogCancel>Cancel</AlertDialogCancel>
            <AlertDialogAction
              variant="destructive"
              disabled={remove.isPending}
              onClick={() => deleting && confirmDelete(deleting.id)}
            >
              Delete
            </AlertDialogAction>
          </AlertDialogFooter>
        </AlertDialogContent>
      </AlertDialog>
    </nav>
  )
}

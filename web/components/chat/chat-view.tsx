"use client"

import { FileSearchIcon, PanelLeftIcon } from "lucide-react"
import { useRouter } from "next/navigation"
import { useState } from "react"

import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert"
import { Bubble, BubbleContent } from "@/components/ui/bubble"
import { Button } from "@/components/ui/button"
import {
  Empty,
  EmptyDescription,
  EmptyHeader,
  EmptyMedia,
  EmptyTitle,
} from "@/components/ui/empty"
import { Message, MessageContent } from "@/components/ui/message"
import {
  MessageScroller,
  MessageScrollerButton,
  MessageScrollerContent,
  MessageScrollerItem,
  MessageScrollerProvider,
  MessageScrollerViewport,
} from "@/components/ui/message-scroller"
import {
  ResizableHandle,
  ResizablePanel,
  ResizablePanelGroup,
} from "@/components/ui/resizable"
import {
  Sheet,
  SheetContent,
  SheetHeader,
  SheetTitle,
  SheetTrigger,
} from "@/components/ui/sheet"
import { Skeleton } from "@/components/ui/skeleton"
import { Answer } from "@/components/chat/answer"
import { Composer } from "@/components/chat/composer"
import { ConversationList } from "@/components/chat/conversation-list"
import {
  SourcePanel,
  targetOf,
  type SourceTarget,
} from "@/components/chat/source-panel"
import { isActive, useLiveAnswer } from "@/components/chat/use-live-answer"
import { formatDate } from "@/components/documents/format"
import { LoadError } from "@/components/load-error"
import { useIsMobile } from "@/hooks/use-mobile"
import { ApiError } from "@/lib/api/client"
import {
  useAsk,
  useCancel,
  useCreateConversation,
  useMessages,
} from "@/lib/api/queries"
import type { Citation, Message as MessageData } from "@/lib/api/types"

function Turn({
  message,
  onOpen,
}: {
  message: MessageData
  onOpen: (citation: Citation) => void
}) {
  const live = useLiveAnswer(message)
  return (
    <>
      <MessageScrollerItem messageId={`${message.id}-question`} scrollAnchor>
        <Message align="end">
          <MessageContent>
            <Bubble variant="secondary" align="end">
              <BubbleContent className="whitespace-pre-wrap">
                {message.question}
              </BubbleContent>
            </Bubble>
          </MessageContent>
        </Message>
      </MessageScrollerItem>
      <MessageScrollerItem messageId={message.id}>
        <Message align="start">
          <MessageContent className="w-full">
            <Answer
              message={message}
              live={isActive(message) ? live : null}
              onOpen={onOpen}
            />
          </MessageContent>
        </Message>
      </MessageScrollerItem>
    </>
  )
}

function askError(error: ApiError): { title: string; message: string } {
  if (error.detail.code.endsWith("_limit_reached") || error.status === 429) {
    const reset = error.detail.resets_at
      ? ` You can ask again from ${formatDate(error.detail.resets_at)}.`
      : ""
    return { title: "Limit reached", message: `${error.message}${reset}` }
  }
  return { title: "The question was not sent", message: error.message }
}

export function ChatView({
  conversationId,
  maxQuestionLength,
}: {
  conversationId: string | null
  maxQuestionLength: number
}) {
  const router = useRouter()
  const mobile = useIsMobile()
  const messages = useMessages(conversationId)
  const create = useCreateConversation()
  const ask = useAsk(conversationId)
  const cancel = useCancel()
  const [source, setSource] = useState<SourceTarget | null>(null)
  const [listOpen, setListOpen] = useState(false)
  const [error, setError] = useState<{ title: string; message: string } | null>(
    null
  )

  const items = messages.data ?? []
  const running = items.find(isActive) ?? null

  async function onAsk(question: string): Promise<boolean> {
    setError(null)
    try {
      const conversation = conversationId ?? (await create.mutateAsync()).id
      await ask.mutateAsync({ conversation, question })
      if (conversationId === null) router.push(`/chat/${conversation}`)
      return true
    } catch (reason) {
      setError(
        reason instanceof ApiError
          ? askError(reason)
          : {
              title: "The question was not sent",
              message: "Try again shortly.",
            }
      )
      return false
    }
  }

  const open = (citation: Citation) => setSource(targetOf(citation))

  const thread = (
    <div className="flex h-full min-h-0 flex-1 flex-col">
      <div className="flex h-12 shrink-0 items-center gap-2 border-b px-3 md:hidden">
        <Sheet open={listOpen} onOpenChange={setListOpen}>
          <SheetTrigger
            render={
              <Button variant="ghost" size="icon" aria-label="Conversations" />
            }
          >
            <PanelLeftIcon />
          </SheetTrigger>
          <SheetContent side="left" className="flex flex-col">
            <SheetHeader>
              <SheetTitle>Conversations</SheetTitle>
            </SheetHeader>
            <ConversationList
              activeId={conversationId}
              onNavigate={() => setListOpen(false)}
            />
          </SheetContent>
        </Sheet>
        <span className="text-sm font-medium">Chat</span>
      </div>
      <MessageScrollerProvider autoScroll>
        <MessageScroller className="flex-1">
          <MessageScrollerViewport>
            <MessageScrollerContent className="mx-auto w-full max-w-4xl px-4 py-8 sm:px-6 2xl:max-w-5xl">
              {conversationId !== null && messages.isPending && (
                <Skeleton className="h-24 w-full" />
              )}
              {messages.isError && (
                <LoadError
                  title="The conversation could not be loaded"
                  error={messages.error}
                  onRetry={messages.refetch}
                />
              )}
              {conversationId === null && (
                <Empty className="flex-1">
                  <EmptyHeader>
                    <EmptyMedia variant="icon">
                      <FileSearchIcon />
                    </EmptyMedia>
                    <EmptyTitle>Ask about your documents</EmptyTitle>
                    <EmptyDescription>
                      Every statement in an answer links to the page it comes
                      from. If the documents do not say, the answer says so.
                    </EmptyDescription>
                  </EmptyHeader>
                </Empty>
              )}
              {items.map((message) => (
                <Turn key={message.id} message={message} onOpen={open} />
              ))}
            </MessageScrollerContent>
          </MessageScrollerViewport>
          <MessageScrollerButton />
        </MessageScroller>
      </MessageScrollerProvider>
      <div className="mx-auto flex w-full max-w-4xl shrink-0 flex-col gap-2 px-4 pb-4 sm:px-6 2xl:max-w-5xl">
        {error && (
          <Alert variant="destructive">
            <AlertTitle>{error.title}</AlertTitle>
            <AlertDescription>{error.message}</AlertDescription>
          </Alert>
        )}
        <Composer
          onAsk={onAsk}
          onStop={() => running && cancel.mutate(running)}
          answering={running !== null}
          sending={create.isPending || ask.isPending}
          maxLength={maxQuestionLength}
        />
      </div>
    </div>
  )

  return (
    <div className="flex min-h-0 flex-1">
      <aside className="hidden w-64 shrink-0 flex-col border-r bg-sidebar md:flex">
        <ConversationList activeId={conversationId} />
      </aside>
      {mobile ? (
        <>
          {thread}
          <Sheet
            open={source !== null}
            onOpenChange={(value) => !value && setSource(null)}
          >
            <SheetContent side="bottom" className="flex h-[85svh] flex-col p-0">
              <SheetHeader className="sr-only">
                <SheetTitle>Source</SheetTitle>
              </SheetHeader>
              {source && (
                <SourcePanel key={JSON.stringify(source)} target={source} />
              )}
            </SheetContent>
          </Sheet>
        </>
      ) : (
        <ResizablePanelGroup
          orientation="horizontal"
          className="min-w-0 flex-1"
        >
          <ResizablePanel id="thread" minSize="30%" className="flex flex-col">
            {thread}
          </ResizablePanel>
          {source && (
            <>
              <ResizableHandle withHandle />
              <ResizablePanel
                id="source"
                defaultSize="45%"
                minSize="25%"
                className="flex flex-col border-l"
              >
                <SourcePanel
                  key={JSON.stringify(source)}
                  target={source}
                  onClose={() => setSource(null)}
                />
              </ResizablePanel>
            </>
          )}
        </ResizablePanelGroup>
      )}
    </div>
  )
}

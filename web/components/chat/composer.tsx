"use client"

import { ArrowUpIcon, SquareIcon } from "lucide-react"
import { useState } from "react"

import {
  InputGroup,
  InputGroupAddon,
  InputGroupButton,
  InputGroupText,
  InputGroupTextarea,
} from "@/components/ui/input-group"
import { Spinner } from "@/components/ui/spinner"

export function Composer({
  onAsk,
  onStop,
  answering,
  sending,
  maxLength,
}: {
  onAsk: (question: string) => Promise<boolean>
  onStop: () => void
  answering: boolean
  sending: boolean
  maxLength: number
}) {
  const [question, setQuestion] = useState("")
  const text = question.trim()

  async function submit() {
    if (!text || answering || sending) return
    if (await onAsk(text)) setQuestion("")
  }

  return (
    <form
      onSubmit={(event) => {
        event.preventDefault()
        void submit()
      }}
    >
      <InputGroup>
        <InputGroupTextarea
          value={question}
          maxLength={maxLength}
          onChange={(event) => setQuestion(event.target.value)}
          onKeyDown={(event) => {
            if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing) {
              event.preventDefault()
              void submit()
            }
          }}
          placeholder="Ask about your documents"
          aria-label="Question"
          rows={2}
          className="max-h-48"
        />
        <InputGroupAddon align="block-end">
          <InputGroupText className="text-xs">Enter to send, Shift+Enter for a new line</InputGroupText>
          {answering ? (
            <InputGroupButton variant="outline" size="icon-sm" className="ml-auto" aria-label="Stop answering" onClick={onStop}>
              <SquareIcon />
            </InputGroupButton>
          ) : (
            <InputGroupButton
              type="submit"
              variant="default"
              size="icon-sm"
              className="ml-auto"
              aria-label="Send question"
              disabled={!text || sending}
            >
              {sending ? <Spinner /> : <ArrowUpIcon />}
            </InputGroupButton>
          )}
        </InputGroupAddon>
      </InputGroup>
    </form>
  )
}

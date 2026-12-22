"use client"

import { useQueryClient } from "@tanstack/react-query"
import { useState } from "react"

import { keys } from "@/lib/api/queries"
import { ANSWER_EVENTS, useEventStream, type StreamState } from "@/lib/api/stream"
import type { AnswerStage, AnswerStreamEvent, Chart, Claim, Message } from "@/lib/api/types"

export type LiveAnswer = {
  stage: AnswerStage | null
  detail: string | null
  claims: Claim[]
  chart: Chart | null
  missing: string | null
  error: { code: string; message: string } | null
  stream: StreamState
}

const ACTIVE: readonly Message["status"][] = ["queued", "running"]

export function isActive(message: Message): boolean {
  return ACTIVE.includes(message.status)
}

/** Follows an answer as it is written; the stored message replaces it once it is done. */
export function useLiveAnswer(message: Message): LiveAnswer {
  const client = useQueryClient()
  const [answer, setAnswer] = useState<Omit<LiveAnswer, "stream">>({
    stage: null,
    detail: null,
    claims: [],
    chart: null,
    missing: null,
    error: null,
  })
  const stream = useEventStream<AnswerStreamEvent>(
    isActive(message) ? `/conversations/${message.conversation_id}/messages/${message.id}/events` : null,
    ANSWER_EVENTS,
    (frame) => {
      switch (frame.event) {
        case "status":
          setAnswer((current) => ({ ...current, stage: frame.data.stage, detail: frame.data.detail ?? null }))
          break
        case "claim": {
          const claim = frame.data
          setAnswer((current) => {
            const claims = [...current.claims]
            claims[claim.position] = { text: claim.text, citations: claim.citations }
            return { ...current, claims }
          })
          break
        }
        case "chart":
          setAnswer((current) => ({ ...current, chart: frame.data.chart }))
          break
        case "refusal":
          setAnswer((current) => ({ ...current, missing: frame.data.reason }))
          break
        case "error":
          setAnswer((current) => ({ ...current, error: frame.data }))
          void client.invalidateQueries({ queryKey: keys.messages(message.conversation_id) })
          break
        case "done":
          void client.invalidateQueries({ queryKey: keys.messages(message.conversation_id) })
          break
      }
    },
    (frame) => frame.event === "done" || frame.event === "error"
  )
  return { ...answer, claims: answer.claims.filter(Boolean), stream }
}

"use client"

import { useEffect, useRef, useState } from "react"

import { API_BASE } from "@/lib/api/client"
import type { AnswerStreamEvent, DocumentStreamEvent } from "@/lib/api/types"

type Frame = { event: string; data: unknown }

/** Every event name of a stream; the type check fails if the API adds one that is missing. */
function names<F extends Frame>() {
  return <const N extends readonly F["event"][]>(
    list: N & ([F["event"]] extends [N[number]] ? unknown : never)
  ) => list
}

export const DOCUMENT_EVENTS = names<DocumentStreamEvent>()(["document", "page"])
export const ANSWER_EVENTS = names<AnswerStreamEvent>()([
  "status",
  "claim",
  "chart",
  "refusal",
  "done",
  "error",
])

/** `reconnecting` while the browser retries a dropped stream from its last event. */
export type StreamState = "connecting" | "open" | "reconnecting" | "finished" | "failed"

export function useEventStream<F extends Frame>(
  path: string | null,
  events: readonly F["event"][],
  onFrame: (frame: F) => void,
  isFinal: (frame: F) => boolean
): StreamState {
  const [current, setCurrent] = useState<{ path: string; state: StreamState } | null>(null)
  const handlers = useRef({ onFrame, isFinal })

  useEffect(() => {
    handlers.current = { onFrame, isFinal }
  })

  useEffect(() => {
    if (path === null) return
    const source = new EventSource(`${API_BASE}${path}`)
    let finished = false
    const setState = (state: StreamState) => setCurrent({ path, state })
    source.onopen = () => setState("open")
    source.onerror = () => {
      if (finished) return
      // The browser retries by itself unless the server refused the stream.
      setState(source.readyState === EventSource.CLOSED ? "failed" : "reconnecting")
    }
    for (const name of events) {
      source.addEventListener(name, (message) => {
        const frame = {
          event: name,
          id: message.lastEventId,
          data: JSON.parse(message.data as string) as unknown,
        } as unknown as F
        handlers.current.onFrame(frame)
        if (handlers.current.isFinal(frame)) {
          finished = true
          source.close()
          setState("finished")
        }
      })
    }
    return () => source.close()
  }, [path, events])

  return current?.path === path ? current.state : "connecting"
}

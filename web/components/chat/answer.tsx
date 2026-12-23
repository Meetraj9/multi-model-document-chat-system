"use client"

import {
  AlertCircleIcon,
  BookOpenIcon,
  CalculatorIcon,
  FileSearchIcon,
  FileTextIcon,
  ListChecksIcon,
  MessageSquareTextIcon,
  SearchIcon,
  TableIcon,
  WifiOffIcon,
} from "lucide-react"

import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert"
import { Button } from "@/components/ui/button"
import { HoverCard, HoverCardContent, HoverCardTrigger } from "@/components/ui/hover-card"
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table"
import {
  Trace,
  TraceCollapsible,
  TraceCollapsibleContent,
  TraceCollapsibleTrigger,
  TraceDescription,
  TraceIcon,
  TraceLine,
  TraceTitle,
} from "@/components/ui/trace"
import { ChartView } from "@/components/chat/chart-view"
import type { LiveAnswer } from "@/components/chat/use-live-answer"
import type { AnswerStage, Chart, Citation, Claim, Message, QueryResult } from "@/lib/api/types"

export type OpenCitation = (citation: Citation) => void

const STAGES: Record<AnswerStage, { label: string; icon: typeof SearchIcon }> = {
  thinking: { label: "Reading the question", icon: MessageSquareTextIcon },
  searching: { label: "Searching your documents", icon: SearchIcon },
  reading: { label: "Reading pages", icon: BookOpenIcon },
  calculating: { label: "Calculating from tables", icon: CalculatorIcon },
  checking: { label: "Checking every claim against its source", icon: ListChecksIcon },
}

const KIND_ICONS: Record<Citation["kind"], typeof SearchIcon> = {
  document: FileTextIcon,
  passage: FileSearchIcon,
  page: BookOpenIcon,
  table: TableIcon,
  query: CalculatorIcon,
}

function citationKey(citation: Citation): string {
  return JSON.stringify([citation.document_id, citation.table_id, citation.quote, citation.places, citation.result?.sql])
}

function pagesOf(citation: Citation): string {
  const pages = [...new Set(citation.places.map((place) => place.page))]
  return pages.length ? `page ${pages.join(", ")}` : ""
}

function ResultTable({ result }: { result: QueryResult }) {
  return (
    <div className="flex flex-col gap-2">
      <pre className="overflow-x-auto rounded-lg bg-muted p-3 font-mono text-xs">{result.sql}</pre>
      <div className="max-h-64 overflow-auto rounded-lg border bg-card">
        <Table>
          <TableHeader>
            <TableRow>
              {result.columns.map((column) => (
                <TableHead key={column}>{column}</TableHead>
              ))}
            </TableRow>
          </TableHeader>
          <TableBody>
            {result.rows.map((row, index) => (
              <TableRow key={index}>
                {row.map((cell, column) => (
                  <TableCell key={column} className="tabular-nums">
                    {cell === null ? "" : String(cell)}
                  </TableCell>
                ))}
              </TableRow>
            ))}
          </TableBody>
        </Table>
      </div>
      {result.truncated && <p className="text-xs text-muted-foreground">Only the first rows are shown.</p>}
    </div>
  )
}

function CitationNumber({ number }: { number: number }) {
  return (
    <span className="inline-flex h-5 min-w-5 items-center justify-center rounded-sm bg-marker px-1 font-mono text-xs font-medium text-marker-foreground tabular-nums">
      {number}
    </span>
  )
}

function CitationMark({ number, citation, onOpen }: { number: number; citation: Citation; onOpen: OpenCitation }) {
  const where = [citation.filename, pagesOf(citation)].filter(Boolean).join(", ")
  return (
    <HoverCard>
      <HoverCardTrigger
        render={
          <button
            type="button"
            className="mx-0.5 rounded-sm align-[0.1em] outline-none transition-[filter] hover:brightness-95 focus-visible:ring-3 focus-visible:ring-ring/50"
            aria-label={`Source ${number}: ${where}`}
            onClick={() => onOpen(citation)}
          />
        }
      >
        <CitationNumber number={number} />
      </HoverCardTrigger>
      <HoverCardContent className="flex w-80 flex-col gap-2">
        <p className="font-mono text-xs text-muted-foreground">{where}</p>
        {citation.quote && (
          <blockquote className="text-sm leading-relaxed">
            <mark className="bg-marker/60 box-decoration-clone px-0.5 text-foreground">{citation.quote}</mark>
          </blockquote>
        )}
        {citation.result && <p className="text-xs text-muted-foreground">Calculated from a table. Open the sources to see the query.</p>}
      </HoverCardContent>
    </HoverCard>
  )
}

function Claims({ claims, numbers, onOpen }: { claims: Claim[]; numbers: Map<string, number>; onOpen: OpenCitation }) {
  return (
    <div className="flex flex-col gap-3 text-[15px] leading-7">
      {claims.map((claim, index) => (
        <p key={index}>
          {claim.text}
          {claim.citations.map((citation) => (
            <CitationMark
              key={citationKey(citation)}
              number={numbers.get(citationKey(citation)) ?? 0}
              citation={citation}
              onOpen={onOpen}
            />
          ))}
        </p>
      ))}
    </div>
  )
}

function Sources({ citations, numbers, onOpen }: { citations: Citation[]; numbers: Map<string, number>; onOpen: OpenCitation }) {
  return (
    <TraceCollapsible>
      <TraceCollapsibleTrigger>
        <TraceLine>
          <TraceIcon>
            <FileTextIcon />
          </TraceIcon>
          <TraceTitle>Sources</TraceTitle>
          <TraceDescription>{citations.length}</TraceDescription>
        </TraceLine>
      </TraceCollapsibleTrigger>
      <TraceCollapsibleContent>
        <Trace>
          {citations.map((citation) => {
            const Icon = KIND_ICONS[citation.kind]
            const line = (
              <TraceLine>
                <TraceIcon>
                  <Icon />
                </TraceIcon>
                <TraceTitle className="flex items-center gap-2">
                  <CitationNumber number={numbers.get(citationKey(citation)) ?? 0} />
                  <span className="truncate">{citation.filename}</span>
                </TraceTitle>
                <TraceDescription className="font-mono text-xs">{pagesOf(citation)}</TraceDescription>
              </TraceLine>
            )
            if (citation.result) {
              return (
                <TraceCollapsible key={citationKey(citation)}>
                  <TraceCollapsibleTrigger>{line}</TraceCollapsibleTrigger>
                  <TraceCollapsibleContent className="flex flex-col gap-2">
                    <ResultTable result={citation.result} />
                    {citation.places.length > 0 && (
                      <Button variant="outline" size="sm" className="self-start" onClick={() => onOpen(citation)}>
                        Show the table on its page
                      </Button>
                    )}
                  </TraceCollapsibleContent>
                </TraceCollapsible>
              )
            }
            return (
              <button key={citationKey(citation)} type="button" className="text-left" onClick={() => onOpen(citation)}>
                {line}
              </button>
            )
          })}
        </Trace>
      </TraceCollapsibleContent>
    </TraceCollapsible>
  )
}

type AnswerParts = {
  claims: Claim[]
  chart: Chart | null
  missing: string | null
  status: Message["status"] | null
  removedClaims: number
  error: { code: string; message: string } | null
}

function partsOf(message: Message, live: LiveAnswer | null): AnswerParts {
  if (live) {
    return { claims: live.claims, chart: live.chart, missing: live.missing, status: null, removedClaims: 0, error: live.error }
  }
  return {
    claims: message.claims,
    chart: message.chart ?? null,
    missing: message.missing ?? null,
    status: message.status,
    removedClaims: message.removed_claims,
    error:
      message.status === "failed"
        ? { code: message.error_code ?? "failed", message: message.error_message ?? "The answer could not be completed." }
        : null,
  }
}

export function Answer({ message, live, onOpen }: { message: Message; live: LiveAnswer | null; onOpen: OpenCitation }) {
  const parts = partsOf(message, live)
  const numbers = new Map<string, number>()
  const citations: Citation[] = []
  for (const claim of parts.claims) {
    for (const citation of claim.citations) {
      const key = citationKey(citation)
      if (!numbers.has(key)) {
        numbers.set(key, numbers.size + 1)
        citations.push(citation)
      }
    }
  }
  const stage = live?.stage ? STAGES[live.stage] : STAGES.thinking
  const StageIcon = stage.icon
  const answering = live !== null && !live.error

  return (
    <div className="flex flex-col gap-4">
      {answering && (
        <Trace aria-live="polite">
          <TraceLine status="running">
            <TraceIcon>
              <StageIcon />
            </TraceIcon>
            <TraceTitle>{stage.label}</TraceTitle>
            {live.detail && <TraceDescription>{live.detail}</TraceDescription>}
          </TraceLine>
        </Trace>
      )}
      {live && (live.stream === "reconnecting" || live.stream === "failed") && (
        <Alert>
          <WifiOffIcon />
          <AlertTitle>{live.stream === "reconnecting" ? "Reconnecting" : "Connection lost"}</AlertTitle>
          <AlertDescription>
            {live.stream === "reconnecting"
              ? "The answer continues from where it stopped once the connection is back."
              : "Reload the page to see the answer."}
          </AlertDescription>
        </Alert>
      )}
      {parts.claims.length > 0 && <Claims claims={parts.claims} numbers={numbers} onOpen={onOpen} />}
      {parts.chart && <ChartView chart={parts.chart} />}
      {parts.missing && (
        <Alert>
          <AlertCircleIcon />
          <AlertTitle>
            {parts.status === "declined"
              ? "Not about your documents"
              : parts.claims.length > 0
                ? "Part of the question is not answered"
                : "Not found in your documents"}
          </AlertTitle>
          <AlertDescription>{parts.missing}</AlertDescription>
        </Alert>
      )}
      {parts.error && (
        <Alert variant="destructive">
          <AlertCircleIcon />
          <AlertTitle>The answer could not be completed</AlertTitle>
          <AlertDescription>{parts.error.message}</AlertDescription>
        </Alert>
      )}
      {parts.status === "cancelled" && <p className="text-sm text-muted-foreground">Stopped before the answer was finished.</p>}
      {parts.removedClaims > 0 && (
        <p className="text-xs text-muted-foreground">
          {parts.removedClaims === 1
            ? "One statement was left out because its source did not support it."
            : `${parts.removedClaims} statements were left out because their sources did not support them.`}
        </p>
      )}
      {citations.length > 0 && !answering && <Sources citations={citations} numbers={numbers} onOpen={onOpen} />}
    </div>
  )
}

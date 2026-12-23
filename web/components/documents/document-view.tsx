"use client"

import { useQueryClient } from "@tanstack/react-query"
import { ArrowLeftIcon, MessagesSquareIcon, WifiOffIcon } from "lucide-react"
import Link from "next/link"
import { useRouter } from "next/navigation"
import { useState } from "react"

import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Empty, EmptyDescription, EmptyHeader, EmptyTitle } from "@/components/ui/empty"
import {
  Item,
  ItemActions,
  ItemContent,
  ItemDescription,
  ItemGroup,
  ItemTitle,
} from "@/components/ui/item"
import { Progress } from "@/components/ui/progress"
import { Skeleton } from "@/components/ui/skeleton"
import { Tabs, TabsContent, TabsList, TabsTrigger } from "@/components/ui/tabs"
import { DocumentActions } from "@/components/documents/document-actions"
import { countPages, formatBytes, formatCost, formatDate } from "@/components/documents/format"
import { issueRegions, ReadIssueButton, RegionsOffer } from "@/components/documents/model-reading"
import { StatusBadge } from "@/components/documents/status-badge"
import { TableView } from "@/components/documents/table-view"
import { LoadError } from "@/components/load-error"
import { DocumentViewer } from "@/components/viewer/document-viewer"
import {
  FINAL_STATUSES,
  keys,
  useDetails,
  useDocument,
  useDocumentUsage,
  useIssues,
  usePages,
  useRegionOffer,
  useTables,
} from "@/lib/api/queries"
import { DOCUMENT_EVENTS, useEventStream } from "@/lib/api/stream"
import type { Document, DocumentStreamEvent, Page, Region } from "@/lib/api/types"

const SEVERITY: Record<string, { variant: "destructive" | "outline" | "secondary"; label: string }> = {
  error: { variant: "destructive", label: "Error" },
  warning: { variant: "outline", label: "Warning" },
  info: { variant: "secondary", label: "Note" },
}

function useLiveProgress(document: Document | undefined) {
  const client = useQueryClient()
  const live = document !== undefined && !FINAL_STATUSES.includes(document.status)
  return useEventStream<DocumentStreamEvent>(
    live ? `/documents/${document.id}/events` : null,
    DOCUMENT_EVENTS,
    (frame) => {
      if (!document) return
      if (frame.event === "page") {
        const event = frame.data
        client.setQueryData<Page[]>(keys.pages(document.id), (pages) =>
          pages?.map((page) =>
            page.number === event.number
              ? { ...page, status: event.status, method: event.method ?? page.method, error_code: event.error_code ?? null }
              : page
          )
        )
        if (!client.getQueryData<Page[]>(keys.pages(document.id))?.some((page) => page.number === event.number)) {
          void client.invalidateQueries({ queryKey: keys.pages(document.id) })
        }
        return
      }
      const event = frame.data
      client.setQueryData<Document>(keys.document(document.id), (current) =>
        current && { ...current, status: event.status, page_count: event.page_count ?? current.page_count, error_code: event.error_code ?? null }
      )
      if (FINAL_STATUSES.includes(event.status)) {
        void client.invalidateQueries({ queryKey: keys.document(document.id) })
        void client.invalidateQueries({ queryKey: keys.documents, exact: true })
      }
    },
    (frame) => frame.event === "document" && FINAL_STATUSES.includes(frame.data.status)
  )
}

function ProcessingProgress({ document, pages }: { document: Document; pages: Page[] }) {
  const done = pages.filter((page) => page.status === "parsed" || page.status === "failed").length
  const total = document.page_count ?? 0
  return (
    <div className="flex flex-col gap-2">
      <Progress value={total ? (done / total) * 100 : null} aria-label="Pages read" />
      <p className="text-sm text-muted-foreground">
        {total ? `${done} of ${countPages(total)} read` : "Counting pages"}
      </p>
    </div>
  )
}

export function DocumentView({ id }: { id: string }) {
  const router = useRouter()
  const document = useDocument(id)
  const pages = usePages(id)
  const tables = useTables(id)
  const details = useDetails(id)
  const issues = useIssues(id)
  const offer = useRegionOffer(id)
  const usage = useDocumentUsage(id)
  const stream = useLiveProgress(document.data)
  const [tab, setTab] = useState("pages")
  const [pageNumber, setPageNumber] = useState(1)
  const [highlights, setHighlights] = useState<{ page: number; regions: Region[] }>({ page: 0, regions: [] })
  const [tableId, setTableId] = useState<string | null>(null)

  function show(page: number, regions: Region[] = []) {
    setPageNumber(page)
    setHighlights({ page, regions })
    setTab("pages")
  }

  if (document.isError) {
    return (
      <div className="mx-auto w-full max-w-7xl px-4 py-6 sm:px-6 lg:px-10">
        <Alert variant="destructive">
          <AlertTitle>The document could not be loaded</AlertTitle>
          <AlertDescription>{document.error.message}</AlertDescription>
        </Alert>
      </div>
    )
  }
  if (!document.data) return <Skeleton className="m-6 h-40" />
  const current = document.data
  const processing = !FINAL_STATUSES.includes(current.status)

  return (
    <div className="mx-auto flex min-h-0 w-full max-w-[1600px] flex-1 flex-col gap-4 px-4 py-6 sm:px-6 lg:px-10">
      <div className="flex flex-wrap items-start gap-3">
        <Button variant="ghost" size="icon" aria-label="Back to the library" nativeButton={false} render={<Link href="/" />}>
          <ArrowLeftIcon />
        </Button>
        <div className="flex min-w-56 flex-1 flex-col gap-1">
          <h1 className="truncate text-2xl font-medium">{current.filename}</h1>
          <p className="font-mono text-xs text-muted-foreground tabular-nums">
            {[
              current.page_count !== null && countPages(current.page_count),
              formatBytes(current.size_bytes),
              `added ${formatDate(current.created_at)}`,
              usage.data?.cost_usd ? `model use ${formatCost(usage.data.cost_usd)}` : null,
            ]
              .filter(Boolean)
              .join(" · ")}
          </p>
        </div>
        <div className="flex items-center gap-2">
          <StatusBadge status={current.status} />
          {!processing && current.status !== "failed" && (
            <Button size="sm" variant="outline" nativeButton={false} render={<Link href="/chat" />}>
              <MessagesSquareIcon data-icon="inline-start" />
              Ask
            </Button>
          )}
          <DocumentActions document={current} onDeleted={() => router.push("/")} />
        </div>
      </div>

      {current.status === "failed" && (
        <Alert variant="destructive">
          <AlertTitle>Processing failed</AlertTitle>
          <AlertDescription>{current.error_message ?? "The document could not be read."}</AlertDescription>
        </Alert>
      )}
      {processing && <ProcessingProgress document={current} pages={pages.data ?? []} />}
      {processing && (stream === "reconnecting" || stream === "failed") && (
        <Alert>
          <WifiOffIcon />
          <AlertTitle>{stream === "reconnecting" ? "Reconnecting" : "Live progress stopped"}</AlertTitle>
          <AlertDescription>
            {stream === "reconnecting"
              ? "Progress continues from where it stopped once the connection is back."
              : "Reload the page to follow progress again."}
          </AlertDescription>
        </Alert>
      )}

      <Tabs value={tab} onValueChange={setTab} className="flex min-h-0 flex-1 flex-col">
        <TabsList>
          <TabsTrigger value="pages">Pages</TabsTrigger>
          <TabsTrigger value="tables">Tables {tables.data ? `(${tables.data.length})` : ""}</TabsTrigger>
          <TabsTrigger value="details">Details</TabsTrigger>
          <TabsTrigger value="issues">Issues {issues.data?.length ? `(${issues.data.length})` : ""}</TabsTrigger>
        </TabsList>

        <TabsContent value="pages" className="flex min-h-[60svh] flex-col overflow-hidden rounded-xl border bg-card">
          {pages.isError ? (
            <div className="p-3">
              <LoadError title="The pages could not be loaded" error={pages.error} onRetry={pages.refetch} />
            </div>
          ) : pages.isPending ? (
            <Skeleton className="m-3 flex-1" />
          ) : pages.data.length > 0 ? (
            <DocumentViewer
              documentId={id}
              mediaType={current.media_type}
              pages={pages.data}
              pageNumber={pageNumber}
              onPageChange={(page) => setPageNumber(page)}
              highlights={highlights.page === pageNumber ? highlights.regions : []}
            />
          ) : (
            <Empty>
              <EmptyHeader>
                <EmptyTitle>{processing ? "Pages appear once the file is checked" : "No pages"}</EmptyTitle>
              </EmptyHeader>
            </Empty>
          )}
        </TabsContent>

        <TabsContent value="tables" className="flex flex-col gap-4">
          {tables.isError && <LoadError title="The tables could not be loaded" error={tables.error} onRetry={tables.refetch} />}
          {tables.isPending && <Skeleton className="h-16 w-full" />}
          {tables.data?.length === 0 && (
            <Empty>
              <EmptyHeader>
                <EmptyTitle>No tables</EmptyTitle>
                <EmptyDescription>
                  {processing ? "Tables are built after the pages are read." : "No tables were found in this document."}
                </EmptyDescription>
              </EmptyHeader>
            </Empty>
          )}
          <ItemGroup className="gap-2">
            {tables.data?.map((table) => (
              <Item key={table.id} variant={tableId === table.id ? "muted" : "outline"} size="sm">
                <ItemContent>
                  <ItemTitle>{table.title ?? "Untitled table"}</ItemTitle>
                  <ItemDescription>
                    {table.row_count} rows · {table.columns.length} columns · page{" "}
                    {[...new Set(table.places.map((place) => place.page))].join(", ")}
                  </ItemDescription>
                </ItemContent>
                <ItemActions>
                  <Button
                    size="sm"
                    variant="outline"
                    aria-expanded={tableId === table.id}
                    onClick={() => setTableId(tableId === table.id ? null : table.id)}
                  >
                    {tableId === table.id ? "Hide" : "Show"}
                  </Button>
                </ItemActions>
                {tableId === table.id && (
                  <div className="basis-full">
                    <TableView documentId={id} tableId={table.id} onShow={show} />
                  </div>
                )}
              </Item>
            ))}
          </ItemGroup>
        </TabsContent>

        <TabsContent value="details">
          {details.isError ? (
            <LoadError title="The details could not be loaded" error={details.error} onRetry={details.refetch} />
          ) : details.isPending ? (
            <Skeleton className="h-16 w-full" />
          ) : details.data.length ? (
            <dl className="grid grid-cols-1 gap-x-6 gap-y-3 sm:grid-cols-[max-content_1fr]">
              {details.data.map((detail, index) => (
                <div key={index} className="contents">
                  <dt className="text-sm text-muted-foreground">{detail.name}</dt>
                  <dd className="flex items-center gap-2 text-sm">
                    {detail.value}
                    <Button variant="link" size="sm" onClick={() => show(detail.page)}>
                      page {detail.page}
                    </Button>
                  </dd>
                </div>
              ))}
            </dl>
          ) : (
            <Empty>
              <EmptyHeader>
                <EmptyTitle>No details</EmptyTitle>
                <EmptyDescription>
                  {processing ? "Details such as the title and dates are read near the end." : "No identifying details were found."}
                </EmptyDescription>
              </EmptyHeader>
            </Empty>
          )}
        </TabsContent>

        <TabsContent value="issues" className="flex flex-col gap-4">
          {!processing && offer.data && <RegionsOffer documentId={id} offer={offer.data} />}
          {issues.isError ? (
            <LoadError title="The issues could not be loaded" error={issues.error} onRetry={issues.refetch} />
          ) : issues.isPending ? (
            <Skeleton className="h-16 w-full" />
          ) : issues.data.length ? (
            <ItemGroup className="gap-2">
              {issues.data.map((issue, index) => (
                <Item key={index} variant="outline" size="sm">
                  <ItemContent>
                    <ItemTitle>
                      <Badge variant={SEVERITY[issue.severity]?.variant ?? "outline"}>
                        {SEVERITY[issue.severity]?.label ?? issue.severity}
                      </Badge>
                      {issue.message}
                    </ItemTitle>
                  </ItemContent>
                  {issue.page !== null && (
                    <ItemActions>
                      {!processing && offer.data && issueRegions(issue, offer.data).length > 0 && (
                        <ReadIssueButton
                          documentId={id}
                          regions={issueRegions(issue, offer.data)}
                          costPerRegion={offer.data.cost_per_region_usd}
                        />
                      )}
                      <Button
                        size="sm"
                        variant="outline"
                        onClick={() => show(issue.page as number, issue.region ? [issue.region] : [])}
                      >
                        Page {issue.page}
                      </Button>
                    </ItemActions>
                  )}
                </Item>
              ))}
            </ItemGroup>
          ) : (
            <Empty>
              <EmptyHeader>
                <EmptyTitle>No issues</EmptyTitle>
                <EmptyDescription>Problems found while reading, such as poor scans, are listed here.</EmptyDescription>
              </EmptyHeader>
            </Empty>
          )}
        </TabsContent>
      </Tabs>
    </div>
  )
}

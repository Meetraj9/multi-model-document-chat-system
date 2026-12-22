"use client"

import { ChevronLeftIcon, ChevronRightIcon } from "lucide-react"
import dynamic from "next/dynamic"
import { useRef, useState } from "react"

import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Skeleton } from "@/components/ui/skeleton"
import { Highlights } from "@/components/viewer/highlights"
import { useWidth } from "@/hooks/use-width"
import { API_BASE } from "@/lib/api/client"
import type { Page, Region } from "@/lib/api/types"

// PDF.js needs the browser.
const PdfPage = dynamic(() => import("@/components/viewer/pdf-page"), {
  ssr: false,
  loading: () => <Skeleton className="aspect-[3/4] w-full" />,
})

const METHOD_LABELS: Record<NonNullable<Page["method"]>, string> = {
  digital: "Digital text",
  ocr: "Scanned, read by OCR",
  html: "Web page",
  blank: "Blank",
}

function describePdfError(error: Error): string {
  // PDF.js reports a failed download with the HTTP status on the error.
  if ("status" in error && typeof error.status === "number") {
    return `The file could not be loaded (HTTP ${error.status}).`
  }
  return error.message
}

export type ViewerProps = {
  documentId: string
  mediaType: string
  pages: Page[]
  pageNumber: number
  onPageChange: (page: number) => void
  highlights: Region[]
}

export function DocumentViewer({
  documentId,
  mediaType,
  pages,
  pageNumber,
  onPageChange,
  highlights,
}: ViewerProps) {
  const surface = useRef<HTMLDivElement>(null)
  const width = useWidth(surface)
  const [failure, setFailure] = useState<{ page: number; message: string } | null>(null)
  const renderError = failure?.page === pageNumber ? failure.message : null
  const page = pages.find((candidate) => candidate.number === pageNumber)
  const count = pages.length
  const isPdf = mediaType === "application/pdf"

  return (
    <div className="flex min-h-0 flex-1 flex-col">
      <div className="flex shrink-0 items-center gap-2 border-b px-3 py-2">
        <Button
          variant="ghost"
          size="icon"
          aria-label="Previous page"
          disabled={pageNumber <= 1}
          onClick={() => onPageChange(pageNumber - 1)}
        >
          <ChevronLeftIcon />
        </Button>
        <span className="text-sm tabular-nums" aria-live="polite">
          Page {pageNumber} of {count}
        </span>
        <Button
          variant="ghost"
          size="icon"
          aria-label="Next page"
          disabled={pageNumber >= count}
          onClick={() => onPageChange(pageNumber + 1)}
        >
          <ChevronRightIcon />
        </Button>
        {page?.method && (
          <Badge variant="outline" className="ml-auto">
            {METHOD_LABELS[page.method]}
          </Badge>
        )}
      </div>
      <div ref={surface} className="min-h-0 flex-1 overflow-auto bg-muted/40 p-3">
        {page?.status === "failed" && (
          <Alert variant="destructive" className="mb-3">
            <AlertTitle>This page could not be read</AlertTitle>
            <AlertDescription>
              {page.error_message ?? "Its content is missing from search and answers."} Retry the
              document from the library to read it again.
            </AlertDescription>
          </Alert>
        )}
        {renderError && (
          <Alert variant="destructive" className="mb-3">
            <AlertTitle>The page could not be shown</AlertTitle>
            <AlertDescription>{renderError}</AlertDescription>
          </Alert>
        )}
        {width > 0 &&
          (isPdf ? (
            <PdfPage
              file={`${API_BASE}/documents/${documentId}/file`}
              pageNumber={pageNumber}
              width={width - 24}
              turned={page?.turned ?? 0}
              onError={(error) => setFailure({ page: pageNumber, message: describePdfError(error) })}
            >
              <Highlights regions={highlights} />
            </PdfPage>
          ) : page?.status === "parsed" ? (
            <div className="relative w-fit">
              {/* eslint-disable-next-line @next/next/no-img-element -- served by the API behind sign-in */}
              <img
                src={`${API_BASE}/documents/${documentId}/pages/${pageNumber}/image`}
                alt={`Page ${pageNumber}`}
                style={{ width: width - 24 }}
                onError={() =>
                  setFailure({ page: pageNumber, message: "The page image could not be loaded." })
                }
              />
              <Highlights regions={highlights} />
            </div>
          ) : (
            page?.status !== "failed" && <Skeleton className="aspect-[3/4] w-full" />
          ))}
      </div>
    </div>
  )
}

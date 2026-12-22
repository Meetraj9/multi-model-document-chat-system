"use client"

import { XIcon } from "lucide-react"
import Link from "next/link"
import { useState } from "react"

import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert"
import { Button } from "@/components/ui/button"
import { Skeleton } from "@/components/ui/skeleton"
import { DocumentViewer } from "@/components/viewer/document-viewer"
import { useDocument, usePages } from "@/lib/api/queries"
import type { Citation, Region } from "@/lib/api/types"

export type SourceTarget = {
  documentId: string
  filename: string
  page: number
  regions: Region[]
}

export function targetOf(citation: Citation): SourceTarget {
  const page = citation.places[0]?.page ?? 1
  return {
    documentId: citation.document_id,
    filename: citation.filename,
    page,
    regions: citation.places.filter((place) => place.page === page).map((place) => place.region),
  }
}

export function SourcePanel({ target, onClose }: { target: SourceTarget; onClose?: () => void }) {
  const document = useDocument(target.documentId)
  const pages = usePages(target.documentId)
  const [page, setPage] = useState(target.page)

  return (
    <div className="flex min-h-0 flex-1 flex-col">
      <div className="flex h-12 shrink-0 items-center gap-2 border-b px-3">
        <Link href={`/documents/${target.documentId}`} className="truncate text-sm font-medium hover:underline">
          {target.filename}
        </Link>
        {onClose && (
          <Button variant="ghost" size="icon" className="ml-auto" aria-label="Close the source" onClick={onClose}>
            <XIcon />
          </Button>
        )}
      </div>
      {document.isError || pages.isError ? (
        <Alert variant="destructive" className="m-3 w-auto">
          <AlertTitle>The source could not be opened</AlertTitle>
          <AlertDescription>{(document.error ?? pages.error)?.message}</AlertDescription>
        </Alert>
      ) : document.data && pages.data ? (
        <DocumentViewer
          documentId={target.documentId}
          mediaType={document.data.media_type}
          pages={pages.data}
          pageNumber={page}
          onPageChange={setPage}
          highlights={page === target.page ? target.regions : []}
        />
      ) : (
        <Skeleton className="m-3 flex-1" />
      )}
    </div>
  )
}

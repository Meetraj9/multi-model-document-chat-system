"use client"

import { FileTextIcon, MessagesSquareIcon } from "lucide-react"
import Link from "next/link"

import { Button } from "@/components/ui/button"
import {
  Empty,
  EmptyDescription,
  EmptyHeader,
  EmptyMedia,
  EmptyTitle,
} from "@/components/ui/empty"
import {
  Item,
  ItemActions,
  ItemContent,
  ItemDescription,
  ItemGroup,
  ItemMedia,
  ItemTitle,
} from "@/components/ui/item"
import { Skeleton } from "@/components/ui/skeleton"
import { DocumentActions } from "@/components/documents/document-actions"
import { countPages, formatBytes, formatDate } from "@/components/documents/format"
import { StatusBadge } from "@/components/documents/status-badge"
import { LoadError } from "@/components/load-error"
import { UploadZone } from "@/components/library/upload-zone"
import { useDocuments } from "@/lib/api/queries"
import type { Document } from "@/lib/api/types"

function summary(document: Document): string {
  const parts = [formatBytes(document.size_bytes), formatDate(document.created_at)]
  if (document.page_count !== null) {
    parts.unshift(countPages(document.page_count))
  }
  return parts.join(" · ")
}

function DocumentRow({ document }: { document: Document }) {
  return (
    <Item variant="outline" className="bg-card">
      <ItemMedia variant="icon">
        <FileTextIcon />
      </ItemMedia>
      <ItemContent className="min-w-0">
        <ItemTitle className="w-full">
          <Link href={`/documents/${document.id}`} className="truncate hover:underline">
            {document.filename}
          </Link>
        </ItemTitle>
        <ItemDescription className="font-mono text-xs tabular-nums">{summary(document)}</ItemDescription>
        {document.status === "failed" && document.error_message && (
          <ItemDescription className="text-destructive">{document.error_message}</ItemDescription>
        )}
      </ItemContent>
      <ItemActions>
        <StatusBadge status={document.status} />
        <DocumentActions document={document} />
      </ItemActions>
    </Item>
  )
}

export function LibraryView() {
  const documents = useDocuments()
  const items = documents.data?.items ?? []
  const ready = items.some((document) => document.status.startsWith("completed"))

  return (
    <div className="mx-auto flex w-full max-w-7xl flex-col gap-8 overflow-y-auto px-4 py-6 sm:px-6 sm:py-8 lg:px-10">
      <div className="flex flex-wrap items-end justify-between gap-3">
        <div className="flex flex-col gap-1">
          <h1 className="text-2xl font-medium">Library</h1>
          <p className="text-sm text-muted-foreground">
            Add documents, follow their processing, then ask questions about them.
          </p>
        </div>
        {ready && (
          <Button nativeButton={false} render={<Link href="/chat" />}>
            <MessagesSquareIcon data-icon="inline-start" />
            Ask a question
          </Button>
        )}
      </div>
      <UploadZone />
      {documents.isError && (
        <LoadError title="The library could not be loaded" error={documents.error} onRetry={documents.refetch} />
      )}
      {documents.isPending ? (
        <div className="flex flex-col gap-2">
          {[0, 1, 2].map((key) => (
            <Skeleton key={key} className="h-16 w-full" />
          ))}
        </div>
      ) : items.length === 0 ? (
        <Empty>
          <EmptyHeader>
            <EmptyMedia variant="icon">
              <FileTextIcon />
            </EmptyMedia>
            <EmptyTitle>No documents yet</EmptyTitle>
            <EmptyDescription>Uploaded files appear here while they are read.</EmptyDescription>
          </EmptyHeader>
        </Empty>
      ) : (
        <ItemGroup className="gap-2">
          {items.map((document) => (
            <DocumentRow key={document.id} document={document} />
          ))}
        </ItemGroup>
      )}
      {documents.data && documents.data.total > items.length && (
        <p className="text-sm text-muted-foreground">
          Showing the latest {items.length} of {documents.data.total} documents.
        </p>
      )}
    </div>
  )
}

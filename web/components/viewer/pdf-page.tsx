"use client"

import "react-pdf/dist/Page/TextLayer.css"

import { useState } from "react"
import { Document, Page, pdfjs } from "react-pdf"

import { Skeleton } from "@/components/ui/skeleton"

pdfjs.GlobalWorkerOptions.workerSrc = new URL(
  "pdfjs-dist/build/pdf.worker.min.mjs",
  import.meta.url
).toString()

export type PdfPageProps = {
  file: string
  pageNumber: number
  width: number
  /** Degrees the page was turned clockwise before it was read. */
  turned: number
  onError: (error: Error) => void
  children: React.ReactNode
}

export default function PdfPage({ file, pageNumber, width, turned, onError, children }: PdfPageProps) {
  const [ownRotation, setOwnRotation] = useState<number | null>(null)
  return (
    // Failures are reported to the viewer, which shows them beside the page.
    <Document
      file={file}
      suspense={false}
      onLoadError={onError}
      error={null}
      loading={<Skeleton className="aspect-[3/4] w-full" />}
    >
      <div className="relative w-fit">
        <Page
          pageNumber={pageNumber}
          width={width}
          // Shown as the page was read, so that cited regions line up.
          rotate={ownRotation === null ? undefined : (ownRotation + turned) % 360}
          onLoadSuccess={(page) => setOwnRotation(page.rotate)}
          onLoadError={onError}
          onRenderError={onError}
          error={null}
          renderAnnotationLayer={false}
          loading={<Skeleton className="aspect-[3/4]" style={{ width }} />}
        />
        {children}
      </div>
    </Document>
  )
}

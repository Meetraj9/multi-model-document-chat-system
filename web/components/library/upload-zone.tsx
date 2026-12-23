"use client"

import { useQueryClient } from "@tanstack/react-query"
import { FileUpIcon, UploadIcon, XIcon } from "lucide-react"
import { useRef, useState } from "react"

import {
  Attachment,
  AttachmentAction,
  AttachmentActions,
  AttachmentContent,
  AttachmentDescription,
  AttachmentGroup,
  AttachmentMedia,
  AttachmentTitle,
} from "@/components/ui/attachment"
import { Button } from "@/components/ui/button"
import { formatBytes } from "@/components/documents/format"
import { ApiError } from "@/lib/api/client"
import { keys, uploadDocument } from "@/lib/api/queries"
import { cn } from "@/lib/utils"

const ACCEPT = ".pdf,.png,.jpg,.jpeg,.tif,.tiff,.html,.htm"

type Upload = {
  key: string
  file: File
  progress: number
  error: string | null
}

export function UploadZone() {
  const client = useQueryClient()
  const input = useRef<HTMLInputElement>(null)
  const [uploads, setUploads] = useState<Upload[]>([])
  const [dragging, setDragging] = useState(false)

  function update(key: string, change: Partial<Upload>) {
    setUploads((current) => current.map((upload) => (upload.key === key ? { ...upload, ...change } : upload)))
  }

  async function send(file: File) {
    const key = `${file.name}-${file.size}-${crypto.randomUUID()}`
    setUploads((current) => [...current, { key, file, progress: 0, error: null }])
    try {
      await uploadDocument(file, (progress) => update(key, { progress }))
      setUploads((current) => current.filter((upload) => upload.key !== key))
      await client.invalidateQueries({ queryKey: keys.documents, exact: true })
    } catch (error) {
      update(key, { error: error instanceof ApiError ? error.message : "The upload failed." })
    }
  }

  function accept(files: FileList | null) {
    for (const file of Array.from(files ?? [])) void send(file)
  }

  return (
    <div className="flex flex-col gap-3">
      <div
        onDragOver={(event) => {
          event.preventDefault()
          setDragging(true)
        }}
        onDragLeave={() => setDragging(false)}
        onDrop={(event) => {
          event.preventDefault()
          setDragging(false)
          accept(event.dataTransfer.files)
        }}
        className={cn(
          "flex flex-col items-center gap-3 rounded-xl border border-dashed border-input bg-card p-8 text-center transition-colors",
          dragging && "border-marker-edge bg-marker/15"
        )}
      >
        <FileUpIcon className="text-muted-foreground" aria-hidden />
        <div className="flex flex-col gap-1">
          <p className="text-sm font-medium">Drop files here to add them</p>
          <p className="text-xs text-muted-foreground">PDF, PNG, JPEG, TIFF or HTML</p>
        </div>
        <Button variant="outline" size="sm" onClick={() => input.current?.click()}>
          <UploadIcon data-icon="inline-start" />
          Choose files
        </Button>
        <input
          ref={input}
          type="file"
          multiple
          accept={ACCEPT}
          className="sr-only"
          aria-label="Choose files to upload"
          onChange={(event) => {
            accept(event.target.files)
            event.target.value = ""
          }}
        />
      </div>
      {uploads.length > 0 && (
        <AttachmentGroup aria-live="polite">
          {uploads.map((upload) => (
            <Attachment key={upload.key} state={upload.error ? "error" : "uploading"}>
              <AttachmentMedia variant="icon">
                <FileUpIcon />
              </AttachmentMedia>
              <AttachmentContent>
                <AttachmentTitle>{upload.file.name}</AttachmentTitle>
                <AttachmentDescription>
                  {upload.error ?? `${Math.round(upload.progress * 100)}% of ${formatBytes(upload.file.size)}`}
                </AttachmentDescription>
              </AttachmentContent>
              {upload.error && (
                <AttachmentActions>
                  <AttachmentAction
                    aria-label={`Dismiss ${upload.file.name}`}
                    onClick={() => setUploads((current) => current.filter((item) => item.key !== upload.key))}
                  >
                    <XIcon />
                  </AttachmentAction>
                </AttachmentActions>
              )}
            </Attachment>
          ))}
        </AttachmentGroup>
      )}
    </div>
  )
}

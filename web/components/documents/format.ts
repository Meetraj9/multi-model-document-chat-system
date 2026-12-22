import type { DocumentStatus, MessageStatus } from "@/lib/api/types"

export const STATUS_LABELS: Record<DocumentStatus, string> = {
  uploaded: "Queued",
  inspecting: "Checking the file",
  parsing: "Reading pages",
  building_tables: "Building tables",
  indexing: "Indexing",
  reading_regions: "Reading with the vision model",
  completed: "Ready",
  completed_with_issues: "Ready, with issues",
  failed: "Failed",
}

export const MESSAGE_LABELS: Record<MessageStatus, string> = {
  queued: "Queued",
  running: "Answering",
  answered: "Answered",
  partly_answered: "Partly answered",
  refused: "Not in your documents",
  declined: "Not about your documents",
  failed: "Failed",
  cancelled: "Stopped",
}

export function formatBytes(bytes: number): string {
  const units = ["B", "KB", "MB", "GB"]
  let value = bytes
  let unit = 0
  while (value >= 1024 && unit < units.length - 1) {
    value /= 1024
    unit += 1
  }
  return `${value.toFixed(unit === 0 ? 0 : 1)} ${units[unit]}`
}

export function formatDate(iso: string): string {
  return new Intl.DateTimeFormat(undefined, { dateStyle: "medium", timeStyle: "short" }).format(
    new Date(iso)
  )
}

export function countPages(count: number): string {
  return `${count} ${count === 1 ? "page" : "pages"}`
}

/** US dollars, with enough digits that a fraction of a cent does not read as zero. */
export function formatCost(dollars: number): string {
  return new Intl.NumberFormat("en-US", {
    style: "currency",
    currency: "USD",
    minimumFractionDigits: 2,
    maximumSignificantDigits: dollars < 0.01 ? 2 : undefined,
    maximumFractionDigits: dollars < 0.01 ? undefined : 2,
  }).format(dollars)
}

import { Badge } from "@/components/ui/badge"
import { Spinner } from "@/components/ui/spinner"
import { STATUS_LABELS } from "@/components/documents/format"
import type { DocumentStatus } from "@/lib/api/types"
import { FINAL_STATUSES } from "@/lib/api/queries"

const VARIANTS: Partial<Record<DocumentStatus, "default" | "secondary" | "destructive" | "outline">> = {
  completed: "secondary",
  completed_with_issues: "outline",
  failed: "destructive",
}

export function StatusBadge({ status }: { status: DocumentStatus }) {
  const working = !FINAL_STATUSES.includes(status)
  return (
    <Badge variant={VARIANTS[status] ?? "outline"}>
      {working && <Spinner data-icon="inline-start" />}
      {STATUS_LABELS[status]}
    </Badge>
  )
}

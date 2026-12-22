"use client"

import { MapPinIcon } from "lucide-react"

import { Alert, AlertDescription } from "@/components/ui/alert"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Skeleton } from "@/components/ui/skeleton"
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table"
import { useTable } from "@/lib/api/queries"
import type { Region, TableContent } from "@/lib/api/types"

const FLAG_LABELS: Record<TableContent["table"]["flags"][number], string> = {
  header_inferred: "Header inferred",
  no_header: "No header",
  joined: "Joined across pages",
  read_by_model: "Read by the vision model",
}

function grid(content: TableContent): string[][] {
  const rows: string[][] = []
  for (const value of content.values) {
    const row = (rows[value.row] ??= Array<string>(content.table.columns.length).fill(""))
    row[value.column] = value.text
  }
  return rows.filter(Boolean)
}

export function TableView({
  documentId,
  tableId,
  onShow,
}: {
  documentId: string
  tableId: string
  onShow: (page: number, regions: Region[]) => void
}) {
  const content = useTable(documentId, tableId)
  if (content.isPending) return <Skeleton className="h-48 w-full" />
  if (content.isError) {
    return (
      <Alert variant="destructive">
        <AlertDescription>{content.error.message}</AlertDescription>
      </Alert>
    )
  }
  const { table } = content.data
  const first = table.places[0]
  return (
    <div className="flex flex-col gap-3">
      <div className="flex flex-wrap items-center gap-2">
        {table.flags.map((flag) => (
          <Badge key={flag} variant="outline">
            {FLAG_LABELS[flag]}
          </Badge>
        ))}
        {table.scale !== null && table.scale !== 1 && (
          <Badge variant="outline">Values × {table.scale.toLocaleString()}</Badge>
        )}
        {first && (
          <Button
            variant="outline"
            size="sm"
            className="ml-auto"
            onClick={() =>
              onShow(
                first.page,
                table.places.filter((place) => place.page === first.page).map((place) => place.region)
              )
            }
          >
            <MapPinIcon data-icon="inline-start" />
            Show on page {first.page}
          </Button>
        )}
      </div>
      {table.context && <p className="text-sm text-muted-foreground">{table.context}</p>}
      <div className="overflow-x-auto rounded-md border">
        <Table>
          <TableHeader>
            <TableRow>
              {table.columns.map((column, index) => (
                <TableHead key={index}>
                  {column.name}
                  {column.unit && <span className="text-muted-foreground"> ({column.unit})</span>}
                </TableHead>
              ))}
            </TableRow>
          </TableHeader>
          <TableBody>
            {grid(content.data).map((row, index) => (
              <TableRow key={index}>
                {row.map((cell, column) => (
                  <TableCell key={column} className={table.columns[column]?.kind === "number" ? "text-right tabular-nums" : undefined}>
                    {cell}
                  </TableCell>
                ))}
              </TableRow>
            ))}
          </TableBody>
        </Table>
      </div>
    </div>
  )
}

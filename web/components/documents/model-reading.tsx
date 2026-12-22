"use client"

import { ScanEyeIcon } from "lucide-react"
import { useState } from "react"

import { Alert, AlertAction, AlertDescription, AlertTitle } from "@/components/ui/alert"
import {
  AlertDialog,
  AlertDialogAction,
  AlertDialogCancel,
  AlertDialogContent,
  AlertDialogDescription,
  AlertDialogFooter,
  AlertDialogHeader,
  AlertDialogTitle,
} from "@/components/ui/alert-dialog"
import { Button } from "@/components/ui/button"
import { Spinner } from "@/components/ui/spinner"
import { toast } from "@/components/ui/toast"
import { formatCost } from "@/components/documents/format"
import { ApiError } from "@/lib/api/client"
import { useReadRegions } from "@/lib/api/queries"
import type { Issue, RegionOffer, RegionRef } from "@/lib/api/types"

function regionCount(count: number): string {
  return count === 1 ? "1 region" : `${count} regions`
}

/** Regions on offer that an issue names. */
export function issueRegions(issue: Issue, offer: RegionOffer | undefined): RegionRef[] {
  if (!offer || issue.page === null) return []
  const named = new Set(issue.elements)
  return offer.regions.filter((region) => region.page === issue.page && named.has(region.position))
}

function ConfirmReading({
  documentId,
  regions,
  count,
  costPerRegion,
  open,
  onOpenChange,
}: {
  documentId: string
  /** Left out to read every region on offer. */
  regions?: RegionRef[]
  count: number
  costPerRegion: number
  open: boolean
  onOpenChange: (open: boolean) => void
}) {
  const read = useReadRegions(documentId)
  return (
    <AlertDialog open={open} onOpenChange={onOpenChange}>
      <AlertDialogContent>
        <AlertDialogHeader>
          <AlertDialogTitle>Read {regionCount(count)} with the vision model?</AlertDialogTitle>
          <AlertDialogDescription>
            Images of {count === 1 ? "this region" : "these regions"} are sent to OpenAI&apos;s model, which
            reads the text, tables and chart values in them. Estimated cost: about {formatCost(count * costPerRegion)}.
            What the model reads is marked as read by a model, and chart values as estimates. The document
            can&apos;t be asked about until its tables and passages are updated.
          </AlertDialogDescription>
        </AlertDialogHeader>
        <AlertDialogFooter>
          <AlertDialogCancel>Cancel</AlertDialogCancel>
          <AlertDialogAction
            disabled={read.isPending}
            onClick={() =>
              read.mutate(regions, {
                onSuccess: () => {
                  onOpenChange(false)
                  toast.add({ title: `Reading ${regionCount(count)} with the vision model` })
                },
                onError: (error) =>
                  toast.add({
                    title: "Could not start the reading",
                    description: error instanceof ApiError ? error.message : "Try again shortly.",
                    type: "error",
                  }),
              })
            }
          >
            {read.isPending && <Spinner data-icon="inline-start" />}
            Read {regionCount(count)}
          </AlertDialogAction>
        </AlertDialogFooter>
      </AlertDialogContent>
    </AlertDialog>
  )
}

export function RegionsOffer({ documentId, offer }: { documentId: string; offer: RegionOffer }) {
  const [confirming, setConfirming] = useState(false)
  const count = offer.regions.length
  if (!count) return null
  return (
    <Alert>
      <ScanEyeIcon />
      <AlertTitle>{regionCount(count)} could be read better by the vision model</AlertTitle>
      <AlertDescription>
        Figures, poorly scanned text and doubtful tables were read by the parser only. Reading them all would cost
        about {formatCost(count * offer.cost_per_region_usd)}. You can also read them one issue at a time.
      </AlertDescription>
      <AlertAction>
        <Button size="sm" variant="outline" onClick={() => setConfirming(true)}>
          Read all
        </Button>
      </AlertAction>
      <ConfirmReading
        documentId={documentId}
        count={count}
        costPerRegion={offer.cost_per_region_usd}
        open={confirming}
        onOpenChange={setConfirming}
      />
    </Alert>
  )
}

export function ReadIssueButton({
  documentId,
  regions,
  costPerRegion,
}: {
  documentId: string
  regions: RegionRef[]
  costPerRegion: number
}) {
  const [confirming, setConfirming] = useState(false)
  return (
    <>
      <Button size="sm" variant="outline" onClick={() => setConfirming(true)}>
        <ScanEyeIcon data-icon="inline-start" />
        Read with model
      </Button>
      <ConfirmReading
        documentId={documentId}
        regions={regions}
        count={regions.length}
        costPerRegion={costPerRegion}
        open={confirming}
        onOpenChange={setConfirming}
      />
    </>
  )
}

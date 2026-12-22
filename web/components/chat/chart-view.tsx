"use client"

import { useEffect, useRef, useState } from "react"

import { Alert, AlertDescription } from "@/components/ui/alert"
import type { Chart } from "@/lib/api/types"

// Below this width the legend goes under the chart, so the plot keeps its width.
const NARROW = 480

// The caption above the chart carries its title, and text follows the page's font and colour.
function themed(spec: Chart["spec"], element: HTMLElement): Record<string, unknown> {
  const style = getComputedStyle(element)
  const text = { labelColor: style.color, titleColor: style.color, labelFont: style.fontFamily, titleFont: style.fontFamily }
  const config = (spec.config ?? {}) as Record<string, unknown>
  return {
    ...spec,
    title: undefined,
    width: "container",
    config: { ...config, font: style.fontFamily, axis: { ...text, ...(config.axis as object) }, legend: { ...text, orient: element.clientWidth < NARROW ? "bottom" : "right", ...(config.legend as object) } },
  }
}

export function ChartView({ chart }: { chart: Chart }) {
  const target = useRef<HTMLDivElement>(null)
  const [error, setError] = useState<string | null>(null)

  useEffect(() => {
    const element = target.current
    if (!element) return
    let finalize: (() => void) | undefined
    let cancelled = false
    void import("vega-embed")
      .then(({ default: embed }) => embed(element, themed(chart.spec, element) as never, { actions: false, renderer: "svg" }))
      .then((result) => {
        if (cancelled) result.finalize()
        else finalize = () => result.finalize()
      })
      .catch((reason: unknown) => setError(reason instanceof Error ? reason.message : "The chart could not be drawn."))
    return () => {
      cancelled = true
      finalize?.()
    }
  }, [chart])

  return (
    <figure className="flex flex-col gap-2 rounded-md border p-3">
      <figcaption className="text-sm font-medium">{chart.title}</figcaption>
      {error ? (
        <Alert variant="destructive">
          <AlertDescription>{error}</AlertDescription>
        </Alert>
      ) : (
        <div ref={target} className="w-full" role="img" aria-label={chart.title} />
      )}
    </figure>
  )
}

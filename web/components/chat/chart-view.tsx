"use client"

import { useEffect, useRef, useState } from "react"

import { Alert, AlertDescription } from "@/components/ui/alert"
import type { Chart } from "@/lib/api/types"

// Below this width the legend goes under the chart, so the plot keeps its width.
const NARROW = 480

// The caption above the chart carries its title. Marks, text and grid take the page's chart colours and
// fonts, so the first series leads in the highlighter tone and the rest sit in quiet greys.
function themed(spec: Chart["spec"], element: HTMLElement): Record<string, unknown> {
  const style = getComputedStyle(element)
  const token = (name: string) => style.getPropertyValue(name).trim()
  const series = [1, 2, 3, 4, 5].map((index) => token(`--chart-${index}`))
  const muted = token("--muted-foreground")
  const mono = token("--font-mono") || style.fontFamily
  const text = { labelColor: muted, titleColor: style.color, labelFont: mono, titleFont: style.fontFamily, titleFontWeight: 500 }
  const config = (spec.config ?? {}) as Record<string, unknown>
  return {
    ...spec,
    title: undefined,
    width: "container",
    config: {
      ...config,
      font: style.fontFamily,
      background: "transparent",
      view: { stroke: null },
      range: { category: series },
      mark: { color: series[0] },
      arc: { stroke: token("--card"), strokeWidth: 2 },
      line: { strokeWidth: 2 },
      axis: { ...text, gridColor: token("--border"), domain: false, tickColor: token("--border"), ...(config.axis as object) },
      legend: { ...text, orient: element.clientWidth < NARROW ? "bottom" : "right", ...(config.legend as object) },
    },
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
    <figure className="flex flex-col gap-4 rounded-xl border bg-card p-4">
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

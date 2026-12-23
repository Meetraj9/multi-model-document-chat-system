"use client"

import { useEffect, useRef } from "react"

import type { Region } from "@/lib/api/types"

/** Marks regions given as fractions of the upright page, and scrolls the first into view. */
export function Highlights({ regions }: { regions: Region[] }) {
  const first = useRef<HTMLDivElement>(null)
  useEffect(() => {
    first.current?.scrollIntoView({ block: "center", behavior: "smooth" })
  }, [regions])
  return (
    <div className="pointer-events-none absolute inset-0" aria-hidden>
      {regions.map((region, index) => (
        <div
          key={`${region.left}-${region.top}-${index}`}
          ref={index === 0 ? first : undefined}
          className="absolute rounded-xs bg-marker/50 mix-blend-multiply ring-1 ring-marker-edge"
          style={{
            left: `${region.left * 100}%`,
            top: `${region.top * 100}%`,
            width: `${(region.right - region.left) * 100}%`,
            height: `${(region.bottom - region.top) * 100}%`,
          }}
        />
      ))}
    </div>
  )
}

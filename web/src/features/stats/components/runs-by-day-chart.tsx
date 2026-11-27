import { useState } from 'react'

import type { DayCount } from '@/api/types'
import { Button } from '@/components/ui/button'
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from '@/components/ui/table'
import { useElementWidth } from '@/hooks/use-element-width'
import { formatDate } from '@/lib/format'

const HEIGHT = 180
const MARGIN = { top: 8, right: 8, bottom: 22, left: 36 }
const BAR_MAX = 24 // marks stay thin; the slot's leftover is air
const GAP = 2 // surface gap between stacked segments

/** A "nice" axis maximum: 1, 2 or 5 times a power of ten, at least the data maximum. */
function niceMax(value: number): number {
  if (value <= 0) return 1
  const power = 10 ** Math.floor(Math.log10(value))
  return [1, 2, 5, 10].map((m) => m * power).find((v) => v >= value) ?? value
}

/** Column path with a 4px rounded top (the data end) and a square base. */
function columnPath(x: number, y: number, w: number, h: number, rounded: boolean): string {
  const r = rounded ? Math.min(4, w / 2, h) : 0
  return `M${x},${y + h} V${y + r} Q${x},${y} ${x + r},${y} H${x + w - r} Q${x + w},${y} ${x + w},${y + r} V${y + h} Z`
}

/**
 * Agent runs per day, completed and failed stacked. Failed wears the reserved critical status
 * colour and is always named (legend, tooltip, table) - never colour alone.
 */
export function RunsByDayChart({ days }: { days: DayCount[] }) {
  const [ref, width] = useElementWidth<HTMLDivElement>()
  const [active, setActive] = useState<number | null>(null)
  const [showTable, setShowTable] = useState(false)

  const max = niceMax(Math.max(0, ...days.map((d) => d.completed + d.failed)))
  const plotW = Math.max(0, width - MARGIN.left - MARGIN.right)
  const plotH = HEIGHT - MARGIN.top - MARGIN.bottom
  const slot = days.length ? plotW / days.length : 0
  const barW = Math.max(2, Math.min(BAR_MAX, slot * 0.6))
  const y = (v: number) => MARGIN.top + plotH - (v / max) * plotH
  const labelEvery = Math.max(1, Math.ceil(days.length / Math.max(1, Math.floor(plotW / 70))))
  const hovered = active !== null ? days[active] : null

  return (
    <div className="viz-root space-y-3">
      <div className="flex flex-wrap items-center gap-4 text-sm">
        <span className="flex items-center gap-2">
          <span className="size-3 rounded-[2px]" style={{ background: 'var(--viz-series-1)' }} aria-hidden />
          Completed
        </span>
        <span className="flex items-center gap-2">
          <span className="size-3 rounded-[2px]" style={{ background: 'var(--viz-critical)' }} aria-hidden />
          Failed
        </span>
        <span className="flex-1" />
        <Button variant="ghost" size="sm" onClick={() => setShowTable(!showTable)} aria-pressed={showTable}>
          {showTable ? 'Show chart' : 'Show table'}
        </Button>
      </div>

      {showTable ? (
        <div className="max-h-72 overflow-auto rounded-md border">
          <Table>
            <TableHeader>
              <TableRow>
                <TableHead>Day</TableHead>
                <TableHead className="text-right">Completed</TableHead>
                <TableHead className="text-right">Failed</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {days.map((d) => (
                <TableRow key={d.day}>
                  <TableCell>{formatDate(d.day)}</TableCell>
                  <TableCell className="text-right tabular-nums">{d.completed}</TableCell>
                  <TableCell className="text-right tabular-nums">{d.failed}</TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </div>
      ) : (
        <div ref={ref} className="relative w-full" onPointerLeave={() => setActive(null)}>
          {width > 0 && (
            <svg width={width} height={HEIGHT} role="img" aria-label="Agent runs per day, completed and failed">
              {[0, max / 2, max].map((tick) => (
                <g key={tick}>
                  <line x1={MARGIN.left} x2={width - MARGIN.right} y1={y(tick)} y2={y(tick)} stroke="var(--viz-grid)" strokeWidth={1} />
                  <text x={MARGIN.left - 6} y={y(tick)} dy="0.32em" textAnchor="end" className="fill-muted-foreground text-[11px] tabular-nums">
                    {Number.isInteger(tick) ? tick.toLocaleString() : tick.toFixed(1)}
                  </text>
                </g>
              ))}
              {days.map((d, i) => {
                const x = MARGIN.left + i * slot + (slot - barW) / 2
                const completedH = (d.completed / max) * plotH
                const failedH = (d.failed / max) * plotH
                const base = MARGIN.top + plotH
                const dim = active !== null && active !== i
                return (
                  <g key={d.day} opacity={dim ? 0.55 : 1}>
                    {d.completed > 0 && (
                      <path d={columnPath(x, base - completedH, barW, completedH, d.failed === 0)} fill="var(--viz-series-1)" />
                    )}
                    {d.failed > 0 && (
                      <path
                        d={columnPath(x, base - completedH - failedH - (d.completed > 0 ? GAP : 0), barW, failedH, true)}
                        fill="var(--viz-critical)"
                      />
                    )}
                    {i % labelEvery === 0 && (
                      <text x={x + barW / 2} y={HEIGHT - 6} textAnchor="middle" className="fill-muted-foreground text-[11px]">
                        {formatDate(d.day).replace(/, \d{4}$/, '')}
                      </text>
                    )}
                    {/* hit target: the whole slot, bigger than the mark; same details on focus */}
                    <rect
                      x={MARGIN.left + i * slot}
                      y={MARGIN.top}
                      width={slot}
                      height={plotH}
                      fill="transparent"
                      tabIndex={0}
                      aria-label={`${formatDate(d.day)}: ${d.completed} completed, ${d.failed} failed`}
                      onPointerEnter={() => setActive(i)}
                      onFocus={() => setActive(i)}
                      onBlur={() => setActive(null)}
                      className="outline-none"
                    />
                  </g>
                )
              })}
            </svg>
          )}
          {hovered && active !== null && (
            <div
              role="tooltip"
              className="bg-popover text-popover-foreground pointer-events-none absolute top-0 z-10 rounded-md border px-3 py-2 text-xs shadow-sm"
              style={{
                left: Math.min(Math.max(0, MARGIN.left + active * slot + slot / 2 - 70), Math.max(0, width - 140)),
              }}
            >
              <p className="text-muted-foreground mb-1">{formatDate(hovered.day)}</p>
              <p className="flex items-center gap-2">
                <span className="h-0.5 w-3" style={{ background: 'var(--viz-series-1)' }} aria-hidden />
                <span className="font-semibold tabular-nums">{hovered.completed}</span> completed
              </p>
              <p className="flex items-center gap-2">
                <span className="h-0.5 w-3" style={{ background: 'var(--viz-critical)' }} aria-hidden />
                <span className="font-semibold tabular-nums">{hovered.failed}</span> failed
              </p>
            </div>
          )}
        </div>
      )}
    </div>
  )
}

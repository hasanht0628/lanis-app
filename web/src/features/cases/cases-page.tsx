import { useCallback, useEffect, useState } from 'react'
import { Link, useNavigate, useSearchParams } from 'react-router'

import { ListSkeleton } from '@/components/common/loading'
import { EmptyState, ErrorState } from '@/components/common/states'
import { StatusBadge } from '@/components/common/status-badge'
import { PageHeader } from '@/components/layout/page-header'
import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from '@/components/ui/table'
import { useDebouncedValue } from '@/hooks/use-debounced-value'
import { labelFor, useLookups } from '@/hooks/use-lookups'
import { formatMoney, humanize, timeAgo } from '@/lib/format'

import { type CaseFilters, useCases } from './api'
import { CaseFiltersBar } from './components/case-filters'

const PAGE_SIZE = 50

/** Filters live in the URL so a filtered list can be shared or bookmarked. */
function useFilterParams(): [CaseFilters, (next: Partial<CaseFilters>) => void] {
  const [params, setParams] = useSearchParams()
  const filters = fromParams(params)
  const update = useCallback(
    (next: Partial<CaseFilters>) => {
      setParams(
        (current) => {
          const merged = { ...fromParams(current), offset: 0, ...next }
          return toParams(merged)
        },
        { replace: true },
      )
    },
    [setParams],
  )
  return [filters, update]
}

function fromParams(params: URLSearchParams): CaseFilters {
  return {
    search: params.get('search') ?? undefined,
    status: params.get('status') ?? undefined,
    stage: params.get('stage') ?? undefined,
    client_id: params.get('client') ?? undefined,
    hold: params.get('hold') ?? undefined,
    needs_attention: params.get('attention') === '1' ? true : undefined,
    offset: Number(params.get('offset') ?? 0),
  }
}

function toParams(filters: CaseFilters): URLSearchParams {
  const out = new URLSearchParams()
  if (filters.search) out.set('search', filters.search)
  if (filters.status) out.set('status', filters.status)
  if (filters.stage) out.set('stage', filters.stage)
  if (filters.client_id) out.set('client', filters.client_id)
  if (filters.hold) out.set('hold', filters.hold)
  if (filters.needs_attention) out.set('attention', '1')
  if (filters.offset) out.set('offset', String(filters.offset))
  return out
}

export function CasesPage() {
  const navigate = useNavigate()
  const lookups = useLookups()
  const [filters, setFilters] = useFilterParams()
  const [search, setSearch] = useState(filters.search ?? '')
  const debounced = useDebouncedValue(search)
  const currentSearch = filters.search
  useEffect(() => {
    if ((debounced || undefined) !== currentSearch) setFilters({ search: debounced || undefined })
  }, [debounced, currentSearch, setFilters])

  const cases = useCases({ ...filters, limit: PAGE_SIZE })
  const page = cases.data
  const offset = filters.offset ?? 0

  return (
    <>
      <PageHeader title="Cases" description={page ? `${page.total.toLocaleString()} cases` : ' '} />
      <CaseFiltersBar
        search={search}
        onSearch={setSearch}
        filters={filters}
        onChange={setFilters}
        lookups={lookups.data}
      />

      {cases.isPending && <ListSkeleton rows={8} />}
      {cases.isError && <ErrorState error={cases.error} onRetry={() => cases.refetch()} />}
      {page?.items.length === 0 && <EmptyState title="No cases match these filters" />}
      {page && page.items.length > 0 && (
        <>
          <div className="rounded-lg border">
            <Table>
              <TableHeader>
                <TableRow>
                  <TableHead>Case</TableHead>
                  <TableHead>Consumer</TableHead>
                  <TableHead className="hidden lg:table-cell">Client</TableHead>
                  <TableHead className="hidden sm:table-cell">Stage</TableHead>
                  <TableHead>Status</TableHead>
                  <TableHead className="text-right">Balance</TableHead>
                  <TableHead className="hidden md:table-cell">Flags</TableHead>
                  <TableHead className="hidden xl:table-cell">Updated</TableHead>
                </TableRow>
              </TableHeader>
              <TableBody>
                {page.items.map((c) => (
                  <TableRow
                    key={c.id}
                    className="cursor-pointer"
                    onClick={() => navigate(`/cases/${c.id}`)}
                  >
                    <TableCell className="font-mono text-xs">
                      <Link to={`/cases/${c.id}`} onClick={(e) => e.stopPropagation()} className="hover:underline">
                        {c.case_number}
                      </Link>
                    </TableCell>
                    <TableCell className="max-w-48 truncate">{c.consumer_name}</TableCell>
                    <TableCell className="text-muted-foreground hidden max-w-48 truncate lg:table-cell">
                      {c.client_name}
                    </TableCell>
                    <TableCell className="hidden max-w-64 truncate text-sm sm:table-cell">
                      {labelFor(lookups.data?.stages, c.lifecycle_stage)}
                    </TableCell>
                    <TableCell>
                      <StatusBadge value={c.status} />
                    </TableCell>
                    <TableCell className="text-right tabular-nums">{formatMoney(c.current_balance)}</TableCell>
                    <TableCell className="hidden md:table-cell">
                      <div className="flex flex-wrap gap-1">
                        {c.needs_attention && <Badge variant="destructive">Needs attention</Badge>}
                        {c.pending_approvals > 0 && <Badge>Approval</Badge>}
                        {c.active_holds.map((h) => (
                          <Badge key={h} variant="outline">
                            {humanize(h)}
                          </Badge>
                        ))}
                      </div>
                    </TableCell>
                    <TableCell className="text-muted-foreground hidden text-xs xl:table-cell">
                      {timeAgo(c.updated_at)}
                    </TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          </div>
          <div className="mt-3 flex items-center justify-between text-sm">
            <span className="text-muted-foreground">
              {offset + 1}–{Math.min(offset + PAGE_SIZE, page.total)} of {page.total.toLocaleString()}
            </span>
            <div className="flex gap-2">
              <Button
                variant="outline"
                size="sm"
                disabled={offset === 0}
                onClick={() => setFilters({ offset: Math.max(0, offset - PAGE_SIZE) })}
              >
                Previous
              </Button>
              <Button
                variant="outline"
                size="sm"
                disabled={offset + PAGE_SIZE >= page.total}
                onClick={() => setFilters({ offset: offset + PAGE_SIZE })}
              >
                Next
              </Button>
            </div>
          </div>
        </>
      )}
    </>
  )
}

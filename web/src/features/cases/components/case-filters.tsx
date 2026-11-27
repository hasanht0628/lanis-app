import { Search, X } from 'lucide-react'

import type { Lookups } from '@/api/types'
import { Button } from '@/components/ui/button'
import { Input } from '@/components/ui/input'
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select'
import { humanize } from '@/lib/format'

import type { CaseFilters } from '../api'

const ALL = '__all__'

function FilterSelect({
  label,
  value,
  options,
  onChange,
}: {
  label: string
  value: string | undefined
  options: { value: string; label: string }[]
  onChange: (value: string | undefined) => void
}) {
  return (
    <Select value={value ?? ALL} onValueChange={(v) => onChange(v === ALL ? undefined : v)}>
      <SelectTrigger className="w-44" aria-label={label}>
        <SelectValue placeholder={label} />
      </SelectTrigger>
      <SelectContent>
        <SelectItem value={ALL}>All {label.toLowerCase()}</SelectItem>
        {options.map((o) => (
          <SelectItem key={o.value} value={o.value}>
            {o.label}
          </SelectItem>
        ))}
      </SelectContent>
    </Select>
  )
}

export function CaseFiltersBar({
  search,
  onSearch,
  filters,
  onChange,
  lookups,
}: {
  search: string
  onSearch: (value: string) => void
  filters: CaseFilters
  onChange: (next: Partial<CaseFilters>) => void
  lookups: Lookups | undefined
}) {
  const active =
    !!filters.search || !!filters.status || !!filters.stage || !!filters.client_id || !!filters.hold ||
    !!filters.needs_attention
  return (
    <div className="mb-4 flex flex-wrap items-center gap-2">
      <div className="relative w-full sm:w-72">
        <Search className="text-muted-foreground absolute top-1/2 left-2.5 size-4 -translate-y-1/2" aria-hidden />
        <Input
          type="search"
          value={search}
          onChange={(e) => onSearch(e.target.value)}
          placeholder="Case number or consumer name"
          aria-label="Search cases"
          className="pl-8"
        />
      </div>
      <FilterSelect
        label="Statuses"
        value={filters.status}
        options={(lookups?.case_statuses ?? []).map((s) => ({ value: s, label: humanize(s) }))}
        onChange={(status) => onChange({ status })}
      />
      <FilterSelect
        label="Stages"
        value={filters.stage}
        options={lookups?.stages ?? []}
        onChange={(stage) => onChange({ stage })}
      />
      <FilterSelect
        label="Clients"
        value={filters.client_id}
        options={(lookups?.clients ?? []).map((c) => ({ value: c.id, label: c.name }))}
        onChange={(client_id) => onChange({ client_id })}
      />
      <FilterSelect
        label="Holds"
        value={filters.hold}
        options={lookups?.hold_types ?? []}
        onChange={(hold) => onChange({ hold })}
      />
      <Button
        variant={filters.needs_attention ? 'default' : 'outline'}
        size="sm"
        aria-pressed={!!filters.needs_attention}
        onClick={() => onChange({ needs_attention: filters.needs_attention ? undefined : true })}
      >
        Needs attention
      </Button>
      {active && (
        <Button
          variant="ghost"
          size="sm"
          onClick={() => {
            onSearch('')
            onChange({ search: undefined, status: undefined, stage: undefined, client_id: undefined,
                       hold: undefined, needs_attention: undefined })
          }}
        >
          <X className="size-4" /> Clear
        </Button>
      )}
    </div>
  )
}

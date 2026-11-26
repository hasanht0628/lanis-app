/** Display helpers: dates, money, and readable labels for the system's codes. */

const dateTime = new Intl.DateTimeFormat('en-US', {
  month: 'short',
  day: 'numeric',
  year: 'numeric',
  hour: 'numeric',
  minute: '2-digit',
})
const dateOnly = new Intl.DateTimeFormat('en-US', { month: 'short', day: 'numeric', year: 'numeric' })
const relative = new Intl.RelativeTimeFormat('en-US', { numeric: 'auto' })
const usd = new Intl.NumberFormat('en-US', { style: 'currency', currency: 'USD' })

export function formatDateTime(value: string | null | undefined): string {
  return value ? dateTime.format(new Date(value)) : '—'
}

export function formatDate(value: string | null | undefined): string {
  if (!value) return '—'
  // Plain dates ("2025-05-15") are calendar dates, not instants: do not shift by timezone.
  const date = /^\d{4}-\d{2}-\d{2}$/.test(value) ? new Date(`${value}T12:00:00`) : new Date(value)
  return dateOnly.format(date)
}

export function timeAgo(value: string | null | undefined): string {
  if (!value) return '—'
  const seconds = Math.round((new Date(value).getTime() - Date.now()) / 1000)
  const units: [Intl.RelativeTimeFormatUnit, number][] = [
    ['year', 31_536_000],
    ['month', 2_592_000],
    ['day', 86_400],
    ['hour', 3_600],
    ['minute', 60],
  ]
  for (const [unit, size] of units) {
    if (Math.abs(seconds) >= size) return relative.format(Math.round(seconds / size), unit)
  }
  return 'just now'
}

export function formatMoney(value: string | null | undefined): string {
  return value == null ? '—' : usd.format(Number(value))
}

export function formatDuration(ms: number | null | undefined): string {
  if (ms == null) return '—'
  return ms < 1000 ? `${ms} ms` : `${(ms / 1000).toFixed(1)} s`
}

/** "attorney_pre_demand_review" -> "Attorney pre demand review" */
export function humanize(code: string | null | undefined): string {
  if (!code) return '—'
  const text = code.replace(/[_.:]+/g, ' ').trim()
  return text.charAt(0).toUpperCase() + text.slice(1)
}

const ROLE_LABELS: Record<string, string> = {
  firm_admin: 'Firm admin',
  attorney: 'Attorney',
  reviewer: 'Reviewer',
  operator: 'Operator',
  client_viewer: 'Client viewer',
}

export function roleLabel(role: string): string {
  return ROLE_LABELS[role] ?? humanize(role)
}

const AGENT_LABELS: Record<string, string> = {
  notes_extraction: 'Notes Extraction Agent',
  pre_demand_checklist: 'Pre-demand Checklist Agent',
}

export function agentLabel(name: string): string {
  return AGENT_LABELS[name] ?? humanize(name)
}

export function tokens(usage: Record<string, unknown> | null | undefined): string {
  if (!usage) return '—'
  const input = Number(usage.input_tokens ?? 0)
  const output = Number(usage.output_tokens ?? 0)
  return input || output ? `${input.toLocaleString()} in / ${output.toLocaleString()} out` : '—'
}

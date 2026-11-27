import { Badge } from '@/components/ui/badge'
import { cn } from '@/lib/utils'
import { humanize } from '@/lib/format'

type Tone = 'neutral' | 'good' | 'warn' | 'bad' | 'info'

const TONES: Record<Tone, string> = {
  neutral: 'bg-muted text-muted-foreground',
  good: 'bg-emerald-100 text-emerald-900 dark:bg-emerald-950 dark:text-emerald-200',
  warn: 'bg-amber-100 text-amber-900 dark:bg-amber-950 dark:text-amber-200',
  bad: 'bg-red-100 text-red-900 dark:bg-red-950 dark:text-red-200',
  info: 'bg-sky-100 text-sky-900 dark:bg-sky-950 dark:text-sky-200',
}

/** Statuses and outcomes used across the system, and how alarming each one is. */
const TONE_FOR: Record<string, Tone> = {
  // approvals
  pending: 'warn',
  approved: 'good',
  rejected: 'bad',
  changes_requested: 'warn',
  withdrawn: 'neutral',
  // cases
  active: 'good',
  intake_review: 'warn',
  paused: 'warn',
  closed: 'neutral',
  // tasks / runs / lifecycle state
  completed: 'good',
  running: 'info',
  waiting: 'warn',
  queued: 'neutral',
  failed: 'bad',
  cancelled: 'neutral',
  blocked: 'warn',
  escalated: 'bad',
  awaiting_approval: 'warn',
  finished: 'neutral',
  // step outcomes
  clear: 'good',
  generated: 'good',
  mailed: 'good',
  pass: 'good',
  fresh: 'good',
  accepted: 'good',
  all_supported: 'good',
  released: 'good',
  filed: 'good',
  not_required: 'neutral',
  letter_date_passed: 'warn',
  review: 'warn',
  draft: 'neutral',
  final: 'good',
  archived: 'neutral',
  issues_found: 'warn',
  incomplete: 'bad',
  fail: 'bad',
  stale: 'warn',
  // holds
  resolved: 'neutral',
}

export function StatusBadge({ value, className }: { value: string | null | undefined; className?: string }) {
  if (!value) return null
  const tone = TONE_FOR[value] ?? 'neutral'
  return (
    <Badge variant="secondary" className={cn('font-medium', TONES[tone], className)}>
      {humanize(value)}
    </Badge>
  )
}

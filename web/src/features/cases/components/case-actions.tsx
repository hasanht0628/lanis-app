import { useState } from 'react'
import { toast } from 'sonner'

import { errorMessage } from '@/api/errors'
import type { CaseDetail, Choice, HoldView } from '@/api/types'
import { Button } from '@/components/ui/button'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from '@/components/ui/dialog'
import { Label } from '@/components/ui/label'
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from '@/components/ui/select'
import { Textarea } from '@/components/ui/textarea'
import { humanize } from '@/lib/format'

import { useReleaseHold, useReportEvent, useResume } from '../api'

/**
 * A dialog with a choice (optional) and notes. The workflow decides whether the signed-in user
 * may do it (roles) - a refusal comes back as the error message.
 */
function ActionDialog({
  trigger,
  title,
  description,
  choices,
  choiceLabel,
  notesLabel,
  notesRequired,
  submitLabel,
  onSubmit,
}: {
  trigger: React.ReactNode
  title: string
  description: string
  choices?: Choice[]
  choiceLabel?: string
  notesLabel: string
  notesRequired?: boolean
  submitLabel: string
  onSubmit: (choice: string | null, notes: string | null) => Promise<unknown>
}) {
  const [open, setOpen] = useState(false)
  const [choice, setChoice] = useState<string | null>(null)
  const [notes, setNotes] = useState('')
  const [pending, setPending] = useState(false)
  const ready = (!choices || choice) && (!notesRequired || notes.trim())

  async function submit() {
    setPending(true)
    try {
      await onSubmit(choice, notes.trim() || null)
      toast.success(`${submitLabel}: done`)
      setOpen(false)
      setChoice(null)
      setNotes('')
    } catch (e) {
      toast.error(errorMessage(e))
    } finally {
      setPending(false)
    }
  }

  return (
    <Dialog open={open} onOpenChange={setOpen}>
      <DialogTrigger asChild>{trigger}</DialogTrigger>
      <DialogContent>
        <DialogHeader>
          <DialogTitle>{title}</DialogTitle>
          <DialogDescription>{description}</DialogDescription>
        </DialogHeader>
        <div className="space-y-4">
          {choices && (
            <div className="space-y-2">
              <Label>{choiceLabel}</Label>
              <Select value={choice ?? undefined} onValueChange={setChoice}>
                <SelectTrigger className="w-full">
                  <SelectValue placeholder="Choose…" />
                </SelectTrigger>
                <SelectContent>
                  {choices.map((c) => (
                    <SelectItem key={c.value} value={c.value}>
                      {c.label}
                    </SelectItem>
                  ))}
                </SelectContent>
              </Select>
            </div>
          )}
          <div className="space-y-2">
            <Label htmlFor="action-notes">{notesLabel}</Label>
            <Textarea id="action-notes" rows={4} maxLength={2000} value={notes} onChange={(e) => setNotes(e.target.value)} />
          </div>
        </div>
        <DialogFooter>
          <Button variant="outline" onClick={() => setOpen(false)} disabled={pending}>
            Cancel
          </Button>
          <Button onClick={submit} disabled={!ready || pending}>
            {pending ? 'Sending…' : submitLabel}
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}

export function ReportEventButton({ caseDetail }: { caseDetail: CaseDetail }) {
  const report = useReportEvent(caseDetail.id)
  if (caseDetail.actions.events.length === 0) return null
  return (
    <ActionDialog
      trigger={<Button variant="outline">Report an event</Button>}
      title="Report an event"
      description="Opens the event's hold on this case (e.g. a dispute or a bankruptcy notice). Recorded with your name."
      choices={caseDetail.actions.events}
      choiceLabel="Event"
      notesLabel="Note (what happened, where it came from)"
      submitLabel="Report"
      onSubmit={(event, note) => report.mutateAsync({ event_type: event!, note })}
    />
  )
}

export function ResumeButton({ caseDetail }: { caseDetail: CaseDetail }) {
  const resume = useResume(caseDetail.id)
  if (!caseDetail.open_escalation) return null
  return (
    <ActionDialog
      trigger={<Button>Decide where it continues</Button>}
      title="Resume the case"
      description={`The lifecycle stopped: ${caseDetail.open_escalation.detail ?? 'needs a person'}. Choose where it continues. Attorneys, reviewers and firm admins only.`}
      choices={caseDetail.actions.resume_targets}
      choiceLabel="Continue at"
      notesLabel="Reason"
      notesRequired
      submitLabel="Resume"
      onSubmit={(target, notes) => resume.mutateAsync({ target: target!, notes })}
    />
  )
}

export function ReleaseHoldButton({ caseId, hold }: { caseId: string; hold: HoldView }) {
  const release = useReleaseHold(caseId)
  return (
    <ActionDialog
      trigger={
        <Button size="sm" variant="outline">
          Release
        </Button>
      }
      title={`Release the ${humanize(hold.hold_type).toLowerCase()} hold`}
      description="Only the roles the workflow allows for this hold type can release it. The release is recorded with your name."
      notesLabel="Reason / evidence"
      notesRequired
      submitLabel="Release hold"
      onSubmit={(_, notes) => release.mutateAsync({ holdId: hold.id, notes })}
    />
  )
}

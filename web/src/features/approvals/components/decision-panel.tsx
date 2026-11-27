import { useState } from 'react'
import { useNavigate } from 'react-router'
import { toast } from 'sonner'

import { errorMessage } from '@/api/errors'
import type { ApprovalDetail, Decision } from '@/api/types'
import { Alert, AlertDescription } from '@/components/ui/alert'
import { Button } from '@/components/ui/button'
import { Card, CardContent, CardDescription, CardFooter, CardHeader, CardTitle } from '@/components/ui/card'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog'
import { Label } from '@/components/ui/label'
import { Textarea } from '@/components/ui/textarea'
import { formatDateTime, humanize, roleLabel } from '@/lib/format'

import { useDecide } from '../api'

const LABELS: Record<Decision, string> = {
  approve: 'Approve',
  request_changes: 'Request changes',
  reject: 'Reject',
}

/** Approve / request changes / reject. The workflow checks the role again and records it. */
export function DecisionPanel({
  approval,
  onBeforeDecide,
}: {
  approval: ApprovalDetail
  onBeforeDecide?: () => void
}) {
  const navigate = useNavigate()
  const decide = useDecide(approval.id)
  const [notes, setNotes] = useState('')
  const [confirm, setConfirm] = useState<Decision | null>(null)

  if (approval.status !== 'pending') {
    return (
      <Card>
        <CardHeader>
          <CardTitle>Decision</CardTitle>
          <CardDescription>
            {humanize(approval.status)}
            {approval.reviewer && ` by ${approval.reviewer.display_name}`} ·{' '}
            {formatDateTime(approval.decided_at)}
          </CardDescription>
        </CardHeader>
        {approval.review_notes && (
          <CardContent>
            <p className="text-sm whitespace-pre-wrap">{approval.review_notes}</p>
          </CardContent>
        )}
      </Card>
    )
  }

  const needsNotes = (d: Decision) => d !== 'approve'

  async function submit(decision: Decision) {
    onBeforeDecide?.() // report the active review time with the decision
    try {
      const result = await decide.mutateAsync({ decision, notes: notes.trim() || null })
      toast.success(`${LABELS[decision]}: ${humanize(result.status)}`)
      setConfirm(null)
      navigate('/')
    } catch (e) {
      setConfirm(null)
      toast.error(errorMessage(e))
    }
  }

  return (
    <Card>
      <CardHeader>
        <CardTitle>Your decision</CardTitle>
        <CardDescription>
          Decided by: {approval.approver_roles.map(roleLabel).join(' / ') || '—'}
        </CardDescription>
      </CardHeader>
      <CardContent className="space-y-3">
        {!approval.can_decide && (
          <Alert>
            <AlertDescription>
              Only {approval.approver_roles.map(roleLabel).join(' / ')} can decide this. You can review it.
            </AlertDescription>
          </Alert>
        )}
        <div className="space-y-2">
          <Label htmlFor="notes">Notes</Label>
          <Textarea
            id="notes"
            rows={5}
            maxLength={4000}
            placeholder="Required to reject or request changes."
            value={notes}
            onChange={(e) => setNotes(e.target.value)}
            disabled={!approval.can_decide || decide.isPending}
          />
        </div>
      </CardContent>
      <CardFooter className="flex flex-col gap-2">
        <Button
          className="w-full"
          disabled={!approval.can_decide || decide.isPending}
          onClick={() => setConfirm('approve')}
        >
          Approve
        </Button>
        <div className="grid w-full grid-cols-2 gap-2">
          <Button
            variant="outline"
            disabled={!approval.can_decide || decide.isPending || !notes.trim()}
            onClick={() => setConfirm('request_changes')}
          >
            Request changes
          </Button>
          <Button
            variant="destructive"
            disabled={!approval.can_decide || decide.isPending || !notes.trim()}
            onClick={() => setConfirm('reject')}
          >
            Reject
          </Button>
        </div>
      </CardFooter>

      <Dialog open={confirm !== null} onOpenChange={(open) => !open && setConfirm(null)}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>{confirm && LABELS[confirm]}?</DialogTitle>
            <DialogDescription>
              {approval.title} for {approval.case_number}. This is recorded with your name and cannot be
              changed afterwards.
            </DialogDescription>
          </DialogHeader>
          {confirm && needsNotes(confirm) && <p className="text-sm whitespace-pre-wrap">{notes}</p>}
          <DialogFooter>
            <Button variant="outline" onClick={() => setConfirm(null)} disabled={decide.isPending}>
              Cancel
            </Button>
            <Button
              variant={confirm === 'reject' ? 'destructive' : 'default'}
              disabled={decide.isPending}
              onClick={() => confirm && submit(confirm)}
            >
              {decide.isPending ? 'Sending…' : confirm && LABELS[confirm]}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </Card>
  )
}

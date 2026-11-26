import { FileText } from 'lucide-react'
import { useState } from 'react'
import { toast } from 'sonner'

import { openProtectedFile } from '@/api/client'
import { errorMessage } from '@/api/errors'
import type { DocumentRef } from '@/api/types'
import { StatusBadge } from '@/components/common/status-badge'
import { Button } from '@/components/ui/button'
import { formatDateTime } from '@/lib/format'

export function DocumentsList({ documents }: { documents: DocumentRef[] }) {
  const [opening, setOpening] = useState<string | null>(null)
  if (documents.length === 0) {
    return <p className="text-muted-foreground text-sm">No documents yet.</p>
  }

  async function open(id: string) {
    setOpening(id)
    try {
      await openProtectedFile(`/api/v1/documents/${id}/file`)
    } catch (e) {
      toast.error(`Could not open the document: ${errorMessage(e)}`)
    } finally {
      setOpening(null)
    }
  }

  return (
    <ul className="divide-y rounded-md border">
      {documents.map((d) => (
        <li key={d.id} className="flex flex-wrap items-center gap-3 p-3">
          <FileText className="text-muted-foreground size-4" aria-hidden />
          <div className="min-w-0 flex-1">
            <p className="text-sm font-medium">{d.title}</p>
            <p className="text-muted-foreground text-xs">
              {d.source_type ?? d.document_type} · {formatDateTime(d.created_at)} ·{' '}
              <span className="font-mono" title={d.sha256}>
                sha {d.sha256.slice(0, 10)}
              </span>
            </p>
          </div>
          <StatusBadge value={d.status} />
          <Button size="sm" variant="outline" disabled={opening === d.id} onClick={() => open(d.id)}>
            {opening === d.id ? 'Opening…' : 'Open'}
          </Button>
        </li>
      ))}
    </ul>
  )
}

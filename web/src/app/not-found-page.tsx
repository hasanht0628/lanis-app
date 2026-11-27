import { Link } from 'react-router'

import { EmptyState } from '@/components/common/states'
import { Button } from '@/components/ui/button'

export function NotFoundPage() {
  return (
    <EmptyState title="This page does not exist">
      <Button asChild variant="outline" size="sm" className="mt-2">
        <Link to="/">Back to the inbox</Link>
      </Button>
    </EmptyState>
  )
}

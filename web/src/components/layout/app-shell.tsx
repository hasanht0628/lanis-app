import { Activity, AlertTriangle, BarChart3, Briefcase, Inbox, Menu, Scale } from 'lucide-react'
import { type ComponentType, useState } from 'react'
import { NavLink, Outlet } from 'react-router'

import { Badge } from '@/components/ui/badge'
import { Button } from '@/components/ui/button'
import { Sheet, SheetContent, SheetTitle, SheetTrigger } from '@/components/ui/sheet'
import { useApprovals } from '@/features/approvals/api'
import { useAttention } from '@/features/attention/api'
import { cn } from '@/lib/utils'

import { ThemeToggle } from './theme-toggle'
import { UserMenu } from './user-menu'

type NavItem = { to: string; label: string; icon: ComponentType<{ className?: string }>; count?: number }

function useNavItems(): NavItem[] {
  const approvals = useApprovals('pending')
  const attention = useAttention()
  return [
    { to: '/', label: 'Inbox', icon: Inbox, count: approvals.data?.length },
    { to: '/cases', label: 'Cases', icon: Briefcase },
    { to: '/agents', label: 'Agent activity', icon: Activity },
    { to: '/attention', label: 'Needs attention', icon: AlertTriangle, count: attention.data?.length },
    { to: '/stats', label: 'Agent stats', icon: BarChart3 },
  ]
}

function Nav({ items, onNavigate }: { items: NavItem[]; onNavigate?: () => void }) {
  return (
    <nav aria-label="Main" className="flex flex-col gap-1">
      {items.map(({ to, label, icon: Icon, count }) => (
        <NavLink
          key={to}
          to={to}
          end={to === '/'}
          onClick={onNavigate}
          className={({ isActive }) =>
            cn(
              'flex items-center gap-3 rounded-md px-3 py-2 text-sm font-medium transition-colors',
              isActive ? 'bg-accent text-accent-foreground' : 'text-muted-foreground hover:bg-accent/60',
            )
          }
        >
          <Icon className="size-4" aria-hidden />
          <span className="flex-1">{label}</span>
          {count ? (
            <Badge variant="secondary" className="tabular-nums" aria-label={`${count} items`}>
              {count}
            </Badge>
          ) : null}
        </NavLink>
      ))}
    </nav>
  )
}

function Brand() {
  return (
    <div className="flex items-center gap-2 px-3 font-semibold">
      <Scale className="size-5" aria-hidden />
      Lanis
    </div>
  )
}

export function AppShell() {
  const items = useNavItems()
  const [menuOpen, setMenuOpen] = useState(false)
  return (
    <div className="bg-background flex min-h-svh">
      <aside className="bg-sidebar hidden w-60 shrink-0 flex-col gap-6 border-r p-3 md:flex">
        <div className="pt-2">
          <Brand />
        </div>
        <Nav items={items} />
      </aside>

      <div className="flex min-w-0 flex-1 flex-col">
        <header className="flex h-14 items-center gap-2 border-b px-4">
          <Sheet open={menuOpen} onOpenChange={setMenuOpen}>
            <SheetTrigger asChild>
              <Button variant="ghost" size="icon" className="md:hidden" aria-label="Open menu">
                <Menu className="size-5" />
              </Button>
            </SheetTrigger>
            <SheetContent side="left" className="w-64 p-3">
              <SheetTitle className="sr-only">Menu</SheetTitle>
              <div className="py-3">
                <Brand />
              </div>
              <Nav items={items} onNavigate={() => setMenuOpen(false)} />
            </SheetContent>
          </Sheet>
          <div className="flex-1" />
          <ThemeToggle />
          <UserMenu />
        </header>
        <main className="mx-auto w-full max-w-7xl flex-1 p-4 md:p-6">
          <Outlet />
        </main>
      </div>
    </div>
  )
}

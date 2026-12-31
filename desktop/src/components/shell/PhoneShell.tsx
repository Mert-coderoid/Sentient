/** The frame on a phone-sized screen: a slim bar, and the sidebar as a drawer. Pages are the same as on the desktop. */
import { IconBell, IconEdit, IconMenu2 } from '@tabler/icons-react'
import * as DialogPrimitive from '@radix-ui/react-dialog'
import { useEffect } from 'react'
import { useLocation, useNavigate, useParams } from 'react-router'
import { IconButton } from '@/components/ui'
import { useNotificationStore } from '@/stores/notifications'
import { useUI } from '@/stores/ui'
import { SensorIndicator } from './SensorIndicator'
import { NAV, Sidebar } from './Sidebar'
import { StopButton } from './StopControls'
import { StatusPill } from './TitleBar'

function useTitle(): string {
  const { pathname } = useLocation()
  if (pathname.startsWith('/settings')) return 'Settings'
  if (pathname.startsWith('/notifications')) return 'Notifications'
  if (pathname.startsWith('/private/')) return 'Private chat'
  return NAV.find((n) => pathname.startsWith(n.match))?.label ?? 'Sentient'
}

export function PhoneBar() {
  const navigate = useNavigate()
  const title = useTitle()
  const unread = useNotificationStore((s) => s.unread)
  const setDrawerOpen = useUI((s) => s.setDrawerOpen)
  return (
    <header className="flex h-13 shrink-0 items-center gap-1 bg-bg px-1.5">
      <IconButton size="lg" label="Menu" icon={<IconMenu2 size={20} />} onClick={() => setDrawerOpen(true)} />
      <span className="min-w-0 flex-1 truncate px-1 text-md font-semibold text-fg">{title}</span>
      <SensorIndicator />
      <div className="relative">
        <IconButton size="lg" label={unread ? `Notifications (${unread} unread)` : 'Notifications'} icon={<IconBell size={19} />} onClick={() => navigate('/notifications')} />
        {unread > 0 && (
          <span className="pointer-events-none absolute right-0.5 top-0.5 flex h-4 min-w-4 items-center justify-center rounded-full bg-accent px-1 text-[10px] font-semibold leading-none text-accent-fg">
            {unread > 99 ? '99+' : unread}
          </span>
        )}
      </div>
      <IconButton size="lg" label="New chat" icon={<IconEdit size={19} />} onClick={() => navigate('/chat', { state: { fresh: Date.now() } })} />
    </header>
  )
}

export function PhoneDrawer() {
  const open = useUI((s) => s.drawerOpen)
  const setOpen = useUI((s) => s.setDrawerOpen)
  const location = useLocation()
  const { sessionId } = useParams()
  // wherever a tap in the drawer leads, the page is what the user wants to see next
  useEffect(() => setOpen(false), [location.key, sessionId, setOpen])
  return (
    <DialogPrimitive.Root open={open} onOpenChange={setOpen}>
      <DialogPrimitive.Portal>
        <DialogPrimitive.Overlay className="fixed inset-0 z-40 bg-black/45 data-[state=closed]:animate-overlay-out data-[state=open]:animate-overlay-in" />
        <DialogPrimitive.Content
          onOpenAutoFocus={(e) => e.preventDefault()}
          className="phone-drawer fixed bottom-0 left-0 top-0 z-40 flex w-[min(84vw,320px)] flex-col border-r border-border-strong bg-bg shadow-pop outline-none data-[state=closed]:animate-sheet-left-out data-[state=open]:animate-sheet-left-in"
        >
          <DialogPrimitive.Title className="sr-only">Menu</DialogPrimitive.Title>
          <DialogPrimitive.Description className="sr-only">Pages and chats</DialogPrimitive.Description>
          <div className="flex h-13 shrink-0 items-center justify-between gap-2 px-3">
            <StatusPill className="min-w-0" />
            <StopButton />
          </div>
          <Sidebar drawer />
        </DialogPrimitive.Content>
      </DialogPrimitive.Portal>
    </DialogPrimitive.Root>
  )
}

import { useRef, useState, type CSSProperties, type ReactNode } from 'react'
import { NavLink, useLocation, useNavigate } from 'react-router-dom'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import {
  Activity,
  House,
  ListVideo,
  LogOut,
  Menu,
  MonitorPlay,
  PanelLeftClose,
  PanelLeftOpen,
  Settings as SettingsIcon,
  Tv,
  Wifi,
  WifiOff,
  X,
} from 'lucide-react'
import { toast } from 'sonner'
import { api } from '@/lib/api'
import { useDismissableLayer } from '@/lib/a11y'
import { appIconFiles, useAppIcon } from '@/lib/appIcon'
import { useUiState } from '@/lib/uiState'
import { cn, formatNumber } from '@/lib/utils'
import { Button } from './ui'

const NAV = [
  { to: '/', label: 'Home', icon: House, end: true },
  { to: '/watch', label: 'Watch', icon: MonitorPlay, end: false },
  { to: '/channels', label: 'Channels', icon: Tv, end: false },
  { to: '/vods', label: 'VODs', icon: ListVideo, end: false },
  { to: '/jobs', label: 'Activity', icon: Activity, end: false },
  { to: '/settings', label: 'Settings', icon: SettingsIcon, end: false },
]

const EXPANDED_WIDTH = '15rem'
const RAIL_WIDTH = '4rem'

export function Layout({
  children,
  connected,
  username,
}: {
  children: ReactNode
  connected: boolean
  username: string | null
}) {
  const [mobileOpen, setMobileOpen] = useState(false)
  const drawerRef = useRef<HTMLElement>(null)
  const navigate = useNavigate()
  const location = useLocation()
  const queryClient = useQueryClient()
  const { sidebar, toggleSidebar, theater, immersive } = useUiState()
  // Theater and immersive both put the navigation away. Theater also takes all
  // the padding; immersive keeps a little, and the page keeps its own header.
  const navHidden = theater || immersive

  useDismissableLayer({
    open: mobileOpen,
    onClose: () => setMobileOpen(false),
    panelRef: drawerRef,
  })

  const logout = useMutation({
    mutationFn: api.logout,
    onSuccess: () => {
      queryClient.clear()
      toast.success('Signed out')
      navigate('/login')
    },
  })

  // The player wants every pixel; a settings form does not. Long lines of text
  // are harder to read, so only the watch page gives up the reading measure.
  const fullWidth = location.pathname.startsWith('/watch')
  // Watching a stream folds the sidebar to its rail, whatever it is set to
  // elsewhere: the player gets the room, and the setting is left alone.
  const watching = /^\/watch\/[^/]+/.test(location.pathname)
  const rail = sidebar === 'rail' || watching
  const width = rail ? RAIL_WIDTH : EXPANDED_WIDTH
  // One value drives the sidebar and the content offset, so they can never
  // disagree - which is what a hard-coded `lg:pl-60` guaranteed they would.
  // In glass the sidebar floats, inset by --sidebar-gap on every side.
  const contentOffset = navHidden ? '0rem' : `calc(${width} + var(--sidebar-gap))`

  return (
    <div
      className="flex min-h-screen"
      style={{ '--sidebar-w': contentOffset } as CSSProperties}
    >
      <a
        href="#main"
        className="sr-only z-50 focus:not-sr-only focus:fixed focus:left-4 focus:top-4 focus:rounded-lg focus:bg-ink-800 focus:px-3 focus:py-2 focus:text-sm focus:text-white"
      >
        Skip to content
      </a>

      {/* Sidebar: expanded, or collapsed to an icon rail. Theater and
          immersive modes slide it out of the way entirely. */}
      <aside
        aria-label="Main navigation"
        style={{ width }}
        className={cn(
          'panel-surface fixed top-[calc(var(--sidebar-gap)+var(--top-buffer))] bottom-(--sidebar-gap) left-(--sidebar-gap) z-30 hidden flex-col rounded-(--r-panel) py-5 transition-[width,transform] duration-200 lg:flex',
          'simple:border-y-0 simple:border-l-0',
          rail ? 'px-2' : 'px-3',
          navHidden && '-translate-x-[calc(100%+var(--sidebar-gap))]',
        )}
      >
        <Brand rail={rail} />
        <div className="mt-7 flex min-h-0 flex-1 flex-col gap-6 overflow-y-auto [scrollbar-width:none]">
          <Nav rail={rail} />
          <LiveNow rail={rail} />
        </div>
        <Footer
          rail={rail}
          connected={connected}
          username={username}
          onLogout={() => logout.mutate()}
          onToggle={watching ? undefined : toggleSidebar}
        />
      </aside>

      {/* Mobile drawer */}
      {mobileOpen && (
        <div className="fixed inset-0 z-40 lg:hidden">
          <div
            className="absolute inset-0 bg-black/70"
            onClick={() => setMobileOpen(false)}
            aria-hidden
          />
          <aside
            ref={drawerRef}
            aria-label="Main navigation"
            className="panel-surface absolute inset-y-0 left-0 flex w-64 flex-col px-3 pt-[calc(1.25rem+var(--top-buffer))] pb-5 simple:border-y-0 simple:border-l-0 glass:inset-y-2 glass:left-2 glass:rounded-(--r-panel)"
          >
            <div className="flex items-center justify-between">
              <Brand />
              <Button
                variant="ghost"
                size="icon"
                onClick={() => setMobileOpen(false)}
                aria-label="Close menu"
              >
                <X className="size-4" />
              </Button>
            </div>
            <div className="mt-7 flex min-h-0 flex-1 flex-col gap-6 overflow-y-auto [scrollbar-width:none]" onClick={() => setMobileOpen(false)}>
              <Nav />
              <LiveNow />
            </div>
            <Footer
              connected={connected}
              username={username}
              onLogout={() => logout.mutate()}
            />
          </aside>
        </div>
      )}

      {/* Content */}
      <div
        className={cn(
          'flex min-w-0 flex-1 flex-col lg:pl-[var(--sidebar-w)]',
          // With the floating menu button showing, the page starts level with it
          // and its first row moves over to make room (see --nav-inset).
          navHidden ? 'pt-(--top-buffer)' : 'max-lg:[--nav-inset:5.75rem] lg:pt-(--top-buffer)',
        )}
      >
        {!navHidden && (
          <MenuButton open={mobileOpen} onClick={() => setMobileOpen(true)} />
        )}
        <main
          id="main"
          className={cn(
            'w-full flex-1',
            theater
              ? 'px-0 py-0'
              : immersive
                ? 'px-3 py-2'
                : fullWidth
                  ? 'px-3 py-4 sm:px-4 lg:px-6'
                  : 'mx-auto max-w-7xl px-4 py-6 sm:px-6 lg:px-8 lg:py-8',
            !navHidden && 'max-lg:pt-(--nav-top)',
          )}
        >
          {children}
        </main>
      </div>
    </div>
  )
}

function Nav({ rail }: { rail?: boolean }) {
  return (
    <nav className="flex flex-col gap-1">
      {NAV.map(({ to, label, icon: Icon, end }) => (
        <NavLink
          key={to}
          to={to}
          end={end}
          title={rail ? label : undefined}
          className={({ isActive }) =>
            cn(
              'group relative flex items-center rounded-xl py-2.5 text-sm font-medium transition-colors',
              rail ? 'justify-center px-0' : 'gap-3 px-3',
              isActive
                ? cn(
                    'bg-twitch-600/15 text-white',
                    'glass:bg-linear-to-b glass:from-white/20 glass:to-white/8 glass:shadow-[inset_0_1px_0_rgb(255_255_255/0.22)]',
                  )
                : 'text-ink-300 hover:bg-ink-800 hover:text-ink-200',
            )
          }
        >
          <Icon className="size-[18px] shrink-0" aria-hidden />
          {rail ? (
            <>
              <span className="sr-only">{label}</span>
              {/* The label is still reachable on hover and on keyboard focus,
                  so a collapsed rail never becomes a guessing game. */}
              <span className="pointer-events-none absolute left-full z-50 ml-2 hidden whitespace-nowrap rounded-md border border-ink-700 bg-ink-800 px-2 py-1 text-xs text-ink-200 shadow-lg group-hover:block group-focus-visible:block">
                {label}
              </span>
            </>
          ) : (
            label
          )}
        </NavLink>
      ))}
    </nav>
  )
}

/**
 * Who is live right now, under the navigation: the shortest way into a stream
 * from anywhere in the app. Avatars alone on the rail.
 */
function LiveNow({ rail }: { rail?: boolean }) {
  const channels = useQuery({ queryKey: ['channels'], queryFn: api.channels, refetchInterval: 60_000 })
  const live = (channels.data ?? [])
    .filter((c) => c.is_live && c.enabled && c.live_enabled)
    .sort((a, b) => (b.live_viewers ?? 0) - (a.live_viewers ?? 0))
    .slice(0, 8)
  if (live.length === 0) return null

  return (
    <div className={cn('flex flex-col gap-0.5', rail && 'items-center gap-2')}>
      {rail ? (
        <div className="mb-1 h-px w-8 bg-ink-700" aria-hidden />
      ) : (
        <p className="mb-1.5 px-3 text-[11px] font-semibold tracking-wider text-ink-400 uppercase">Live now</p>
      )}
      {live.map((c) => (
        <NavLink
          key={c.id}
          to={`/watch/${c.twitch_login}`}
          title={rail ? `${c.display_name} · ${c.live_game ?? 'live'}` : undefined}
          className={({ isActive }) =>
            cn(
              'flex items-center rounded-xl transition-colors',
              rail ? 'p-0.5' : 'gap-3 px-3 py-1.5 hover:bg-ink-800',
              isActive && !rail && 'bg-ink-800',
            )
          }
        >
          <img
            src={`/api/channels/${c.id}/avatar`}
            alt={rail ? c.display_name : ''}
            loading="lazy"
            className="size-7 shrink-0 rounded-full bg-ink-700 ring-2 ring-[#d22c3c] ring-offset-2 ring-offset-ink-950 glass:ring-offset-transparent"
          />
          {!rail && (
            <>
              <span className="min-w-0 flex-1 leading-tight">
                <span className="block truncate text-[13px] font-semibold text-ink-200">{c.display_name}</span>
                <span className="block truncate text-xs text-ink-400">{c.live_game ?? 'Live'}</span>
              </span>
              <span className="text-xs text-ink-400 tabular-nums">{formatNumber(c.live_viewers)}</span>
            </>
          )}
        </NavLink>
      ))}
    </div>
  )
}

/**
 * The way into the navigation on small screens: the menu and app icons in one
 * bubble, floating over the page. A single button, so either icon opens it.
 */
function MenuButton({ open, onClick }: { open: boolean; onClick: () => void }) {
  const appIcon = useAppIcon()
  return (
    <button
      type="button"
      onClick={onClick}
      aria-label="Open menu"
      aria-haspopup="dialog"
      aria-expanded={open}
      className={cn(
        'panel-surface fixed top-(--nav-top) left-3 z-30 flex h-(--nav-h) w-21 items-center justify-center gap-2.5 rounded-(--r-card) text-ink-200 transition-transform select-none hover:text-white active:scale-95 sm:left-4 lg:hidden',
        'simple:shadow-lg simple:shadow-black/40',
        // A dark tint under the glass keeps the icon readable over bright pictures.
        'glass:rounded-full glass:bg-[linear-gradient(180deg,rgb(255_255_255/0.14),rgb(255_255_255/0.05)),linear-gradient(rgb(12_10_22/0.5),rgb(12_10_22/0.5))]',
      )}
    >
      <Menu className="size-5 shrink-0" aria-hidden />
      <img src={appIconFiles(appIcon).tile} alt="" className="size-7 shrink-0 rounded-[22.5%]" />
    </button>
  )
}

function Brand({ rail }: { rail?: boolean }) {
  const appIcon = useAppIcon()
  return (
    <div className={cn('flex items-center gap-2.5', rail && 'justify-center')}>
      <img
        src={appIconFiles(appIcon).tile}
        alt="FlinchTV"
        className="size-9 shrink-0 rounded-[22.5%] shadow-md shadow-black/30"
      />
      {!rail && (
        <div className="leading-tight">
          <p className="text-[15px] font-bold tracking-tight text-white">FlinchTV</p>
          <p className="text-xs text-ink-400">Twitch, ad-free</p>
        </div>
      )}
    </div>
  )
}

function Footer({
  connected,
  username,
  onLogout,
  onToggle,
  rail,
}: {
  connected: boolean
  username: string | null
  onLogout: () => void
  onToggle?: () => void
  rail?: boolean
}) {
  const connection = connected ? 'Live updates on' : 'Reconnecting…'
  return (
    <div
      className={cn(
        'mt-4 space-y-3 border-t border-ink-700/70 pt-4',
        rail && 'flex flex-col items-center gap-2 space-y-0',
      )}
    >
      <div
        className={cn('flex items-center gap-2 text-xs text-ink-400', !rail && 'px-1')}
        title={rail ? connection : undefined}
      >
        {connected ? (
          <Wifi className="size-3.5 text-emerald-400" aria-hidden />
        ) : (
          <WifiOff className="size-3.5 text-amber-400" aria-hidden />
        )}
        {rail ? <span className="sr-only">{connection}</span> : connection}
      </div>
      <div className={cn('flex items-center gap-2', rail ? 'flex-col' : 'justify-between')}>
        {!rail && (
          <span className="min-w-0 truncate px-1 text-xs text-ink-300">{username ?? 'admin'}</span>
        )}
        <div className={cn('flex items-center gap-1', rail && 'flex-col')}>
          {onToggle && (
            <Button
              variant="ghost"
              size="icon"
              onClick={onToggle}
              aria-label={rail ? 'Expand sidebar' : 'Collapse sidebar'}
              title={`${rail ? 'Expand' : 'Collapse'} sidebar ([)`}
              className="hidden lg:inline-flex"
            >
              {rail ? <PanelLeftOpen className="size-4" /> : <PanelLeftClose className="size-4" />}
            </Button>
          )}
          <Button
            variant="ghost"
            size="icon"
            onClick={onLogout}
            aria-label="Sign out"
            title={rail ? `Sign out (${username ?? 'admin'})` : 'Sign out'}
          >
            <LogOut className="size-4" />
          </Button>
        </div>
      </div>
    </div>
  )
}

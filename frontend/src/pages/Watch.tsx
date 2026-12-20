import { useCallback, useEffect, useRef, useState, type CSSProperties } from 'react'
import { Link, useParams } from 'react-router-dom'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { ArrowLeft, Bell, BellOff, ExternalLink, MessageSquare, MessageSquareOff, Radio, Tv, Users } from 'lucide-react'
import { api } from '@/lib/api'
import { previewImage } from '@/lib/images'
import type { Channel } from '@/lib/types'
import { ChatPanel, FloatingChat, TwitchChatEmbed, useChat } from '@/components/Chat'
import { LivePlayer } from '@/components/LivePlayer'
import {
  Badge,
  Card,
  EmptyState,
  LiveBadge,
  PageHeader,
  PlayOverlay,
  QueryError,
  Skeleton,
  SkeletonCards,
} from '@/components/ui'
import { PREF, readEnumPref, readPref, writePref } from '@/lib/prefs'
import { useUiState } from '@/lib/uiState'
import { useMediaQuery } from '@/lib/useMediaQuery'
import { cn, formatCompact, formatNumber, formatUptime } from '@/lib/utils'

// Wide enough for chat to read comfortably, narrow enough to leave the
// player the majority of a laptop screen.
const CHAT_MIN_WIDTH = 260
const CHAT_MAX_WIDTH = 520
const CHAT_DEFAULT_WIDTH = 340

// A touch screen held sideways: an iPad, or a phone in landscape. Width is what
// runs out there. With the sidebar, the page padding and chat beside it, an
// iPad 1180px wide was left with a 536px player. So the app's navigation steps
// aside (see `immersive`), chat sits beside the player even below `lg`, and
// chat starts narrower, because every pixel it gives back goes to the player.
const COMPACT_QUERY = '(orientation: landscape) and (pointer: coarse) and (min-width: 640px)'
const CHAT_COMPACT_WIDTH = 300

// Tailwind's `lg`: from here up, chat is beside the player on any screen.
const WIDE_QUERY = '(min-width: 64rem)'

export default function Watch() {
  const { login } = useParams()
  return login ? <WatchChannel login={login.toLowerCase()} /> : <WatchIndex />
}

/* ------------------------------------------------------------ channel grid */
function WatchIndex() {
  const channels = useQuery({ queryKey: ['channels'], queryFn: api.channels, refetchInterval: 60_000 })

  if (channels.isLoading) {
    return (
      <div className="space-y-6">
        <PageHeader title="Watch" description="Loading channels…" />
        <SkeletonCards count={6} cardClassName="h-64" />
      </div>
    )
  }
  if (channels.error) {
    return (
      <div className="space-y-6">
        <PageHeader title="Watch" />
        <QueryError error={channels.error} title="Could not load channels" />
      </div>
    )
  }

  const rows = (channels.data ?? []).filter((c) => c.enabled && c.live_enabled)
  const live = rows.filter((c) => c.is_live)
  const offline = rows.filter((c) => !c.is_live)

  return (
    <div className="space-y-6">
      <PageHeader
        title="Watch"
        description={`${live.length} of ${rows.length} channels live · played right here, with ad breaks switched to a clean source`}
      />

      {live.length === 0 ? (
        <Card>
          <EmptyState
            icon={<Radio className="size-7" />}
            title="Nobody is live right now"
            description="Turn on go-live notifications in Settings and your phone will tell you when someone starts."
          />
        </Card>
      ) : (
        <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-3">
          {live.map((channel) => (
            <LiveTile key={channel.id} channel={channel} />
          ))}
        </div>
      )}

      {offline.length > 0 && (
        <div>
          <h2 className="mb-3 text-sm font-medium text-ink-300">Offline</h2>
          <div className="grid gap-2 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-4">
            {offline.map((channel) => (
              <Link
                key={channel.id}
                to={`/watch/${channel.twitch_login}`}
                className="card-surface flex items-center gap-3 px-3 py-2.5 hover:border-ink-600"
              >
                <img
                  src={`/api/channels/${channel.id}/avatar`}
                  alt=""
                  className="size-8 rounded-full bg-ink-700 opacity-70"
                  loading="lazy"
                />
                <span className="truncate text-sm text-ink-300">{channel.display_name}</span>
              </Link>
            ))}
          </div>
        </div>
      )}
    </div>
  )
}

function LiveTile({ channel }: { channel: Channel }) {
  return (
    <Link
      to={`/watch/${channel.twitch_login}`}
      className="group card-surface overflow-hidden transition-colors hover:border-twitch-500/60"
    >
      <div className="relative">
        <img
          {...previewImage(
            `/api/channels/${channel.id}/thumbnail`,
            '(min-width: 1280px) 33vw, (min-width: 640px) 50vw, 100vw',
          )}
          alt=""
          className="aspect-video w-full bg-ink-800 object-cover"
          loading="lazy"
          decoding="async"
        />
        <PlayOverlay />
      </div>
      <div className="space-y-1.5 p-3.5">
        <div className="flex items-center gap-2">
          <img src={`/api/channels/${channel.id}/avatar`} alt="" className="size-6 rounded-full bg-ink-700" />
          <span className="min-w-0 flex-1 truncate text-sm font-medium text-white">{channel.display_name}</span>
          <LiveBadge />
        </div>
        <p className="line-clamp-2 text-xs text-ink-300">{channel.live_title ?? 'Untitled stream'}</p>
        <div className="flex items-center gap-3 text-xs text-ink-400">
          {channel.live_game && <span className="truncate">{channel.live_game}</span>}
          <span className="flex items-center gap-1">
            <Users className="size-3" aria-hidden />
            {formatNumber(channel.live_viewers)}
          </span>
        </div>
      </div>
    </Link>
  )
}

/* ---------------------------------------------------------- single channel */
function WatchChannel({ login }: { login: string }) {
  const queryClient = useQueryClient()
  const { theater, setTheater, setImmersive } = useUiState()
  const compact = useMediaQuery(COMPACT_QUERY)
  const wide = useMediaQuery(WIDE_QUERY)
  const beside = compact || wide
  const [chat, setChat] = useState<'on' | 'off'>(() => readEnumPref(PREF.chat, 'on', ['on', 'off']))
  const [chatSource, setChatSource] = useState<'native' | 'twitch'>(() =>
    readEnumPref(PREF.chatSource, 'native', ['native', 'twitch']),
  )
  // Null until the viewer drags it, so the default can follow the layout.
  const [chatWidthPref, setChatWidthPref] = useState<number | null>(() => {
    const stored = readPref<number | null>(PREF.chatWidth, null)
    return stored === null ? null : clampChatWidth(stored)
  })
  const defaultChatWidth = compact ? CHAT_COMPACT_WIDTH : CHAT_DEFAULT_WIDTH
  const chatWidth = chatWidthPref ?? defaultChatWidth

  // Theater mode belongs to the player, not the route: leaving the page must
  // give the sidebar and the page chrome back.
  useEffect(() => () => setTheater(false), [setTheater])
  useEffect(() => {
    setImmersive(compact)
    return () => setImmersive(false)
  }, [compact, setImmersive])

  const info = useQuery({
    queryKey: ['watch', login],
    queryFn: () => api.watchInfo(login),
    // Offline channels are re-checked often so playback starts on its own when
    // they go live (SSE also invalidates this on `channel.live`).
    refetchInterval: (query) => (query.state.data?.is_live ? 60_000 : 20_000),
  })
  const channels = useQuery({ queryKey: ['channels'], queryFn: api.channels, refetchInterval: 60_000 })
  const chatFeed = useChat(login, info.data !== undefined)
  const displayName = info.data?.display_name ?? login

  // Stable while chat stays as it is, so the player is not redrawn with the page.
  const toggleChat = useCallback(() => {
    const next = chat === 'on' ? 'off' : 'on'
    setChat(next)
    writePref(PREF.chat, next)
  }, [chat])
  const pickChatSource = useCallback((source: 'native' | 'twitch') => {
    setChatSource(source)
    writePref(PREF.chatSource, source)
  }, [])
  // Always our own in full screen: Twitch's page cannot be laid over a picture.
  const renderChat = useCallback(
    (mode: 'float' | 'panel') =>
      mode === 'float' ? (
        <FloatingChat chat={chatFeed} />
      ) : (
        <ChatPanel
          chat={chatFeed}
          channelName={displayName}
          className="w-[min(21.25rem,40vw)] shrink-0 border-l border-white/10 bg-[#100e1a]"
        />
      ),
    [chatFeed, displayName],
  )
  const dragChatWidth = useCallback((width: number) => setChatWidthPref(clampChatWidth(width)), [])
  const commitChatWidth = useCallback((width: number) => writePref(PREF.chatWidth, clampChatWidth(width)), [])
  // Relative, and applied to the latest width rather than the one this handler
  // closed over: a held arrow key fires faster than React re-renders, and every
  // press after the first would otherwise recompute from the same stale value.
  const nudgeChatWidth = useCallback(
    (delta: number) => {
      setChatWidthPref((current) => {
        const clamped = clampChatWidth((current ?? defaultChatWidth) + delta)
        writePref(PREF.chatWidth, clamped)
        return clamped
      })
    },
    [defaultChatWidth],
  )
  // Go-live alerts for this channel: the same switch as the bell on Channels.
  const tracked = channels.data?.find((c) => c.twitch_login === login)
  const toggleAlerts = useMutation({
    mutationFn: () => api.updateChannel(tracked!.id, { notify_enabled: !tracked!.notify_enabled }),
    onSuccess: () => void queryClient.invalidateQueries({ queryKey: ['channels'] }),
  })
  const onOffline = useCallback(() => {
    void queryClient.invalidateQueries({ queryKey: ['watch', login] })
  }, [queryClient, login])

  if (info.isLoading) {
    return (
      <div className="space-y-4">
        <Skeleton className="ml-(--nav-inset) h-(--nav-h) w-44 sm:w-64" />
        <Skeleton className="aspect-video w-full rounded-xl" />
      </div>
    )
  }
  if (info.error || !info.data) {
    return (
      <div className="space-y-6">
        <PageHeader title={login} />
        <QueryError error={info.error} title="Could not load this channel" />
      </div>
    )
  }

  const channel = info.data
  const others = (channels.data ?? []).filter(
    (c) => c.is_live && c.enabled && c.live_enabled && c.twitch_login !== login,
  )
  // Chat is as tall as the window and the player is not, so beside chat these go
  // straight under the player, where there is room. Stacked, they go last.
  const alsoLive = others.length > 0 && !theater && <AlsoLive channels={others} wrap={beside} />
  const chatClass = cn(
    'panel-surface rounded-(--r-card)',
    compact ? 'h-[calc(100dvh-var(--chrome-h))]' : 'h-[60vh] lg:h-[calc(100dvh-var(--chrome-h))]',
  )

  // The height that is not the player's: page padding, this page's header and
  // the gaps. The player is never taller than what is left, so on a screen that
  // is wide for its height the width it cannot use goes to chat instead.
  const chromeHeight = compact ? (theater ? '1rem' : '4rem') : theater ? '4rem' : '7rem'
  const layoutVars = {
    '--chat-w': `${chatWidth}px`,
    '--chrome-h': `calc(${chromeHeight} + var(--top-buffer))`,
    '--video-max': 'calc((100dvh - var(--chrome-h)) * 16 / 9)',
  } as CSSProperties

  return (
    <div className={cn('space-y-4', (theater || compact) && 'space-y-2')} style={layoutVars}>
      {/* Glass: the stream's own colours, blurred, light the page around it. */}
      {channel.is_live && (
        <img
          src={channel.thumbnail_url}
          alt=""
          aria-hidden
          className="pointer-events-none fixed inset-0 -z-10 hidden size-full scale-110 object-cover opacity-35 blur-3xl saturate-150 glass:block"
        />
      )}
      {/* On a phone, two rows: the controls beside the floating menu button, and
          who is streaming underneath. */}
      <div
        className={cn(
          'flex items-center gap-3 max-sm:grid max-sm:grid-cols-[auto_minmax(0,1fr)_auto]',
          theater && 'hidden',
        )}
      >
        <Link
          to="/watch"
          className="ml-(--nav-inset) grid size-9 place-items-center max-sm:col-span-2 max-sm:my-1 rounded-(--r-control) text-ink-300 hover:bg-ink-800 hover:text-white"
          aria-label="All channels"
        >
          <ArrowLeft className="size-4" />
        </Link>
        <img
          src={channel.avatar_url}
          alt=""
          className={cn(
            'size-10 rounded-full bg-ink-700 max-sm:order-1',
            channel.is_live && 'ring-2 ring-[#d22c3c] ring-offset-2 ring-offset-ink-950 glass:ring-offset-transparent',
          )}
        />
        <div className="min-w-0 flex-1 max-sm:order-1 max-sm:col-span-2">
          <div className="flex items-center gap-2">
            <h1 className="truncate text-lg font-bold tracking-tight text-white">{channel.display_name}</h1>
            {channel.is_live ? <LiveBadge /> : <Badge>Offline</Badge>}
          </div>
          {channel.is_live && (
            <p className="flex flex-wrap items-center gap-x-3 text-xs text-ink-400">
              {channel.game && <span>{channel.game}</span>}
              <span className="flex items-center gap-1">
                <Users className="size-3" aria-hidden />
                {formatNumber(channel.viewers)}
              </span>
              <span>{formatUptime(channel.started_at)}</span>
            </p>
          )}
        </div>
        <div className="flex items-center gap-1.5">
          {tracked && (
            <button
              type="button"
              aria-pressed={tracked.notify_enabled}
              onClick={() => toggleAlerts.mutate()}
              disabled={toggleAlerts.isPending}
              title={tracked.notify_enabled ? 'Go-live alerts are on for this channel' : 'Go-live alerts are off for this channel'}
              className={WATCH_ACTION}
            >
              {tracked.notify_enabled ? <Bell className="size-4" /> : <BellOff className="size-4" />}
              <span className="hidden md:inline">{tracked.notify_enabled ? 'Alerts on' : 'Alerts off'}</span>
            </button>
          )}
          <a
            href={`https://www.twitch.tv/${encodeURIComponent(login)}`}
            target="_blank"
            rel="noreferrer"
            className={WATCH_ACTION}
          >
            <ExternalLink className="size-4" />
            <span className="hidden md:inline">Twitch</span>
          </a>
          <button type="button" onClick={toggleChat} className={WATCH_ACTION}>
            {chat === 'on' ? <MessageSquareOff className="size-4" /> : <MessageSquare className="size-4" />}
            <span className="hidden sm:inline">{chat === 'on' ? 'Hide chat' : 'Show chat'}</span>
          </button>
        </div>
      </div>

      <div
        className={cn(
          'grid',
          compact ? 'gap-3' : 'gap-4',
          chat === 'on' &&
            (compact
              ? 'grid-cols-[minmax(0,var(--video-max))_minmax(var(--chat-w),1fr)]'
              : 'lg:grid-cols-[minmax(0,var(--video-max))_minmax(var(--chat-w),1fr)]'),
        )}
      >
        <div className={cn('min-w-0 space-y-3', compact && 'mx-auto w-full max-w-[var(--video-max)]')}>
          {!channel.playable ? (
            <OfflinePanel channel={channel} message="Live playback is disabled for this channel in Channels." />
          ) : channel.is_live ? (
            <LivePlayer
              key={login}
              login={login}
              title={channel.display_name}
              poster={channel.thumbnail_url}
              onOffline={onOffline}
              chatOpen={chat === 'on'}
              onToggleChat={toggleChat}
              renderChat={renderChat}
            />
          ) : (
            <OfflinePanel
              channel={channel}
              message="Offline. Playback starts here automatically when the stream goes live."
            />
          )}
          {channel.is_live && channel.title && <p className="text-sm text-ink-200">{channel.title}</p>}
          {beside && alsoLive}
        </div>

        {chat === 'on' && (
          <div
            className={cn(
              // Or one long line in chat makes a phone's whole page as wide as it.
              'relative min-w-0',
              compact
                ? 'sticky top-[calc(0.5rem+var(--top-buffer))] self-start'
                : 'lg:sticky lg:top-[calc(1.5rem+var(--top-buffer))] lg:self-start',
            )}
          >
            <ChatResizer
              width={chatWidth}
              onChange={dragChatWidth}
              onCommit={commitChatWidth}
              onNudge={nudgeChatWidth}
              beside={compact}
            />
            {chatSource === 'native' ? (
              <ChatPanel
                key={login}
                chat={chatFeed}
                channelName={channel.display_name}
                onUseTwitch={() => pickChatSource('twitch')}
                className={chatClass}
              />
            ) : (
              <TwitchChatEmbed
                key={login}
                login={login}
                channelName={channel.display_name}
                onUseNative={() => pickChatSource('native')}
                className={chatClass}
              />
            )}
          </div>
        )}
      </div>

      {!beside && alsoLive}
    </div>
  )
}

/** The other streams to switch to: in rows that fill the space, or one to swipe. */
function AlsoLive({ channels, wrap }: { channels: Channel[]; wrap: boolean }) {
  return (
    <section aria-label="Also live" className={cn(wrap && 'pt-2')}>
      <h2 className="mb-2.5 text-sm font-semibold text-ink-200">Also live</h2>
      <div
        className={cn(
          'gap-3',
          wrap ? 'grid grid-cols-[repeat(auto-fill,minmax(13rem,1fr))]' : 'flex overflow-x-auto pb-2',
        )}
      >
        {channels.map((channel) => (
          <AlsoLiveCard key={channel.id} channel={channel} className={wrap ? 'min-w-0' : 'w-56 shrink-0'} />
        ))}
      </div>
    </section>
  )
}

/** All on the picture, so a card takes no more room than the stream's preview. */
function AlsoLiveCard({ channel, className }: { channel: Channel; className?: string }) {
  return (
    <Link
      to={`/watch/${channel.twitch_login}`}
      title={channel.live_title ?? undefined}
      className={cn(
        'group card-surface relative block overflow-hidden transition-colors hover:border-twitch-500/60',
        className,
      )}
    >
      <img
        {...previewImage(`/api/channels/${channel.id}/thumbnail`, '300px')}
        alt=""
        className="aspect-video w-full bg-ink-800 object-cover"
        loading="lazy"
        decoding="async"
      />
      <span className="absolute inset-x-0 top-1/3 bottom-0 bg-linear-to-t from-[#06040e]/90 to-transparent" aria-hidden />
      <PlayOverlay />
      {channel.live_viewers !== null && (
        <span className="absolute top-2 left-2 flex items-center gap-1.5 rounded-full bg-black/70 px-2 py-0.5 text-[11px] font-semibold text-white tabular-nums">
          <span className="size-1.5 rounded-full bg-[#ff4656]" aria-hidden />
          {formatCompact(channel.live_viewers)}
          <span className="sr-only">viewers</span>
        </span>
      )}
      {channel.live_game && (
        <CategoryArt key={channel.live_game} channelId={channel.id} name={channel.live_game} />
      )}
      <span className="absolute inset-x-2.5 bottom-2.5 flex items-center gap-2.5">
        <img
          src={`/api/channels/${channel.id}/avatar`}
          alt=""
          className="size-8 shrink-0 rounded-full bg-ink-700 object-cover ring-2 ring-[#d22c3c]"
          loading="lazy"
          decoding="async"
        />
        <span className="min-w-0 flex-1 [text-shadow:0_1px_3px_rgb(0_0_0/0.8)]">
          <span className="block truncate text-[13px] leading-[1.125rem] font-semibold text-white">
            {channel.display_name}
          </span>
          {channel.live_game && (
            <span className="block truncate text-xs leading-4 text-white/85">{channel.live_game}</span>
          )}
        </span>
      </span>
    </Link>
  )
}

/** The category's box art in the card's corner. Nothing for one that has none: its name is there too. */
function CategoryArt({ channelId, name }: { channelId: number; name: string }) {
  const [missing, setMissing] = useState(false)
  if (missing) return null
  return (
    <img
      src={`/api/channels/${channelId}/category?name=${encodeURIComponent(name)}`}
      alt=""
      onError={() => setMissing(true)}
      className="absolute top-2 right-2 h-9 w-[27px] rounded-[5px] object-cover shadow-[0_2px_10px_rgb(0_0_0/0.7)] ring-[1.5px] ring-white/70"
      loading="lazy"
      decoding="async"
    />
  )
}

function OfflinePanel({
  channel,
  message,
}: {
  channel: { avatar_url: string; display_name: string }
  message: string
}) {
  return (
    <div className="card-surface grid aspect-video w-full place-items-center p-6 text-center">
      <div className="space-y-3">
        <img src={channel.avatar_url} alt="" className="mx-auto size-16 rounded-full bg-ink-700 opacity-80" />
        <p className="text-sm text-ink-300">{message}</p>
        <Link to="/watch" className="inline-flex items-center gap-1.5 text-xs text-twitch-400 hover:underline">
          <Tv className="size-3.5" /> Browse live channels
        </Link>
      </div>
    </div>
  )
}


const WATCH_ACTION = cn(
  'inline-flex h-9 items-center gap-1.5 rounded-(--r-control) px-3 text-xs font-medium text-ink-300 transition-colors hover:bg-ink-800 hover:text-white disabled:opacity-60',
  'glass:border glass:border-white/12 glass:bg-white/6 glass:shadow-[inset_0_1px_0_rgb(255_255_255/0.14)] glass:hover:bg-white/12',
)

function clampChatWidth(width: number): number {
  if (!Number.isFinite(width)) return CHAT_DEFAULT_WIDTH
  return Math.min(CHAT_MAX_WIDTH, Math.max(CHAT_MIN_WIDTH, Math.round(width)))
}

/**
 * Drag handle on the chat panel's left edge.
 *
 * Keyboard accessible as well as draggable: chat width is a real preference,
 * and a mouse-only control would put it out of reach for anyone who does not
 * use one. Rendered only where the two columns exist at all: at `lg`, or
 * `beside` the player on a touch screen in landscape.
 */
function ChatResizer({
  width,
  onChange,
  onCommit,
  onNudge,
  beside,
}: {
  width: number
  /** While dragging. */
  onChange: (width: number) => void
  /** Once, where the drag ended: the width to remember. */
  onCommit: (width: number) => void
  onNudge: (delta: number) => void
  beside: boolean
}) {
  const dragging = useRef(false)
  const draggedTo = useRef<number | null>(null)

  useEffect(() => {
    const onMove = (event: PointerEvent) => {
      if (!dragging.current) return
      // The panel is anchored to the right edge, so its width is whatever is
      // left between the pointer and that edge.
      draggedTo.current = window.innerWidth - event.clientX
      onChange(draggedTo.current)
    }
    const onUp = () => {
      if (draggedTo.current !== null) onCommit(draggedTo.current)
      draggedTo.current = null
      dragging.current = false
      document.body.style.userSelect = ''
    }
    window.addEventListener('pointermove', onMove)
    window.addEventListener('pointerup', onUp)
    return () => {
      window.removeEventListener('pointermove', onMove)
      window.removeEventListener('pointerup', onUp)
    }
  }, [onChange, onCommit])

  return (
    <div
      role="separator"
      aria-orientation="vertical"
      aria-label="Resize chat"
      aria-valuenow={width}
      aria-valuemin={CHAT_MIN_WIDTH}
      aria-valuemax={CHAT_MAX_WIDTH}
      tabIndex={0}
      onPointerDown={(event) => {
        event.preventDefault()
        dragging.current = true
        document.body.style.userSelect = 'none'
      }}
      onKeyDown={(event) => {
        if (event.key === 'ArrowLeft') onNudge(24)
        else if (event.key === 'ArrowRight') onNudge(-24)
        else return
        event.preventDefault()
      }}
      className={cn(
        'absolute -left-3 top-0 z-10 h-full w-3 cursor-col-resize touch-none items-center justify-center',
        beside ? 'flex' : 'hidden lg:flex',
      )}
    >
      <span className="h-10 w-1 rounded-full bg-ink-700 transition-colors hover:bg-twitch-500" />
    </div>
  )
}

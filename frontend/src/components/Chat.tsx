import {
  createContext,
  memo,
  useCallback,
  useContext,
  useEffect,
  useLayoutEffect,
  useMemo,
  useRef,
  useState,
  useSyncExternalStore,
  type ReactNode,
} from 'react'
import { useQuery } from '@tanstack/react-query'
import {
  ArrowDown,
  Gem,
  Gift,
  Info,
  Megaphone,
  Mic,
  Reply,
  Shield,
  SlidersHorizontal,
  Star,
  Users,
  type LucideIcon,
} from 'lucide-react'
import { ChatComposer, DisconnectChat, useChatAccount, type ReplyTarget } from '@/components/ChatComposer'
import { Input, Toggle } from '@/components/ui'
import { api } from '@/lib/api'
import { emotePicture, loadServiceEmotes } from '@/lib/emotes'
import { PREF, readPref, writePref } from '@/lib/prefs'
import {
  BURST_MIN_PEOPLE,
  ChatFeed,
  isCrew,
  nameColor,
  type ChatBurst,
  type ChatEvent,
  type ChatItem,
  type ChatLane,
  type ChatMessage,
  type RoomState,
} from '@/lib/twitchChat'
import type { ChatBadges } from '@/lib/types'
import { useMediaQuery } from '@/lib/useMediaQuery'
import { cn, formatNumber } from '@/lib/utils'

/* ------------------------------------------------------------ shared state */

/** One channel's chat and how this device likes it, for the panel and the overlay. */
export interface Chat {
  feed: ChatFeed
  badges: ChatBadges | undefined
  /** The viewer's Twitch name, so messages to them stand out. May be empty. */
  viewer: string
  setViewer: (name: string) => void
  foldEmotes: boolean
  setFoldEmotes: (value: boolean) => void
  /** Whether 7TV, BTTV and FFZ emotes are drawn. */
  serviceEmotes: boolean
  setServiceEmotes: (value: boolean) => void
}

export function useChat(login: string, enabled: boolean): Chat {
  const feed = useMemo(() => new ChatFeed(login, loadServiceEmotes), [login])
  const [viewer, setViewerState] = useState(() => readPref(PREF.chatName, ''))
  const [foldEmotes, setFoldState] = useState(() => readPref(PREF.chatFold, true))
  const [serviceEmotes, setServiceState] = useState(() => readPref(PREF.chatEmotes, true))
  // Pictures only: without them chat falls back to icons for the roles that matter.
  const badges = useQuery({
    queryKey: ['chat-badges', login],
    queryFn: () => api.chatBadges(login),
    staleTime: 60 * 60_000,
    retry: 1,
    enabled,
  })

  useEffect(() => feed.setViewer(viewer), [feed, viewer])
  useEffect(() => feed.setFolding(foldEmotes), [feed, foldEmotes])
  useEffect(() => feed.setServiceEmotes(serviceEmotes), [feed, serviceEmotes])

  const setViewer = useCallback((value: string) => {
    const name = value.trim().replace(/^@/, '')
    setViewerState(name)
    writePref(PREF.chatName, name)
  }, [])
  const setFoldEmotes = useCallback((value: boolean) => {
    setFoldState(value)
    writePref(PREF.chatFold, value)
  }, [])
  const setServiceEmotes = useCallback((value: boolean) => {
    setServiceState(value)
    writePref(PREF.chatEmotes, value)
  }, [])

  return useMemo(
    () => ({
      feed,
      badges: badges.data,
      viewer,
      setViewer,
      foldEmotes,
      setFoldEmotes,
      serviceEmotes,
      setServiceEmotes,
    }),
    [feed, badges.data, viewer, setViewer, foldEmotes, setFoldEmotes, serviceEmotes, setServiceEmotes],
  )
}

/* ------------------------------------------------------------ message parts */

const STILL_QUERY = '(prefers-reduced-motion: reduce)'

const EMOTE_SIZE = '-my-1 inline-block h-7 w-auto min-w-7 max-w-full align-middle object-contain'

function Emote({
  id,
  name,
  over,
  className,
}: {
  id: string
  name: string
  /** Emotes made to be worn by the one before them: a hat, rain, a frame. */
  over?: { id: string; name: string }[]
  className?: string
}) {
  const still = useMediaQuery(STILL_QUERY)
  const picture = (
    <img
      {...emotePicture(id, still)}
      alt={name}
      title={over ? undefined : name}
      className={cn(EMOTE_SIZE, className)}
      decoding="async"
    />
  )
  if (!over) return picture
  return (
    <span className="relative inline-block" title={[name, ...over.map((emote) => emote.name)].join(' ')}>
      {picture}
      {over.map((emote, i) => (
        <img
          key={i}
          {...emotePicture(emote.id, still)}
          alt={emote.name}
          className="absolute top-1/2 left-1/2 h-7 w-auto max-w-none -translate-1/2"
          decoding="async"
        />
      ))}
    </span>
  )
}

const BADGE_ICONS: Record<string, { icon: LucideIcon; label: string; className: string }> = {
  broadcaster: { icon: Mic, label: 'Broadcaster', className: 'text-[#ff9aa5]' },
  moderator: { icon: Shield, label: 'Moderator', className: 'fill-current text-[#7be0b0]' },
  lead_moderator: { icon: Shield, label: 'Lead moderator', className: 'fill-current text-[#7be0b0]' },
  vip: { icon: Gem, label: 'VIP', className: 'text-[#f7a8d2]' },
}

function UserBadges({ badges, images }: { badges: string[]; images: ChatBadges | undefined }) {
  return badges.map((badge) => {
    const image = images?.[badge]
    if (image) {
      return (
        <img
          key={badge}
          src={image.url}
          alt={image.title}
          title={image.title}
          className="mr-1 inline-block size-4.5 rounded-[3px] align-[-4px]"
        />
      )
    }
    const known = BADGE_ICONS[badge.split('/')[0]]
    if (!known) return null
    return (
      <known.icon
        key={badge}
        role="img"
        aria-label={known.label}
        className={cn('mr-1 inline-block size-3.5 align-[-2px]', known.className)}
      />
    )
  })
}

function Body({ message }: { message: ChatMessage }) {
  if (message.deleted) return <span className="text-ink-400 italic">Message removed</span>
  return (
    <>
      {message.bits > 0 && (
        <span className="mr-1.5 rounded-full bg-twitch-600/35 px-2 py-0.5 text-xs font-semibold text-white">
          {formatNumber(message.bits)} bits
        </span>
      )}
      {message.segments.map((part, i) => {
        switch (part.type) {
          case 'emote':
            return <Emote key={i} id={part.id} name={part.name} over={part.over} />
          case 'link':
            return (
              <a
                key={i}
                href={part.href}
                target="_blank"
                rel="noopener noreferrer nofollow"
                className="text-twitch-400 underline underline-offset-2 hover:text-white"
              >
                {part.text}
              </a>
            )
          case 'mention':
            return (
              <span key={i} className={cn('font-semibold', part.me && 'text-white')}>
                {part.text}
              </span>
            )
          default:
            return part.text
        }
      })}
    </>
  )
}

function NameAndBody({ message, badges }: { message: ChatMessage; badges: ChatBadges | undefined }) {
  const color = nameColor(message.color, message.login)
  return (
    <>
      <UserBadges badges={message.badges} images={badges} />
      <span className="mr-1.5 font-semibold" style={{ color }}>
        {message.name}
      </span>
      <span style={message.action && !message.deleted ? { color } : undefined}>
        <Body message={message} />
      </span>
    </>
  )
}

/** Starts an answer to a message. Null where this device cannot send any. */
const ReplyContext = createContext<((target: ReplyTarget) => void) | null>(null)

function plainText(message: ChatMessage): string {
  return message.segments
    .map((part) => (part.type === 'emote' ? [part.name, ...(part.over ?? []).map((e) => e.name)].join(' ') : part.text))
    .join('')
}

const MessageRow = memo(function MessageRow({
  message,
  badges,
}: {
  message: ChatMessage
  badges: ChatBadges | undefined
}) {
  const onReply = useContext(ReplyContext)
  const canReply = onReply !== null && !message.deleted
  // A finger cannot hover: it taps the message to be offered the button.
  const [tapped, setTapped] = useState(false)
  return (
    <div
      onPointerUp={(event) => {
        if (event.pointerType === 'touch' && !(event.target as HTMLElement).closest('a, button')) {
          setTapped((on) => !on)
        }
      }}
      className={cn(
        'group relative text-sm leading-[1.35rem] text-white/90 [overflow-wrap:anywhere]',
        message.mentionsMe && '-mx-2 rounded-xl bg-twitch-500/20 px-2 py-1.5',
      )}
    >
      {canReply && (
        <button
          type="button"
          aria-label={`Reply to ${message.name}`}
          title="Reply"
          onClick={() => {
            setTapped(false)
            onReply({ id: message.id, name: message.name, text: plainText(message) })
          }}
          className={cn(
            'absolute -top-1.5 right-0 z-10 size-8 place-items-center rounded-full bg-[#2b2340] text-white shadow-[0_4px_14px_rgb(0_0_0/0.5)] hover:bg-twitch-600',
            tapped ? 'grid' : 'hidden group-hover:grid',
          )}
        >
          <Reply className="size-4" aria-hidden />
        </button>
      )}
      {message.replyTo && !message.deleted && (
        <p className="flex items-center gap-1.5 text-xs leading-4 text-ink-400">
          <Reply className="size-3 shrink-0" aria-hidden />
          <span className="truncate">
            {message.replyTo.name}: {message.replyTo.text}
          </span>
        </p>
      )}
      <NameAndBody message={message} badges={badges} />
    </div>
  )
})

const EVENT_ICONS: Record<ChatEvent['type'], LucideIcon> = {
  sub: Star,
  gift: Gift,
  raid: Users,
  announcement: Megaphone,
  notice: Info,
}

const EventRow = memo(function EventRow({ event, badges }: { event: ChatEvent; badges: ChatBadges | undefined }) {
  const Icon = EVENT_ICONS[event.type]
  if (event.type === 'notice' && !event.message) {
    return <p className="text-xs leading-5 text-ink-400">{event.text}</p>
  }
  return (
    <div className="space-y-1 rounded-xl border border-twitch-500/30 bg-twitch-500/15 px-3 py-2 text-[13px] leading-[1.2rem] text-white/90 [overflow-wrap:anywhere]">
      <p className="flex gap-2 text-[#e5d6ff]">
        <Icon className="mt-0.5 size-4 shrink-0 text-twitch-400" aria-hidden />
        <span>{event.text}</span>
      </p>
      {event.message && (
        <div className="text-sm leading-[1.35rem]">
          <NameAndBody message={event.message} badges={badges} />
        </div>
      )}
    </div>
  )
})

const BURST_EMOTES_SHOWN = 4

function BurstChips({ burst, large = false }: { burst: ChatBurst; large?: boolean }) {
  // What went along with the shared emote only counts once others sent it too.
  const shown = burst.emotes.filter((emote, i) => i === 0 || emote.count > 1).slice(0, BURST_EMOTES_SHOWN)
  return shown.map((emote) => (
    <span
      key={emote.id}
      className={cn(
        'inline-flex items-center rounded-full font-semibold text-white tabular-nums',
        large ? 'h-10 gap-2 bg-[#0a0814]/70 pr-3.5 pl-2.5 text-base' : 'h-8 gap-1.5 bg-white/9 pr-3 pl-2 text-[13px]',
      )}
    >
      <Emote id={emote.id} name={emote.name} className={cn('my-0', large ? 'h-7' : 'h-5 min-w-5')} />×{emote.count}
    </span>
  ))
}

const BurstRow = memo(function BurstRow({ burst, badges }: { burst: ChatBurst; badges: ChatBadges | undefined }) {
  if (burst.people.length < BURST_MIN_PEOPLE) {
    return burst.first.map((message) => <MessageRow key={message.id} message={message} badges={badges} />)
  }
  return (
    <div className="flex flex-wrap items-center gap-1.5 text-xs text-ink-400">
      <BurstChips burst={burst} />
      <span className="ml-0.5">from {formatNumber(burst.people.length)} people</span>
    </div>
  )
})

function Row({ item, badges }: { item: ChatItem; badges: ChatBadges | undefined }) {
  if (item.kind === 'message') return <MessageRow message={item} badges={badges} />
  if (item.kind === 'event') return <EventRow event={item} badges={badges} />
  return <BurstRow burst={item} badges={badges} />
}

/* ------------------------------------------------------------------- panel */

const LANES: { id: ChatLane; label: string }[] = [
  { id: 'all', label: 'Everyone' },
  { id: 'crew', label: 'Mods & VIPs' },
  { id: 'mentions', label: 'Mentions' },
]

export function ChatPanel({
  chat,
  channelName,
  onUseTwitch,
  className,
}: {
  chat: Chat
  channelName: string
  /** Switches to Twitch's own chat. Left out where that would not fit. */
  onUseTwitch?: () => void
  className?: string
}) {
  const { feed, badges, viewer } = chat
  const snapshot = useSyncExternalStore(feed.subscribe, feed.getSnapshot)
  const [lane, setLane] = useState<ChatLane>('all')
  const [options, setOptions] = useState(false)
  const items = snapshot.lanes[lane]
  const account = useChatAccount()
  const [reply, setReply] = useState<ReplyTarget | null>(null)

  return (
    <aside
      aria-label="Chat"
      // The player's shortcuts leave keys pressed in here alone.
      data-chat
      className={cn('flex min-h-0 flex-col overflow-hidden', className)}
    >
      <div className="flex items-center gap-1.5 p-3 pb-2">
        <div
          role="group"
          aria-label="Which messages to show"
          className="flex min-w-0 flex-1 gap-0.5 rounded-(--r-control) bg-black/25 p-0.5"
        >
          {LANES.map(({ id, label }) => (
            <button
              key={id}
              type="button"
              aria-pressed={lane === id}
              onClick={() => setLane(id)}
              className={cn(
                'h-8 min-w-0 flex-auto truncate rounded-(--r-control) px-1.5 text-xs font-semibold transition-colors',
                lane === id ? 'bg-white/18 text-white' : 'text-ink-300 hover:text-white',
              )}
            >
              {label}
            </button>
          ))}
        </div>
        <button
          type="button"
          aria-label="Chat options"
          title="Chat options"
          aria-expanded={options}
          onClick={() => setOptions((open) => !open)}
          className={cn(
            'grid size-9 shrink-0 place-items-center rounded-(--r-control) transition-colors hover:bg-white/10 hover:text-white',
            options ? 'bg-white/18 text-white' : 'text-ink-300',
          )}
        >
          <SlidersHorizontal className="size-4" />
        </button>
      </div>

      {options && (
        <div className="space-y-2 border-b border-white/10 px-4 pt-1 pb-3">
          <Toggle
            checked={chat.foldEmotes}
            onChange={chat.setFoldEmotes}
            label="Group emote spam"
            description="Counts people sending the same emote instead of listing every one."
          />
          <Toggle
            checked={chat.serviceEmotes}
            onChange={chat.setServiceEmotes}
            label="7TV, BTTV and FFZ emotes"
            description="Loaded by this device straight from those services."
          />
          <label className="block space-y-1.5">
            <span className="text-sm text-ink-200">Your Twitch name</span>
            <ViewerName chat={chat} />
            <span className="block text-xs text-ink-400">Highlights messages that mention you.</span>
          </label>
          {account.data?.login && <DisconnectChat login={account.data.login} />}
          {onUseTwitch && (
            <button
              type="button"
              onClick={onUseTwitch}
              className="text-xs font-medium text-twitch-400 hover:text-white hover:underline"
            >
              Switch to Twitch's own chat
            </button>
          )}
        </div>
      )}

      {snapshot.status === 'retrying' && (
        <p role="status" className="mx-3 mb-2 rounded-lg bg-amber-400/15 px-3 py-1.5 text-xs text-amber-200">
          Lost the connection to chat. Reconnecting…
        </p>
      )}

      {items.length > 0 ? (
        <ReplyContext.Provider value={account.data?.login ? setReply : null}>
          <MessageList key={lane} feed={feed} items={items} lastSeq={snapshot.lastSeq} badges={badges} />
        </ReplyContext.Provider>
      ) : (
        <div className="grid min-h-0 flex-1 place-items-center p-6 text-center text-sm text-ink-400">
          {lane === 'mentions' && !viewer ? (
            <div className="w-full max-w-60 space-y-2">
              <label htmlFor="chat-viewer-name">Add your Twitch name to see messages that mention you.</label>
              <ViewerName chat={chat} id="chat-viewer-name" />
            </div>
          ) : (
            <p>
              {lane === 'mentions'
                ? `No messages to ${viewer} since you opened this page.`
                : lane === 'crew'
                  ? `Nothing from ${channelName}, the mods or the VIPs yet.`
                  : snapshot.status === 'open'
                    ? 'Connected. New messages show up here.'
                    : 'Connecting to chat…'}
            </p>
          )}
        </div>
      )}

      <div className="space-y-2 p-3 pt-2">
        <RoomNotes room={snapshot.room} />
        <ChatComposer
          login={feed.login}
          emotes={feed.getEmotes()}
          serviceEmotes={chat.serviceEmotes}
          reply={reply}
          onReplyEnd={() => setReply(null)}
          // The name to look out for, unless the viewer already gave one.
          onConnected={(name) => {
            if (!viewer) chat.setViewer(name)
          }}
        />
      </div>
    </aside>
  )
}

/** Saved when done rather than per key, so half a name never highlights anything. */
function ViewerName({ chat, id }: { chat: Chat; id?: string }) {
  const [draft, setDraft] = useState(chat.viewer)
  useEffect(() => setDraft(chat.viewer), [chat.viewer])
  return (
    <form
      onSubmit={(event) => {
        event.preventDefault()
        chat.setViewer(draft)
      }}
    >
      <Input
        id={id}
        value={draft}
        onChange={(event) => setDraft(event.target.value)}
        onBlur={() => chat.setViewer(draft)}
        placeholder="yourname"
        maxLength={26}
        autoCapitalize="off"
        autoComplete="off"
        spellCheck={false}
      />
    </form>
  )
}

function RoomNotes({ room }: { room: RoomState }) {
  const notes = [
    room.subsOnly && 'Subscribers only',
    room.emoteOnly && 'Emotes only',
    room.followersOnly !== null && 'Followers only',
    room.slowSeconds > 0 && `Slow mode, ${room.slowSeconds}s`,
  ].filter(Boolean)
  if (notes.length === 0) return null
  return <p className="px-1 text-xs text-ink-400">{notes.join(' · ')}</p>
}

// How far from the bottom still counts as being at the bottom.
const BOTTOM_SLACK_PX = 40

/**
 * The messages, kept at the newest until the viewer scrolls up. From then on
 * nothing moves: new messages wait behind a button that counts them.
 */
function MessageList({
  feed,
  items,
  lastSeq,
  badges,
}: {
  feed: ChatFeed
  items: readonly ChatItem[]
  lastSeq: number
  badges: ChatBadges | undefined
}) {
  const scroller = useRef<HTMLDivElement>(null)
  const content = useRef<HTMLDivElement>(null)
  /** The newest message on show while reading back; null when following along. */
  const [heldAt, setHeldAt] = useState<number | null>(null)
  const following = heldAt === null
  // Where we last put it, to tell our own scrolling from the viewer's.
  const placed = useRef(0)
  const lastTop = useRef(0)

  const shown = useMemo(
    () => (heldAt === null ? items : items.filter((item) => item.seq <= heldAt)),
    [items, heldAt],
  )
  const waiting = items.length - shown.length

  const toBottom = useCallback(() => {
    const el = scroller.current
    if (!el) return
    el.scrollTop = el.scrollHeight
    placed.current = lastTop.current = el.scrollTop
  }, [])

  useLayoutEffect(() => {
    if (following) toBottom()
  }, [following, shown, toBottom])

  // Emotes load and the panel is resized after the messages are laid out.
  useEffect(() => {
    if (!following || !content.current || !scroller.current) return
    const observer = new ResizeObserver(toBottom)
    observer.observe(content.current)
    observer.observe(scroller.current)
    return () => observer.disconnect()
  }, [following, toBottom])

  useEffect(() => (following ? undefined : feed.hold()), [feed, following])

  const onScroll = () => {
    const el = scroller.current
    if (!el) return
    const top = el.scrollTop
    const up = top < lastTop.current
    lastTop.current = top
    if (Math.abs(top - placed.current) < 1) return
    const below = el.scrollHeight - top - el.clientHeight
    if (following && up && below > 2) setHeldAt(lastSeq)
    else if (!following && !up && below < BOTTOM_SLACK_PX) setHeldAt(null)
  }

  return (
    <div className="relative min-h-0 flex-1">
      <div
        ref={scroller}
        role="log"
        aria-label="Chat messages"
        // Read out as they arrive, a busy chat would never let anything else speak.
        aria-live="off"
        tabIndex={0}
        onScroll={onScroll}
        className="size-full overflow-y-auto overscroll-contain focus-visible:ring-inset focus-visible:ring-offset-0"
      >
        <div ref={content} className="flex min-h-full flex-col justify-end gap-2.5 px-4.5 pt-2 pb-2">
          {shown.map((item) => (
            <Row key={item.id} item={item} badges={badges} />
          ))}
        </div>
      </div>
      {!following && (
        <button
          type="button"
          onClick={() => setHeldAt(null)}
          className="absolute bottom-3 left-1/2 inline-flex h-9 -translate-x-1/2 items-center gap-1.5 rounded-full bg-twitch-600 px-4 text-xs font-semibold whitespace-nowrap text-white shadow-[0_8px_24px_rgb(0_0_0/0.45)] hover:bg-[#7a35ee]"
        >
          <ArrowDown className="size-4" aria-hidden />
          {waiting > 0 ? `${formatNumber(waiting)} new ${waiting === 1 ? 'message' : 'messages'}` : 'Back to newest'}
        </button>
      )}
    </div>
  )
}

/** Twitch's own chat page, for sending from here or when ours cannot connect. */
export function TwitchChatEmbed({
  login,
  channelName,
  onUseNative,
  className,
}: {
  login: string
  channelName: string
  onUseNative: () => void
  className?: string
}) {
  const src = `https://www.twitch.tv/embed/${encodeURIComponent(login)}/chat?parent=${encodeURIComponent(
    window.location.hostname,
  )}&darkpopout`
  return (
    <aside aria-label="Chat" className={cn('flex min-h-0 flex-col overflow-hidden', className)}>
      <div className="flex items-center justify-between gap-3 px-4 py-2.5 text-xs">
        <span className="text-ink-400">Twitch's own chat</span>
        <button type="button" onClick={onUseNative} className="font-medium text-twitch-400 hover:text-white hover:underline">
          Switch to FlinchTV chat
        </button>
      </div>
      <iframe src={src} title={`${channelName} chat`} className="min-h-0 w-full flex-1" />
    </aside>
  )
}

/* ------------------------------------------------------------ over the video */

const FLOAT_TICK_MS = 450
const FLOAT_MAX = 8
const FLOAT_LIFE_MS = 30_000
const FLOAT_FADE_MS = 700
// Shown straight away on going full screen, so the corner is not empty.
const FLOAT_FIRST = 5

interface Floating {
  item: ChatItem
  until: number
  leaving: boolean
}

/** What to keep when there is more than anyone could read over a video. */
function weight(item: ChatItem): number {
  if (item.kind === 'event') return item.type === 'notice' ? 0 : 3
  if (item.kind === 'burst') return 1
  if (item.deleted) return -1
  if (item.mentionsMe) return 4
  if (item.badges.some((badge) => badge.startsWith('broadcaster/'))) return 3
  return isCrew(item) ? 2 : 1
}

function pick(fresh: ChatItem[]): ChatItem[] {
  if (fresh.length <= 2) return fresh.filter((item) => weight(item) > 0)
  const must = fresh.filter((item) => weight(item) >= 3)
  if (must.length > 0) return must.slice(-3)
  let best = fresh[0]
  for (const item of fresh) if (weight(item) >= weight(best)) best = item
  return weight(best) > 0 ? [best] : []
}

/**
 * Chat over the picture, for full screen. A busy chat is thinned to a pace
 * that can be read, and each message leaves again after a while. It never
 * takes the mouse: a click still reaches the player.
 */
export function FloatingChat({ chat }: { chat: Chat }) {
  const { feed, badges } = chat
  const [entries, setEntries] = useState<Floating[]>([])

  useEffect(() => {
    let seen = -1
    const tick = () => {
      const { lanes, lastSeq } = feed.getSnapshot()
      const now = Date.now()
      const fresh = seen < 0 ? lanes.all.slice(-FLOAT_FIRST) : pick(lanes.all.filter((item) => item.seq > seen))
      seen = lastSeq
      const current = new Map(lanes.all.map((item) => [item.id, item]))
      setEntries((old) => {
        let changed = fresh.length > 0
        const kept: Floating[] = []
        for (const entry of old) {
          const item = current.get(entry.item.id) ?? entry.item
          const leaving = entry.until - now < FLOAT_FADE_MS
          if (entry.until <= now || weight(item) < 0) changed = true
          else if (item !== entry.item || leaving !== entry.leaving) {
            changed = true
            kept.push({ ...entry, item, leaving })
          } else kept.push(entry)
        }
        if (!changed) return old
        for (const item of fresh) {
          if (kept.some((entry) => entry.item.id === item.id)) continue
          kept.push({ item, until: now + FLOAT_LIFE_MS, leaving: false })
        }
        return kept.slice(-FLOAT_MAX)
      })
    }
    // Being subscribed is also what keeps the connection open.
    const unsubscribe = feed.subscribe(() => undefined)
    tick()
    const timer = window.setInterval(tick, FLOAT_TICK_MS)
    return () => {
      window.clearInterval(timer)
      unsubscribe()
    }
  }, [feed])

  return (
    <div
      role="log"
      aria-label="Chat"
      aria-live="off"
      className="flex h-full flex-col items-end justify-end gap-1.5 overflow-hidden"
    >
      {entries.map(({ item, leaving }) => (
        <div
          key={item.id}
          className={cn(
            'flex max-w-full flex-col items-end gap-1.5 transition-opacity duration-700',
            leaving ? 'opacity-0' : 'opacity-100',
          )}
        >
          <FloatingItem item={item} badges={badges} />
        </div>
      ))}
    </div>
  )
}

function Bubble({ strong = false, children }: { strong?: boolean; children: ReactNode }) {
  return (
    <div
      className={cn(
        'max-w-full rounded-[1.15rem] border border-white/10 px-3.5 py-1.5 text-sm leading-5 text-white [overflow-wrap:anywhere]',
        strong ? 'bg-[#6030aa]/85' : 'bg-[#0a0814]/70',
      )}
    >
      {children}
    </div>
  )
}

const FloatingItem = memo(function FloatingItem({
  item,
  badges,
}: {
  item: ChatItem
  badges: ChatBadges | undefined
}) {
  if (item.kind === 'event') {
    const Icon = EVENT_ICONS[item.type]
    return (
      <Bubble strong={item.type !== 'notice'}>
        <Icon className="mr-1.5 inline-block size-4 align-[-3px]" aria-hidden />
        {/* An announcement is its message; a sub or a raid is told by its text. */}
        {item.type === 'announcement' && item.message ? (
          <NameAndBody message={item.message} badges={badges} />
        ) : (
          item.text
        )}
      </Bubble>
    )
  }
  if (item.kind === 'burst') {
    if (item.people.length >= BURST_MIN_PEOPLE) {
      return (
        <div className="flex flex-wrap justify-end gap-1.5">
          <BurstChips burst={item} large />
        </div>
      )
    }
    return item.first
      .filter((message) => !message.deleted)
      .map((message) => (
        <Bubble key={message.id}>
          <NameAndBody message={message} badges={badges} />
        </Bubble>
      ))
  }
  return (
    <Bubble strong={item.mentionsMe}>
      <NameAndBody message={item} badges={badges} />
    </Bubble>
  )
})

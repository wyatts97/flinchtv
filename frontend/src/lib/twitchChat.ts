/**
 * A channel's chat, read straight from Twitch.
 *
 * Twitch serves every chat over IRC on a WebSocket and lets anyone read it
 * without signing in, so the browser connects by itself: no token, nothing
 * through our server, and nothing of Twitch's own page to restyle. Reading is
 * all an anonymous connection may do; sending goes through our server, as the
 * Twitch account this device has connected (see ChatComposer).
 */

import type { EmoteMap, LoadedEmotes } from './emotes'

const CHAT_URL = 'wss://irc-ws.chat.twitch.tv:443'

// A big channel sends a hundred messages a second. They are taken in as they
// arrive and shown this often, so the page redraws a few times a second at most.
const FLUSH_MS = 150
const KEEP = 250
// While a viewer has scrolled up, what they are reading must not be dropped.
const KEEP_HELD = 2_000

// People posting nothing but the same emote are gathered into one row, for this
// long and for as long as that row is still near the bottom.
const BURST_MS = 8_000
const BURST_MAX_ROWS_BACK = 12

// Twitch pings every five minutes; asking ourselves finds a dead socket sooner.
const PING_MS = 45_000
const PONG_WAIT_MS = 10_000
const RETRY_MAX_MS = 30_000
// Moving between the page and full screen drops one view before the next one
// is drawn. Not worth a reconnect, which would also lose the messages between.
const LINGER_MS = 10_000

// Streamers add emotes while they are live, and chat uses them at once.
const EMOTES_REFRESH_MS = 10 * 60_000
const EMOTES_RETRY_MS = 60_000

export type Segment =
  | { type: 'text'; text: string }
  | { type: 'emote'; id: string; name: string; over?: { id: string; name: string }[] }
  | { type: 'link'; text: string; href: string }
  | { type: 'mention'; text: string; me: boolean }

export interface ChatMessage {
  kind: 'message'
  seq: number
  id: string
  login: string
  name: string
  /** As chosen on Twitch, or null for someone who never chose one. */
  color: string | null
  /** `subscriber/12`, in the order Twitch shows them. */
  badges: string[]
  segments: Segment[]
  /** Sent with /me. */
  action: boolean
  bits: number
  replyTo: { name: string; text: string } | null
  /** Names the viewer, or answers them. */
  mentionsMe: boolean
  deleted: boolean
}

/** A sub, a raid, an announcement, or a word from the room itself. */
export interface ChatEvent {
  kind: 'event'
  seq: number
  id: string
  type: 'sub' | 'gift' | 'raid' | 'announcement' | 'notice'
  text: string
  message: ChatMessage | null
}

/** People posting the same emote and nothing else, gathered up. */
export interface ChatBurst {
  kind: 'burst'
  seq: number
  id: string
  startedAt: number
  people: string[]
  /** Most used first. */
  emotes: { id: string; name: string; count: number }[]
  /** The first few as they were sent: too few to gather up are shown as is. */
  first: ChatMessage[]
}

export type ChatItem = ChatMessage | ChatEvent | ChatBurst
/** Everyone; the streamer, mods and VIPs; messages that name the viewer. */
export type ChatLane = 'all' | 'crew' | 'mentions'

/** How many people it takes before a burst is worth gathering into one row. */
export const BURST_MIN_PEOPLE = 3

export interface RoomState {
  slowSeconds: number
  subsOnly: boolean
  emoteOnly: boolean
  /** Minutes of following needed; null when anyone may chat. */
  followersOnly: number | null
}

export interface ChatSnapshot {
  status: 'connecting' | 'open' | 'retrying'
  lanes: Record<ChatLane, readonly ChatItem[]>
  room: RoomState
  lastSeq: number
}

const OPEN_ROOM: RoomState = { slowSeconds: 0, subsOnly: false, emoteOnly: false, followersOnly: null }

/* ----------------------------------------------------------------- parsing */

export interface IrcLine {
  tags: Record<string, string>
  nick: string
  command: string
  params: string[]
}

const TAG_ESCAPES: Record<string, string> = { ':': ';', s: ' ', '\\': '\\', r: '\r', n: '\n' }

function unescapeTag(value: string): string {
  return value.includes('\\') ? value.replace(/\\(.?)/g, (_, c: string) => TAG_ESCAPES[c] ?? c) : value
}

/** `@tags :nick!user@host COMMAND param param :the rest` */
export function parseLine(line: string): IrcLine {
  const tags: Record<string, string> = {}
  let rest = line
  if (rest.startsWith('@')) {
    const end = rest.indexOf(' ')
    for (const pair of rest.slice(1, end).split(';')) {
      const eq = pair.indexOf('=')
      if (eq > 0) tags[pair.slice(0, eq)] = unescapeTag(pair.slice(eq + 1))
    }
    rest = rest.slice(end + 1)
  }
  let nick = ''
  if (rest.startsWith(':')) {
    const end = rest.indexOf(' ')
    nick = rest.slice(1, end).split('!')[0]
    rest = rest.slice(end + 1)
  }
  const colon = rest.indexOf(' :')
  const params = (colon < 0 ? rest : rest.slice(0, colon)).split(' ').filter(Boolean)
  const command = params.shift() ?? ''
  if (colon >= 0) params.push(rest.slice(colon + 2))
  return { tags, nick, command, params }
}

// A link, or an @name. Links stop at the punctuation that ends a sentence.
const TOKENS = /(https?:\/\/[^\s<>"]+[^\s<>".,;:!?)\]'])|(?<![\w@])@(\w{2,25})/gi

function splitText(text: string, me: string): Segment[] {
  const out: Segment[] = []
  let from = 0
  for (const match of text.matchAll(TOKENS)) {
    if (match.index > from) out.push({ type: 'text', text: text.slice(from, match.index) })
    if (match[1]) out.push({ type: 'link', text: match[1], href: match[1] })
    else out.push({ type: 'mention', text: match[0], me: me !== '' && match[2].toLowerCase() === me })
    from = match.index + match[0].length
  }
  if (from < text.length) out.push({ type: 'text', text: text.slice(from) })
  return out
}

/** Splits a message at its emotes, given as `id:from-to,from-to/id:from-to`. */
export function segment(text: string, emotes: string, me = ''): Segment[] {
  const ranges: { id: string; from: number; to: number }[] = []
  for (const group of emotes ? emotes.split('/') : []) {
    const colon = group.indexOf(':')
    for (const range of group.slice(colon + 1).split(',')) {
      const [from, to] = range.split('-').map(Number)
      if (colon > 0 && to >= from) ranges.push({ id: group.slice(0, colon), from, to })
    }
  }
  if (ranges.length === 0) return splitText(text, me)
  ranges.sort((a, b) => a.from - b.from)
  // Twitch counts whole characters; a JavaScript string counts an emoji as two.
  const chars = Array.from(text)
  const out: Segment[] = []
  let at = 0
  for (const { id, from, to } of ranges) {
    if (from < at) continue
    if (from > at) out.push(...splitText(chars.slice(at, from).join(''), me))
    out.push({ type: 'emote', id, name: chars.slice(from, to + 1).join('') })
    at = to + 1
  }
  if (at < chars.length) out.push(...splitText(chars.slice(at).join(''), me))
  return out
}

/** Turns the words that are 7TV, BTTV or FFZ emotes in this channel into emotes. */
export function applyEmotes(segments: Segment[], emotes: EmoteMap): Segment[] {
  if (emotes.size === 0) return segments
  const out: Segment[] = []
  let found = false
  for (const part of segments) {
    if (part.type !== 'text') {
      out.push(part)
      continue
    }
    let text = ''
    for (const word of part.text.split(/(\s+)/)) {
      const emote = emotes.get(word)
      if (!emote) {
        text += word
        continue
      }
      found = true
      const last = out[out.length - 1]
      if (emote.over && last?.type === 'emote' && text.trim() === '') {
        out[out.length - 1] = { ...last, over: [...(last.over ?? []), { id: emote.id, name: word }] }
      } else {
        if (text) out.push({ type: 'text', text })
        out.push({ type: 'emote', id: emote.id, name: word })
      }
      text = ''
    }
    if (text) out.push({ type: 'text', text })
  }
  return found ? out : segments
}

const ACTION = /^\u0001ACTION ([\s\S]*?)\u0001?$/

function toMessage(line: IrcLine, seq: number, me: string): ChatMessage {
  const { tags } = line
  const raw = line.params[1] ?? ''
  const action = ACTION.exec(raw)
  const text = action ? action[1] : raw
  const login = (tags.login || line.nick).toLowerCase()
  let segments = segment(text, tags.emotes ?? '', me)

  // A reply starts by naming who it answers, which the line above it says too.
  const parent = tags['reply-parent-display-name'] || tags['reply-parent-user-login']
  if (parent && segments[0]?.type === 'mention') {
    segments = segments.slice(1)
    const next = segments[0]
    if (next?.type === 'text') segments[0] = { type: 'text', text: next.text.trimStart() }
  }
  return {
    kind: 'message',
    seq,
    id: tags.id || `local-${seq}`,
    login,
    name: tags['display-name'] || login,
    color: tags.color || null,
    badges: tags.badges ? tags.badges.split(',') : [],
    segments,
    action: action !== null,
    bits: Number(tags.bits) || 0,
    replyTo: parent ? { name: parent, text: tags['reply-parent-msg-body'] ?? '' } : null,
    mentionsMe:
      me !== '' &&
      login !== me &&
      (tags['reply-parent-user-login']?.toLowerCase() === me ||
        new RegExp(`(?<!\\w)${me}(?!\\w)`, 'i').test(text)),
    deleted: false,
  }
}

const EVENT_TYPES: Record<string, ChatEvent['type']> = {
  raid: 'raid',
  announcement: 'announcement',
  subgift: 'gift',
  submysterygift: 'gift',
  anonsubgift: 'gift',
  anonsubmysterygift: 'gift',
  sub: 'sub',
  resub: 'sub',
  giftpaidupgrade: 'sub',
  anongiftpaidupgrade: 'sub',
  primepaidupgrade: 'sub',
  communitypayforward: 'gift',
  standardpayforward: 'gift',
}

export function isCrew(message: ChatMessage): boolean {
  return message.badges.some((badge) => /^(?:broadcaster|moderator|lead_moderator|vip|staff)\//.test(badge))
}

function isEmoteOnly(message: ChatMessage): boolean {
  let emotes = 0
  for (const part of message.segments) {
    if (part.type === 'emote') emotes += 1
    else if (part.type !== 'text' || part.text.trim() !== '') return false
  }
  return emotes > 0
}

/* -------------------------------------------------------------------- feed */

/**
 * One channel's chat, shared by everything that shows it. Connects when the
 * first view subscribes and disconnects once the last has been gone a while.
 */
export class ChatFeed {
  readonly login: string
  private me = ''
  private folding = true
  private snapshot: ChatSnapshot = {
    status: 'connecting',
    lanes: { all: [], crew: [], mentions: [] },
    room: OPEN_ROOM,
    lastSeq: 0,
  }
  private listeners = new Set<() => void>()
  private holds = 0
  private seq = 0
  private socket: WebSocket | null = null
  private attempts = 0
  private pending: IrcLine[] = []
  private flushTimer: number | undefined
  private retryTimer: number | undefined
  private lingerTimer: number | undefined
  private pingTimer: number | undefined
  private pongTimer: number | undefined
  // Gifts announced as one batch, so the line per recipient can be left out.
  private giftBatches = new Set<string>()
  private roomId = ''
  private emotes: EmoteMap = new Map()
  private emotesWanted = true
  private emotesLoading = false
  private emotesDue = 0
  private loadEmotes: (roomId: string) => Promise<LoadedEmotes>

  constructor(login: string, loadEmotes: (roomId: string) => Promise<LoadedEmotes>) {
    this.login = login.toLowerCase()
    this.loadEmotes = loadEmotes
  }

  /** Whose name to look out for. Applies to messages from now on. */
  setViewer(name: string): void {
    this.me = /^\w{2,25}$/.test(name) ? name.toLowerCase() : ''
  }

  /** Whether to gather up emote spam. Applies to messages from now on. */
  setFolding(value: boolean): void {
    this.folding = value
  }

  /** Whether to use 7TV, BTTV and FFZ. Turning them off asks them nothing more. */
  setServiceEmotes(value: boolean): void {
    if (value === this.emotesWanted) return
    this.emotesWanted = value
    this.emotesDue = 0
    if (value) void this.refreshEmotes()
    else this.emotes = new Map()
  }

  /** The 7TV, BTTV and FFZ emotes that work in this channel. A new map when they change. */
  getEmotes(): EmoteMap {
    return this.emotes
  }

  getSnapshot = (): ChatSnapshot => this.snapshot

  subscribe = (listener: () => void): (() => void) => {
    this.listeners.add(listener)
    window.clearTimeout(this.lingerTimer)
    if (!this.socket && this.retryTimer === undefined) this.connect()
    return () => {
      this.listeners.delete(listener)
      if (this.listeners.size > 0) return
      window.clearTimeout(this.lingerTimer)
      this.lingerTimer = window.setTimeout(() => this.disconnect(), LINGER_MS)
    }
  }

  /** Keeps old messages while someone is reading them. Returns the release. */
  hold(): () => void {
    this.holds += 1
    let released = false
    return () => {
      if (released) return
      released = true
      this.holds -= 1
    }
  }

  /* ------------------------------------------------------------ connection */
  private connect(): void {
    window.clearTimeout(this.retryTimer)
    this.retryTimer = undefined
    const socket = new WebSocket(CHAT_URL)
    this.socket = socket
    socket.onopen = () => {
      socket.send('CAP REQ :twitch.tv/tags twitch.tv/commands')
      socket.send(`NICK justinfan${10_000 + Math.floor(Math.random() * 80_000)}`)
      socket.send(`JOIN #${this.login}`)
      this.pingTimer = window.setInterval(() => {
        socket.send('PING')
        window.clearTimeout(this.pongTimer)
        this.pongTimer = window.setTimeout(() => this.dropped(socket), PONG_WAIT_MS)
        void this.refreshEmotes()
      }, PING_MS)
    }
    socket.onmessage = (event) => {
      // Anything at all means the connection is alive.
      window.clearTimeout(this.pongTimer)
      for (const line of String(event.data).split('\r\n')) if (line) this.receive(socket, line)
    }
    socket.onclose = () => this.dropped(socket)
  }

  private release(): void {
    window.clearInterval(this.pingTimer)
    window.clearTimeout(this.pongTimer)
    const socket = this.socket
    this.socket = null
    if (!socket) return
    socket.onopen = socket.onmessage = socket.onclose = null
    socket.close()
  }

  private dropped(socket: WebSocket): void {
    if (socket !== this.socket) return
    this.release()
    const delay = Math.min(1_000 * 2 ** this.attempts, RETRY_MAX_MS)
    this.attempts += 1
    this.retryTimer = window.setTimeout(() => this.connect(), delay)
    this.publish({ status: 'retrying' })
  }

  private disconnect(): void {
    this.release()
    window.clearTimeout(this.retryTimer)
    this.retryTimer = undefined
    this.attempts = 0
    this.flush()
    this.publish({ status: 'connecting' })
  }

  private receive(socket: WebSocket, raw: string): void {
    const line = parseLine(raw)
    if (line.command === 'PING') return socket.send(`PONG :${line.params[0] ?? ''}`)
    // Twitch is about to restart this server.
    if (line.command === 'RECONNECT') return this.dropped(socket)
    this.pending.push(line)
    if (this.flushTimer === undefined) {
      this.flushTimer = window.setTimeout(() => this.flush(), FLUSH_MS)
    }
  }

  private publish(change: Partial<ChatSnapshot>): void {
    this.snapshot = { ...this.snapshot, ...change }
    for (const listener of this.listeners) listener()
  }

  private async refreshEmotes(): Promise<void> {
    if (!this.emotesWanted || !this.roomId || this.emotesLoading || Date.now() < this.emotesDue) return
    this.emotesLoading = true
    const { emotes, complete } = await this.loadEmotes(this.roomId)
    this.emotesLoading = false
    this.emotesDue = Date.now() + (complete ? EMOTES_REFRESH_MS : EMOTES_RETRY_MS)
    if (!this.emotesWanted) return
    // A service that did not answer keeps the emotes it had.
    this.emotes = complete ? emotes : new Map([...this.emotes, ...emotes])
    // What was said before they arrived.
    const lanes = this.copyLanes()
    rewrite(lanes, (message) => this.withEmotes(message))
    this.publish({ lanes })
  }

  private withEmotes(message: ChatMessage): ChatMessage {
    const segments = applyEmotes(message.segments, this.emotes)
    return segments === message.segments ? message : { ...message, segments }
  }

  private read(line: IrcLine): ChatMessage {
    return this.withEmotes(toMessage(line, ++this.seq, this.me))
  }

  private copyLanes(): Record<ChatLane, ChatItem[]> {
    const { all, crew, mentions } = this.snapshot.lanes
    return { all: [...all], crew: [...crew], mentions: [...mentions] }
  }

  /* -------------------------------------------------------------- messages */
  private flush(): void {
    window.clearTimeout(this.flushTimer)
    this.flushTimer = undefined
    const lines = this.pending
    if (lines.length === 0) return
    this.pending = []

    const lanes = this.copyLanes()
    let { status, room } = this.snapshot

    for (const line of lines) {
      switch (line.command) {
        case 'PRIVMSG':
          this.addMessage(lanes, this.read(line))
          break
        case 'USERNOTICE':
          this.addEvent(lanes, line)
          break
        case 'CLEARMSG': {
          const id = line.tags['target-msg-id']
          strike(lanes, (message) => message.id === id)
          break
        }
        case 'CLEARCHAT': {
          const login = line.params[1]?.toLowerCase()
          strike(lanes, (message) => !login || message.login === login)
          if (!login) lanes.all.push(this.notice('A moderator cleared the chat'))
          break
        }
        case 'ROOMSTATE':
          room = readRoom(line.tags, room)
          // The first thing Twitch says once the channel has been joined.
          status = 'open'
          this.attempts = 0
          this.roomId = line.tags['room-id'] || this.roomId
          void this.refreshEmotes()
          break
        case 'NOTICE':
          if (line.params[1]) lanes.all.push(this.notice(line.params[1]))
          break
      }
    }

    const keep = this.holds > 0 ? KEEP_HELD : KEEP
    for (const lane of Object.values(lanes)) if (lane.length > keep) lane.splice(0, lane.length - keep)
    this.publish({ status, room, lanes, lastSeq: this.seq })
  }

  private addMessage(lanes: Record<ChatLane, ChatItem[]>, message: ChatMessage): void {
    const crew = isCrew(message)
    if (crew) lanes.crew.push(message)
    if (message.mentionsMe) lanes.mentions.push(message)
    const special = crew || message.mentionsMe || message.bits > 0 || message.replyTo !== null
    if (!this.folding || special || !isEmoteOnly(message)) {
      lanes.all.push(message)
      return
    }

    const used = new Map<string, string>()
    for (const part of message.segments) if (part.type === 'emote') used.set(part.id, part.name)
    const now = Date.now()
    for (let i = lanes.all.length - 1; i >= Math.max(0, lanes.all.length - BURST_MAX_ROWS_BACK); i--) {
      const burst = lanes.all[i]
      if (burst.kind !== 'burst') continue
      if (now - burst.startedAt > BURST_MS) break
      // Different emotes are different reactions, each worth its own row.
      if (!burst.emotes.some((emote) => used.has(emote.id))) continue
      const emotes = burst.emotes.map((e) => (used.has(e.id) ? { ...e, count: e.count + 1 } : e))
      for (const [id, name] of used) if (!burst.emotes.some((e) => e.id === id)) emotes.push({ id, name, count: 1 })
      lanes.all[i] = {
        ...burst,
        emotes: emotes.sort((a, b) => b.count - a.count),
        people: burst.people.includes(message.login) ? burst.people : [...burst.people, message.login],
        // Enough to show one by one if it never grows past a couple of people.
        first: burst.people.length < BURST_MIN_PEOPLE ? [...burst.first, message] : burst.first,
      }
      return
    }
    lanes.all.push({
      kind: 'burst',
      seq: message.seq,
      id: `burst-${message.seq}`,
      startedAt: now,
      people: [message.login],
      emotes: Array.from(used, ([id, name]) => ({ id, name, count: 1 })),
      first: [message],
    })
  }

  private addEvent(lanes: Record<ChatLane, ChatItem[]>, line: IrcLine): void {
    const { tags } = line
    const type = EVENT_TYPES[tags['msg-id']]
    const origin = tags['msg-param-community-gift-id'] || tags['msg-param-origin-id']
    if (tags['msg-id'] === 'submysterygift' && origin) {
      this.giftBatches.add(origin)
      if (this.giftBatches.size > 50) this.giftBatches.delete(this.giftBatches.values().next().value!)
    } else if (type === 'gift' && origin && this.giftBatches.has(origin)) {
      return
    }
    const message = line.params[1] ? this.read(line) : null
    const text = tags['system-msg'] || (type === 'announcement' ? 'Announcement' : '')
    if (!text) {
      if (message) this.addMessage(lanes, message)
      return
    }
    const seq = ++this.seq
    const event: ChatEvent = { kind: 'event', seq, id: tags.id || `event-${seq}`, type: type ?? 'notice', text, message }
    lanes.all.push(event)
    if (type === 'announcement') lanes.crew.push(event)
  }

  private notice(text: string): ChatEvent {
    const seq = ++this.seq
    return { kind: 'event', seq, id: `notice-${seq}`, type: 'notice', text, message: null }
  }
}

/** Changes messages wherever they are being shown. Untouched rows stay the same object. */
function rewrite(lanes: Record<ChatLane, ChatItem[]>, change: (message: ChatMessage) => ChatMessage): void {
  for (const lane of Object.values(lanes)) {
    for (let i = 0; i < lane.length; i++) {
      const item = lane[i]
      if (item.kind === 'message') lane[i] = change(item)
      else if (item.kind === 'burst') {
        const first = item.first.map(change)
        if (first.some((message, at) => message !== item.first[at])) lane[i] = { ...item, first }
      } else if (item.message) {
        const message = change(item.message)
        if (message !== item.message) lane[i] = { ...item, message }
      }
    }
  }
}

/** Marks what a moderator took down. */
function strike(lanes: Record<ChatLane, ChatItem[]>, hit: (message: ChatMessage) => boolean): void {
  rewrite(lanes, (message) => (hit(message) ? { ...message, deleted: true } : message))
}

/** Sent whole on joining, and after that only with what changed. */
function readRoom(tags: Record<string, string>, room: RoomState): RoomState {
  const followers = tags['followers-only']
  return {
    slowSeconds: tags.slow !== undefined ? Number(tags.slow) || 0 : room.slowSeconds,
    subsOnly: tags['subs-only'] !== undefined ? tags['subs-only'] === '1' : room.subsOnly,
    emoteOnly: tags['emote-only'] !== undefined ? tags['emote-only'] === '1' : room.emoteOnly,
    followersOnly: followers === undefined ? room.followersOnly : Number(followers) < 0 ? null : Number(followers),
  }
}

/* ------------------------------------------------------------- name colours */

// For the many who never picked one; the same name always gets the same colour.
const DEFAULT_COLORS = ['#8fd0ff', '#ffb68f', '#a9e2a5', '#f7a8d2', '#d2b8ff', '#f2d07c', '#86e0d5', '#ff9aa5']

const luminance = (rgb: number[]) => {
  const [r, g, b] = rgb.map((v) => {
    const c = v / 255
    return c <= 0.04045 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4
  })
  return 0.2126 * r + 0.7152 * g + 0.0722 * b
}

// 5.5:1 on the panel at its lightest, so a name stays readable on either theme.
const MIN_LUMINANCE = 0.33
const readable = new Map<string, string>()

/**
 * The colour someone chose, lightened as far as it takes to read it here.
 * Twitch's own palette includes a pure blue that all but vanishes on black.
 */
export function nameColor(color: string | null, login: string): string {
  if (!color || !/^#[0-9a-f]{6}$/i.test(color)) {
    let hash = 0
    for (const char of login) hash = (hash * 31 + char.charCodeAt(0)) | 0
    return DEFAULT_COLORS[Math.abs(hash) % DEFAULT_COLORS.length]
  }
  const known = readable.get(color)
  if (known) return known
  let rgb = [1, 3, 5].map((i) => parseInt(color.slice(i, i + 2), 16))
  while (luminance(rgb) < MIN_LUMINANCE) rgb = rgb.map((v) => v + (255 - v) * 0.1)
  const result = `rgb(${rgb.map(Math.round).join(' ')})`
  if (readable.size > 2_000) readable.clear()
  readable.set(color, result)
  return result
}

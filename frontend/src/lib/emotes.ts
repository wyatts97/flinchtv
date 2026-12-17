/**
 * Emotes: Twitch's own, and the ones from 7TV, BTTV and FFZ.
 *
 * Twitch marks its emotes in every message. The other three are unknown to it:
 * their emotes arrive as plain words, and each service publishes which words a
 * channel uses, to anyone and to any site.
 *
 * An id says where its picture lives: a bare one is Twitch's, the others read
 * `service:id:flags` (see `emoteId`).
 */

type Service = '7tv' | 'bttv' | 'ffz'

export interface ServiceEmote {
  id: string
  /** Drawn on top of the emote before it rather than after it. */
  over: boolean
}

/** By the word that stands for it. Case matters: `KEKW` is not `kekw`. */
export type EmoteMap = Map<string, ServiceEmote>

export interface LoadedEmotes {
  emotes: EmoteMap
  /** False when a service did not answer, so it is worth asking again soon. */
  complete: boolean
}

const TIMEOUT_MS = 10_000

/** `a`: animated, so there is a still version too. `s`: comes in one size only. */
function emoteId(service: Service, id: string | number, animated: boolean, small = false): string {
  return `${service}:${id}:${animated ? 'a' : ''}${small ? 's' : ''}`
}

/** A channel that never used the service is a 404, which is an answer: no emotes. */
async function getJson<T>(url: string, init?: RequestInit): Promise<T | null> {
  const response = await fetch(url, {
    ...init,
    credentials: 'omit',
    referrerPolicy: 'no-referrer',
    signal: AbortSignal.timeout(TIMEOUT_MS),
  })
  if (response.status === 404) return null
  if (!response.ok) throw new Error(`${response.status} from ${url}`)
  return (await response.json()) as T
}

type Found = [word: string, emote: ServiceEmote][]

/* --------------------------------------------------------------------- 7TV */

interface SevenSet {
  emotes?: { id: string; name: string; flags: number; data?: { animated?: boolean; flags?: number } }[]
}

// On the emote as the channel added it, and on the emote itself.
const SEVEN_OVER_ACTIVE = 1
const SEVEN_OVER = 256

function fromSeven(set: SevenSet | null | undefined): Found {
  return (set?.emotes ?? []).map((emote) => [
    emote.name,
    {
      id: emoteId('7tv', emote.id, emote.data?.animated ?? false),
      over: (emote.flags & SEVEN_OVER_ACTIVE) !== 0 || ((emote.data?.flags ?? 0) & SEVEN_OVER) !== 0,
    },
  ])
}

/* -------------------------------------------------------------------- BTTV */

interface BetterEmote {
  id: string
  code: string
  animated?: boolean
  /** A word that changes the next emote (`w!`) rather than being one. */
  modifier?: boolean
}

// BTTV does not say which of its emotes go on top; these always have.
const BETTER_OVER = new Set([
  'SoSnowy', 'IceCold', 'SantaHat', 'TopHat', 'ReinDeer', 'CandyCane', 'cvMask', 'cvHazmat',
])

function fromBetter(emotes: BetterEmote[] | null | undefined): Found {
  return (emotes ?? [])
    .filter((emote) => !emote.modifier)
    .map((emote) => [
      emote.code,
      { id: emoteId('bttv', emote.id, emote.animated ?? false), over: BETTER_OVER.has(emote.code) },
    ])
}

/* --------------------------------------------------------------------- FFZ */

interface FrankerSets {
  default_sets?: number[]
  sets?: Record<
    string,
    {
      emoticons?: {
        id: number
        name: string
        modifier?: boolean
        urls?: Record<string, string>
        animated?: Record<string, string> | null
      }[]
    }
  >
}

function fromFranker(answer: FrankerSets | null): Found {
  const sets = answer?.sets ?? {}
  // The global answer also lists sets that only some people may use.
  const ids = answer?.default_sets?.map(String) ?? Object.keys(sets)
  return ids
    .flatMap((id) => sets[id]?.emoticons ?? [])
    .filter((emote) => !emote.modifier)
    .map((emote) => {
      const animated = Boolean(emote.animated)
      const sizes = emote.animated ?? emote.urls ?? {}
      return [emote.name, { id: emoteId('ffz', emote.id, animated, !sizes['2']), over: false }]
    })
}

/* ----------------------------------------------------------------- loading */

/** Every word that is an emote in this channel, by the channel's Twitch id. */
export async function loadServiceEmotes(roomId: string): Promise<LoadedEmotes> {
  const id = encodeURIComponent(roomId)
  // Later ones win a word two services share: the channel's own choice over
  // what works everywhere, and 7TV, the one channels keep up, over the rest.
  const answers = await Promise.allSettled([
    getJson<FrankerSets>('https://api.frankerfacez.com/v1/set/global').then(fromFranker),
    getJson<BetterEmote[]>('https://api.betterttv.net/3/cached/emotes/global').then(fromBetter),
    getJson<SevenSet>('https://7tv.io/v3/emote-sets/global').then(fromSeven),
    getJson<FrankerSets>(`https://api.frankerfacez.com/v1/room/id/${id}`).then(fromFranker),
    getJson<{ channelEmotes?: BetterEmote[]; sharedEmotes?: BetterEmote[] }>(
      `https://api.betterttv.net/3/cached/users/twitch/${id}`,
    ).then((user) => [...fromBetter(user?.sharedEmotes), ...fromBetter(user?.channelEmotes)]),
    getJson<{ emote_set?: SevenSet | null }>(`https://7tv.io/v3/users/twitch/${id}`).then((user) =>
      fromSeven(user?.emote_set),
    ),
  ])
  const emotes: EmoteMap = new Map()
  for (const answer of answers) {
    if (answer.status === 'fulfilled') for (const [word, emote] of answer.value) emotes.set(word, emote)
  }
  return { emotes, complete: answers.every((answer) => answer.status === 'fulfilled') }
}

const POPULAR_QUERY = `{
  emotes(query: "", page: 1, limit: 100, sort: {value: "popularity", order: DESCENDING}, filter: {category: TOP}) {
    items { id name listed animated flags }
  }
}`

/** What people use the most across all of 7TV, whether or not a channel has them. */
export async function loadPopularEmotes(): Promise<{ id: string; name: string }[]> {
  const answer = await getJson<{
    data?: {
      emotes?: { items?: { id: string; name: string; listed: boolean; animated: boolean; flags: number }[] }
    } | null
  }>('https://7tv.io/v3/gql', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ query: POPULAR_QUERY }),
  })
  const items = answer?.data?.emotes?.items
  if (!items) throw new Error('7TV did not say which emotes are popular')
  const named = new Map<string, { id: string; name: string }>()
  for (const { id, name, listed, animated, flags } of items) {
    // Two emotes may share a name; the more popular one came first.
    if (listed && (flags & SEVEN_OVER) === 0 && !named.has(name)) {
      named.set(name, { id: emoteId('7tv', id, animated), name })
    }
  }
  return [...named.values()]
}

/* ---------------------------------------------------------------- pictures */

/** An emote's picture at both sizes; `still` for one that does not move. */
export function emotePicture(id: string, still: boolean): { src: string; srcSet?: string } {
  const at = (size: 1 | 2): string => {
    const [service, rest, flags] = id.split(':')
    const key = encodeURIComponent(rest ?? service)
    const animated = flags?.includes('a') ?? false
    switch (rest === undefined ? 'twitch' : service) {
      case '7tv':
        return `https://cdn.7tv.app/emote/${key}/${size}x${still && animated ? '_static' : ''}.webp`
      case 'bttv':
        return `https://cdn.betterttv.net/emote/${key}/${still && animated ? 'static/' : ''}${size}x.webp`
      case 'ffz':
        return `https://cdn.frankerfacez.com/emote/${key}/${animated && !still ? 'animated/' : ''}${size}`
      default:
        return `https://static-cdn.jtvnw.net/emoticons/v2/${key}/${still ? 'static' : 'default'}/dark/${size}.0`
    }
  }
  return id.endsWith('s') && id.startsWith('ffz:') ? { src: at(1) } : { src: at(1), srcSet: `${at(2)} 2x` }
}

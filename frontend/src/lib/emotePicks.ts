/**
 * Which emotes to offer somebody who is writing, and what they use the most.
 *
 * Twitch's own emotes work in every chat. One from 7TV, BTTV or FFZ is only a
 * picture where the channel has added it or the service has it everywhere; in
 * any other chat the same word is just a word, to everybody reading. So what is
 * offered always depends on the channel.
 */

import type { EmoteMap } from './emotes'
import { PREF, readPref, writePref } from './prefs'

export interface PickEmote {
  id: string
  name: string
}

export const WHEEL_SIZE = 8

// The ones people know, best known first. Ids as Twitch publishes them; the
// emotes themselves have not changed in years.
const TWITCH = new Map([
  ['LUL', '425618'],
  ['Kappa', '25'],
  ['NotLikeThis', '58765'],
  ['PogChamp', '305954156'],
  ['<3', '9'],
  ['HeyGuys', '30259'],
  ['Kreygasm', '41'],
  ['ResidentSleeper', '245'],
  ['WutFace', '28087'],
  ['SeemsGood', '64138'],
  ['Jebaited', '114836'],
  ['4Head', '354'],
  ['EleGiggle', 'emotesv2_cb0cec2c9975497fa093be1c3276dd92'],
  ['DinoDance', 'emotesv2_dcd06b30a5c24f6eb871e8f5edbd44f7'],
  ['GoatEmotey', 'emotesv2_e41e4d6808224f25ae1fb625aa26de63'],
  ['DansGame', '33'],
  ['SwiftRage', '34'],
  ['BabyRage', '22639'],
  ['FailFish', '360'],
  ['PJSalt', '36'],
  ['KappaPride', '55338'],
  ['Keepo', '1902'],
  ['CoolCat', '58127'],
  ['VoHiYo', '81274'],
  ['SMOrc', '52'],
  ['TheIlluminati', '145315'],
  ['OpieOP', '100590'],
  ['PopCorn', '724216'],
  ['GivePLZ', '112291'],
  ['TakeNRG', '112292'],
  ['CurseLit', '116625'],
  ['TwitchUnity', '196892'],
  ['SingsNote', '300116350'],
  ['GlitchCat', '304486301'],
  ['BOP', '301428702'],
])

/** The emote a word turns into in this chat, if it does. Twitch goes first, as it does there. */
function resolve(name: string, emotes: EmoteMap): PickEmote | null {
  const id = TWITCH.get(name) ?? emotes.get(name)?.id
  return id ? { id, name } : null
}

/* -------------------------------------------------------------- most used */

/** How much this device uses each emote, by name. */
export type EmoteUse = Record<string, number>

// Every message makes the earlier ones count a little less, so the favourites
// follow what somebody uses now rather than what they used a year ago.
const FADE = 0.98
const KEEP = 60

export function readUse(): EmoteUse {
  const stored = readPref<unknown>(PREF.chatEmoteUse, {})
  if (typeof stored !== 'object' || stored === null) return {}
  return Object.fromEntries(Object.entries(stored).filter(([, n]) => typeof n === 'number')) as EmoteUse
}

/** Counts the emotes of a message that was sent: once each, however often it says them. */
export function countUse(use: EmoteUse, text: string, emotes: EmoteMap): EmoteUse {
  const names = new Set(text.split(/\s+/).filter((word) => resolve(word, emotes)))
  if (names.size === 0) return use
  const next = new Map(Object.entries(use).map(([name, n]) => [name, n * FADE]))
  for (const name of names) next.set(name, (next.get(name) ?? 0) + 1)
  const kept = Object.fromEntries([...next].sort((a, b) => b[1] - a[1]).slice(0, KEEP))
  writePref(PREF.chatEmoteUse, kept)
  return kept
}

/* --------------------------------------------------------------- the picks */

export interface Picks {
  /** Used on this device, the most used first. */
  mine: PickEmote[]
  popular: PickEmote[]
  /** Everything else this channel has. */
  rest: PickEmote[]
  /** Popular, but only words in this channel. */
  elsewhere: PickEmote[]
}

export function choosePicks(use: EmoteUse, popular: PickEmote[], emotes: EmoteMap): Picks {
  const works = (names: Iterable<string>) =>
    [...names].map((name) => resolve(name, emotes)).filter((emote) => emote !== null)
  const mine = works(Object.keys(use).sort((a, b) => use[b] - use[a]))
  const liked = works(new Set([...popular.map((emote) => emote.name), ...TWITCH.keys()]))
  const shown = new Set(liked.map((emote) => emote.name))
  return {
    mine,
    popular: liked,
    rest: works([...emotes.keys()].filter((name) => !shown.has(name))),
    elsewhere: popular.filter((emote) => !shown.has(emote.name)),
  }
}

/**
 * The emotes on the wheel: the most used, and popular ones while there are not
 * enough of those. One that was there `last` time keeps its place, so that a
 * hand can learn where it is.
 */
export function chooseWheel(picks: Picks, emotes: EmoteMap, last: string[]): PickEmote[] {
  const chosen = new Map<string, PickEmote>()
  for (const emote of [...picks.mine, ...picks.popular]) {
    if (chosen.size === WHEEL_SIZE) break
    // Made to be worn by the emote before it, so nothing by itself.
    if (!emotes.get(emote.name)?.over) chosen.set(emote.name, emote)
  }
  const slots = Array.from({ length: chosen.size }, (_, i) => {
    const kept = chosen.get(last[i])
    if (kept) chosen.delete(last[i])
    return kept
  })
  const fresh = chosen.values()
  return slots.map((kept) => kept ?? (fresh.next().value as PickEmote))
}

/* ----------------------------------------------------------------- writing */

/** Puts an emote where the cursor is, with the spaces it needs to be one. */
export function insertEmote(
  text: string,
  from: number,
  to: number,
  name: string,
): { text: string; caret: number } {
  const before = text.slice(0, from)
  const after = text.slice(to)
  const word = `${before && !/\s$/.test(before) ? ' ' : ''}${name}${/^\s/.test(after) ? '' : ' '}`
  return { text: before + word + after, caret: before.length + word.length }
}

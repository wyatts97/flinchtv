import { memo, useEffect, useMemo, useRef, useState, type PointerEvent as ReactPointerEvent } from 'react'
import { createPortal } from 'react-dom'
import { Smile } from 'lucide-react'
import type { PickEmote, Picks } from '@/lib/emotePicks'
import { emotePicture } from '@/lib/emotes'
import { useMediaQuery } from '@/lib/useMediaQuery'
import { cn } from '@/lib/utils'

/**
 * Emotes for the message being written. A tap on the button opens all of them;
 * holding it opens a wheel of the favourites, to drag to and let go over.
 */

const HOLD_MS = 250
// Further than a finger wobbles during a tap. Dragging off is as good as waiting.
const DRAG_PX = 12

/* The wheel, in px. The emotes sit on a ring; the middle is for changing your mind. */
const WHEEL = 132
const RING = 94
const SLOT = 54
const MIDDLE = 40
// Between the wheel's edge and the finger that opened it, which would hide it.
const GAP = 28
const EDGE = 8

interface Point {
  x: number
  y: number
}

interface OpenWheel {
  emotes: PickEmote[]
  center: Point
  /** Where each emote is, nearest to the button first. */
  angles: number[]
  active: number | null
}

function place(start: Point, emotes: PickEmote[]): OpenWheel {
  // What is left of the page above an on-screen keyboard.
  const view = window.visualViewport
  const left = view?.offsetLeft ?? 0
  const top = view?.offsetTop ?? 0
  const within = (value: number, from: number, size: number) =>
    Math.max(from + WHEEL + EDGE, Math.min(value, from + size - WHEEL - EDGE))
  const center = {
    x: within(start.x, left, view?.width ?? window.innerWidth),
    y: within(start.y - WHEEL - GAP, top, view?.height ?? window.innerHeight),
  }
  const toButton = Math.atan2(start.y - center.y, start.x - center.x)
  const away = (angle: number) => 1 - Math.cos(angle - toButton)
  const angles = emotes
    .map((_, i) => (i / emotes.length) * 2 * Math.PI - Math.PI / 2)
    .sort((a, b) => away(a) - away(b))
  return { emotes, center, angles, active: null }
}

/** The emote in that direction, as long as it is over the wheel and not in the middle. */
function pointedAt(wheel: OpenWheel, start: Point, at: Point): number | null {
  if (Math.hypot(at.x - start.x, at.y - start.y) < DRAG_PX) return null
  const x = at.x - wheel.center.x
  const y = at.y - wheel.center.y
  const distance = Math.hypot(x, y)
  if (distance < MIDDLE || distance > WHEEL + GAP / 2) return null
  const angle = Math.atan2(y, x)
  let best = 0
  wheel.angles.forEach((slot, i) => {
    if (Math.cos(slot - angle) > Math.cos(wheel.angles[best] - angle)) best = i
  })
  return best
}

export function EmoteButton({
  open,
  onToggle,
  wheelEmotes,
  onPick,
}: {
  /** Whether the list of all emotes is showing. */
  open: boolean
  onToggle: () => void
  /** Asked when the button is pressed, so the wheel does not change while it is open. */
  wheelEmotes: () => PickEmote[]
  onPick: (name: string, touch: boolean) => void
}) {
  const button = useRef<HTMLButtonElement>(null)
  const press = useRef<{ pointer: number; start: Point; at: Point; emotes: PickEmote[]; timer: number } | null>(null)
  const [wheel, setWheel] = useState<OpenWheel | null>(null)

  const end = () => {
    window.clearTimeout(press.current?.timer)
    press.current = null
    setWheel(null)
  }
  useEffect(() => () => window.clearTimeout(press.current?.timer), [])

  // Without this, holding a finger down selects text or opens a menu, and the
  // keyboard goes away. React's own touch handlers are not allowed to prevent it.
  useEffect(() => {
    const element = button.current
    const prevent = (event: TouchEvent) => event.preventDefault()
    element?.addEventListener('touchstart', prevent, { passive: false })
    return () => element?.removeEventListener('touchstart', prevent)
  }, [])

  const isOpen = wheel !== null
  useEffect(() => {
    if (!isOpen) return
    const onKey = (event: KeyboardEvent) => {
      if (event.key !== 'Escape') return
      event.stopPropagation()
      end()
    }
    window.addEventListener('keydown', onKey, true)
    return () => window.removeEventListener('keydown', onKey, true)
  }, [isOpen])

  const openWheel = () => {
    const held = press.current
    if (!held) return
    window.clearTimeout(held.timer)
    const placed = place(held.start, held.emotes)
    setWheel({ ...placed, active: pointedAt(placed, held.start, held.at) })
  }

  const onPointerDown = (event: ReactPointerEvent<HTMLButtonElement>) => {
    if (event.button !== 0 || !event.isPrimary) return
    // Whatever came before is over, even if its release never got here.
    end()
    // Moves and the release come here wherever the pointer goes.
    event.currentTarget.setPointerCapture(event.pointerId)
    const emotes = wheelEmotes()
    for (const { id } of emotes) {
      const { src, srcSet } = emotePicture(id, false)
      const image = new Image()
      if (srcSet) image.srcset = srcSet
      image.src = src
    }
    const start = { x: event.clientX, y: event.clientY }
    press.current = {
      pointer: event.pointerId,
      start,
      at: start,
      emotes,
      timer: window.setTimeout(openWheel, HOLD_MS),
    }
  }

  const onPointerMove = (event: ReactPointerEvent) => {
    const held = press.current
    if (!held || held.pointer !== event.pointerId) return
    held.at = { x: event.clientX, y: event.clientY }
    if (wheel) {
      const active = pointedAt(wheel, held.start, held.at)
      if (active !== wheel.active) setWheel({ ...wheel, active })
    } else if (Math.hypot(held.at.x - held.start.x, held.at.y - held.start.y) >= DRAG_PX) {
      openWheel()
    }
  }

  const onPointerUp = (event: ReactPointerEvent) => {
    const held = press.current
    if (!held || held.pointer !== event.pointerId) return
    const index = wheel && pointedAt(wheel, held.start, { x: event.clientX, y: event.clientY })
    end()
    if (!wheel) onToggle()
    else if (index !== null) onPick(wheel.emotes[index].name, event.pointerType === 'touch')
  }

  return (
    <>
      <button
        ref={button}
        type="button"
        aria-label="Emotes"
        title="Emotes (hold for your favourites)"
        aria-expanded={open}
        onPointerDown={onPointerDown}
        onPointerMove={onPointerMove}
        onPointerUp={onPointerUp}
        onPointerCancel={end}
        // The message box keeps the cursor.
        onMouseDown={(event) => event.preventDefault()}
        onContextMenu={(event) => event.preventDefault()}
        // Only from a keyboard or a screen reader: pointers were handled above.
        onClick={(event) => {
          if (event.detail === 0) onToggle()
        }}
        className={cn(
          'grid size-9 shrink-0 touch-none place-items-center rounded-full transition-colors select-none [-webkit-touch-callout:none] hover:bg-white/10 hover:text-white',
          open || wheel ? 'bg-white/18 text-white' : 'text-ink-300',
        )}
      >
        <Smile className="size-5" aria-hidden />
      </button>
      {wheel &&
        // Outside the panel, which clips what it holds - but still inside the
        // player when that is all the screen shows.
        createPortal(<EmoteWheel wheel={wheel} />, document.fullscreenElement ?? document.body)}
    </>
  )
}

function EmoteWheel({ wheel }: { wheel: OpenWheel }) {
  const active = wheel.active === null ? null : wheel.emotes[wheel.active]
  return (
    <div
      // Everything on it is in the list too, which does not need a pointer.
      aria-hidden
      className="pointer-events-none fixed z-[60] rounded-full border border-white/16 bg-[#181228]/95 shadow-[0_18px_60px_rgb(0_0_0/0.65)] select-none motion-safe:animate-[wheel-in_120ms_ease-out]"
      style={{
        left: wheel.center.x - WHEEL,
        top: wheel.center.y - WHEEL,
        width: WHEEL * 2,
        height: WHEEL * 2,
      }}
    >
      {wheel.emotes.map((emote, i) => (
        <div
          key={emote.name}
          className={cn(
            'absolute grid place-items-center rounded-full transition-[transform,background-color] duration-100',
            i === wheel.active ? 'scale-120 bg-twitch-600' : 'bg-white/7',
          )}
          style={{
            width: SLOT,
            height: SLOT,
            left: WHEEL + Math.cos(wheel.angles[i]) * RING - SLOT / 2,
            top: WHEEL + Math.sin(wheel.angles[i]) * RING - SLOT / 2,
          }}
        >
          <Picture emote={emote} className="size-9" />
        </div>
      ))}
      <div className="absolute inset-0 m-auto grid size-28 place-items-center text-center">
        {active ? (
          <span className="max-w-full truncate px-1 text-sm font-semibold text-white">{active.name}</span>
        ) : (
          <span className="px-5 text-xs leading-4 text-ink-400">Drag to an emote</span>
        )}
      </div>
    </div>
  )
}

function Picture({ emote, className }: { emote: PickEmote; className?: string }) {
  const still = useMediaQuery('(prefers-reduced-motion: reduce)')
  return (
    <img
      {...emotePicture(emote.id, still)}
      alt=""
      loading="lazy"
      decoding="async"
      draggable={false}
      className={cn('object-contain', className)}
    />
  )
}

/* ---------------------------------------------------------------- the list */

// The chat around it redraws several times a second, and this can be a thousand pictures.
export const EmotePicker = memo(function EmotePicker({
  picks,
  serviceEmotes,
  onPick,
  onClose,
}: {
  picks: Picks
  serviceEmotes: boolean
  onPick: (name: string, touch: boolean) => void
  onClose: () => void
}) {
  const [query, setQuery] = useState('')
  const search = useRef<HTMLInputElement>(null)
  // On a touch screen this would bring up the keyboard, over the emotes.
  useEffect(() => {
    if (window.matchMedia('(hover: hover) and (pointer: fine)').matches) search.current?.focus()
  }, [])

  const sections = useMemo(() => {
    const wanted = query.trim().toLowerCase()
    const matching = (emotes: PickEmote[]) =>
      wanted ? emotes.filter((emote) => emote.name.toLowerCase().includes(wanted)) : emotes
    return [
      // Searching, one that is also a favourite would show up twice.
      { title: 'Most used', emotes: wanted ? [] : picks.mine.slice(0, 16) },
      { title: 'Popular', emotes: matching(picks.popular) },
      { title: 'More in this channel', emotes: matching(picks.rest) },
      { title: 'Not in this channel, sent as plain words', emotes: matching(picks.elsewhere), faded: true },
    ].filter((section) => section.emotes.length > 0)
  }, [picks, query])

  return (
    <section
      aria-label="Emotes"
      onKeyDown={(event) => {
        if (event.key !== 'Escape') return
        event.stopPropagation()
        onClose()
      }}
      className="overflow-hidden rounded-2xl border border-white/14 bg-black/25"
    >
      <input
        ref={search}
        type="search"
        value={query}
        onChange={(event) => setQuery(event.target.value)}
        onKeyDown={(event) => {
          if (event.key !== 'Enter') return
          // Not the message, which this sits in the form of.
          event.preventDefault()
          const first = sections[0]?.emotes[0]
          if (query.trim() && first && !event.nativeEvent.isComposing) onPick(first.name, false)
        }}
        placeholder="Search emotes"
        aria-label="Search emotes"
        autoCapitalize="off"
        autoComplete="off"
        spellCheck={false}
        className="h-10 w-full border-b border-white/10 bg-transparent px-4 text-sm text-white outline-none placeholder:text-ink-400 focus-visible:ring-0 focus-visible:ring-offset-0 pointer-coarse:text-base"
      />
      <div className="h-56 overflow-y-auto overscroll-contain px-2 pb-2">
        {sections.map((section) => (
          <div key={section.title}>
            <h3 className="px-1 pt-2.5 pb-1 text-xs font-semibold text-ink-300">{section.title}</h3>
            <div className="grid grid-cols-[repeat(auto-fill,minmax(2.75rem,1fr))]">
              {section.emotes.map((emote) => (
                <button
                  key={emote.name}
                  type="button"
                  title={emote.name}
                  aria-label={emote.name}
                  onMouseDown={(event) => event.preventDefault()}
                  onClick={(event) =>
                    onPick(emote.name, (event.nativeEvent as PointerEvent).pointerType === 'touch')
                  }
                  className={cn(
                    'grid h-11 min-w-0 place-items-center rounded-lg hover:bg-white/12',
                    section.faded && 'opacity-45 hover:opacity-100',
                  )}
                >
                  <Picture emote={emote} className="h-7 w-full px-1" />
                </button>
              ))}
            </div>
          </div>
        ))}
        {sections.length === 0 && (
          <p className="px-4 py-8 text-center text-sm text-ink-400">No emote called “{query.trim()}” here.</p>
        )}
        {!serviceEmotes && (
          <p className="px-1 pt-3 text-xs leading-4 text-ink-400">
            7TV, BTTV and FFZ emotes are turned off in the chat options.
          </p>
        )}
      </div>
    </section>
  )
})

import { Check } from 'lucide-react'
import { THEMES, THEME_LABELS, setTheme, useTheme, type Theme } from '@/lib/theme'
import { cn } from '@/lib/utils'

/** The look of the app on this device. Applies at once, like the app icon. */
export function ThemePicker() {
  const selected = useTheme()

  return (
    <div role="radiogroup" aria-label="Look" className="grid gap-3 @xl:grid-cols-2">
      {THEMES.map((theme) => {
        const checked = theme === selected
        const label = THEME_LABELS[theme]
        return (
          <button
            key={theme}
            type="button"
            role="radio"
            aria-checked={checked}
            onClick={() => setTheme(theme)}
            className={cn(
              'flex items-center gap-4 rounded-2xl border p-3 text-left transition-colors',
              checked
                ? 'border-twitch-500 bg-twitch-600/10'
                : 'border-ink-700 hover:border-ink-500 hover:bg-ink-800/60',
            )}
          >
            <Preview theme={theme} />
            <span className="min-w-0 flex-1">
              <span className="block text-sm font-semibold text-white">{label.name}</span>
              <span className="mt-0.5 block text-xs text-ink-400">{label.description}</span>
            </span>
            <span
              aria-hidden
              className={cn(
                'grid size-5 shrink-0 place-items-center rounded-full border',
                checked ? 'border-twitch-500 bg-twitch-600 text-white' : 'border-ink-600',
              )}
            >
              {checked && <Check className="size-3.5" strokeWidth={3} />}
            </span>
          </button>
        )
      })}
    </div>
  )
}

/** A thumbnail of each look: a sidebar and two tiles, drawn in its own style. */
function Preview({ theme }: { theme: Theme }) {
  const glass = theme === 'glass'
  const tile = glass
    ? 'rounded-md border border-white/20 bg-white/15 shadow-[inset_0_1px_0_rgb(255_255_255/0.35)] backdrop-blur-sm'
    : 'rounded-[3px] border border-[#23263a] bg-[#151722]'
  return (
    <span
      aria-hidden
      className="relative flex h-16 w-24 shrink-0 gap-1.5 overflow-hidden rounded-xl p-1.5"
      style={{
        background: glass
          ? 'radial-gradient(70% 70% at 15% 10%, rgb(145 70 255 / 0.85), transparent 70%), radial-gradient(60% 60% at 90% 90%, rgb(47 91 216 / 0.7), transparent 70%), #0c0a18'
          : '#0b0b12',
        boxShadow: 'inset 0 0 0 1px rgb(255 255 255 / 0.08)',
      }}
    >
      <span className={cn('w-5', tile, glass && 'rounded-lg')} />
      <span className="flex flex-1 flex-col gap-1.5">
        <span className={cn('h-6', tile)} />
        <span className={cn('flex-1', tile)} />
      </span>
    </span>
  )
}

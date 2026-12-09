import { Check } from 'lucide-react'
import { APP_ICONS, APP_ICON_LABELS, appIconFiles, setAppIcon, useAppIcon } from '@/lib/appIcon'
import { cn } from '@/lib/utils'

/**
 * The app icon for this device. Takes effect at once - no Save - because it is
 * a preference of this browser, not a server setting.
 */
export function AppIconPicker() {
  const selected = useAppIcon()

  return (
    <div role="radiogroup" aria-label="App icon" className="grid gap-3 @xl:grid-cols-2">
      {APP_ICONS.map((icon) => {
        const checked = icon === selected
        const label = APP_ICON_LABELS[icon]
        return (
          <button
            key={icon}
            type="button"
            role="radio"
            aria-checked={checked}
            onClick={() => setAppIcon(icon)}
            className={cn(
              'flex items-center gap-4 rounded-xl border p-3 text-left transition-colors',
              'focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-twitch-500',
              checked
                ? 'border-twitch-500 bg-twitch-600/10'
                : 'border-ink-700 hover:border-ink-500 hover:bg-ink-800/60',
            )}
          >
            <img
              src={appIconFiles(icon).tile}
              alt=""
              width={64}
              height={64}
              className="size-16 shrink-0 rounded-[22.5%] shadow-lg shadow-black/40"
            />
            <span className="min-w-0 flex-1">
              <span className="block text-sm font-medium text-white">{label.name}</span>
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

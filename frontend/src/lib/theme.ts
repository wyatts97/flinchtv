/**
 * The app's look on this device: liquid glass (the default) or simple tiles.
 *
 * Stored per device like the app icon - a look suits a screen, and a phone
 * that struggles with blur can be simple while the desktop stays glass. Applied
 * as <html data-theme>, which index.html sets before first paint; keep the
 * storage key and default there in step with these.
 */

import { useSyncExternalStore } from 'react'
import { PREF, readEnumPref, writePref } from './prefs'

export const THEMES = ['glass', 'simple'] as const
export type Theme = (typeof THEMES)[number]
export const DEFAULT_THEME: Theme = 'glass'

export const THEME_LABELS: Record<Theme, { name: string; description: string }> = {
  glass: { name: 'Liquid glass', description: 'Frosted, translucent panels over a soft glow.' },
  simple: { name: 'Simple', description: 'Flat, solid tiles. Lightest on older devices.' },
}

const listeners = new Set<() => void>()
let current: Theme = readEnumPref(PREF.theme, DEFAULT_THEME, THEMES)

export function getTheme(): Theme {
  return current
}

export function setTheme(theme: Theme) {
  current = theme
  writePref(PREF.theme, theme)
  document.documentElement.dataset.theme = theme
  for (const listener of listeners) listener()
}

function subscribe(listener: () => void) {
  listeners.add(listener)
  return () => listeners.delete(listener)
}

export function useTheme(): Theme {
  return useSyncExternalStore(subscribe, getTheme)
}

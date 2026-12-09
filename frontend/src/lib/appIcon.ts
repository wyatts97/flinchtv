/**
 * Which app icon this device uses: the tab's favicon, the home-screen icon an
 * install picks up, and the logo in the sidebar.
 *
 * A per-device choice, like the other UI preferences: an icon belongs to the
 * phone or browser it was installed on. Choosing one re-points the page's
 * manifest, apple-touch-icon and favicon links, so "Add to Home Screen" or
 * "Install app" from then on uses it. index.html applies the saved choice with
 * an inline script before anything is fetched, so the tab never flashes the
 * default icon first - keep the file names there in step with these.
 */

import { useSyncExternalStore } from 'react'
import { PREF, readEnumPref, writePref } from './prefs'

export const APP_ICONS = ['purple', 'dark'] as const
export type AppIcon = (typeof APP_ICONS)[number]

export const APP_ICON_LABELS: Record<AppIcon, { name: string; description: string }> = {
  purple: { name: 'Purple', description: 'Twitch purple, glowing out from the middle.' },
  dark: { name: 'Dark', description: 'A dim purple glow on near-black.' },
}

const SUFFIX: Record<AppIcon, string> = { purple: '', dark: '-dark' }
const THEME_COLOR: Record<AppIcon, string> = { purple: '#9146ff', dark: '#08090d' }

/** The icon variant's files, by role. */
export function appIconFiles(icon: AppIcon) {
  const suffix = SUFFIX[icon]
  return {
    manifest: `/manifest${suffix}.webmanifest`,
    svg: `/favicon${suffix}.svg`,
    ico: `/favicon${suffix}.ico`,
    appleTouch: `/apple-touch-icon${suffix}.png`,
    tile: `/icon${suffix}-192.png`,
  }
}

const listeners = new Set<() => void>()
let current: AppIcon = readEnumPref(PREF.appIcon, 'purple', APP_ICONS)

function setHref(id: string, href: string) {
  const link = document.getElementById(id) as HTMLLinkElement | null
  if (link && link.getAttribute('href') !== href) link.setAttribute('href', href)
}

function applyToDocument(icon: AppIcon) {
  const files = appIconFiles(icon)
  setHref('app-manifest', files.manifest)
  setHref('app-icon-svg', files.svg)
  setHref('app-icon-ico', files.ico)
  setHref('app-apple-touch-icon', files.appleTouch)
  document.querySelector('meta[name="theme-color"]')?.setAttribute('content', THEME_COLOR[icon])
}

export function getAppIcon(): AppIcon {
  return current
}

export function setAppIcon(icon: AppIcon) {
  current = icon
  writePref(PREF.appIcon, icon)
  applyToDocument(icon)
  for (const listener of listeners) listener()
}

function subscribe(listener: () => void) {
  listeners.add(listener)
  return () => listeners.delete(listener)
}

export function useAppIcon(): AppIcon {
  return useSyncExternalStore(subscribe, getAppIcon)
}

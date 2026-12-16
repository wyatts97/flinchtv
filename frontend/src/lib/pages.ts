import { lazy, type ComponentType } from 'react'

/**
 * Each page is its own chunk, so opening one does not mean downloading and
 * parsing the others first. The page being opened is requested straight away,
 * and the rest once the browser is idle, so moving between them never waits.
 */

type Load = () => Promise<{ default: ComponentType }>

const LOADERS = {
  dashboard: () => import('@/pages/Dashboard'),
  watch: () => import('@/pages/Watch'),
  channels: () => import('@/pages/Channels'),
  vods: () => import('@/pages/Vods'),
  jobs: () => import('@/pages/Jobs'),
  settings: () => import('@/pages/Settings'),
  setup: () => import('@/pages/Setup'),
  login: () => import('@/pages/Login'),
} satisfies Record<string, Load>

type PageName = keyof typeof LOADERS

const RELOADED_AT = 'flinchtv.reloadedAt'
const RELOAD_AGAIN_MS = 30_000

/**
 * FlinchTV was updated while this tab was open: the chunk it knows about is
 * gone. A reload picks up the new build - once, so that a server that is down
 * shows its error instead of reloading forever.
 */
function reloadForUpdate(error: unknown): Promise<never> {
  const last = Number(sessionStorage.getItem(RELOADED_AT) ?? 0)
  if (Date.now() - last < RELOAD_AGAIN_MS) throw error
  sessionStorage.setItem(RELOADED_AT, String(Date.now()))
  window.location.reload()
  return new Promise(() => undefined)
}

const page = (load: Load) => lazy(() => load().catch(reloadForUpdate))

export const Dashboard = page(LOADERS.dashboard)
export const Watch = page(LOADERS.watch)
export const Channels = page(LOADERS.channels)
export const Vods = page(LOADERS.vods)
export const Jobs = page(LOADERS.jobs)
export const Settings = page(LOADERS.settings)
export const Setup = page(LOADERS.setup)
export const Login = page(LOADERS.login)

const preload = (name: PageName) => void LOADERS[name]().catch(() => undefined)

/** Request the page this tab was opened on, without waiting for React. */
export function preloadCurrentPage() {
  const first = window.location.pathname.split('/')[1] || 'dashboard'
  if (first in LOADERS) preload(first as PageName)
}

/** Request every other page, once nothing more urgent is going on. */
export function preloadOtherPages(): () => void {
  const connection = (navigator as { connection?: { saveData?: boolean } }).connection
  if (connection?.saveData) return () => undefined
  const run = () => {
    for (const name of ['watch', 'channels', 'vods', 'jobs', 'settings', 'dashboard'] as const) preload(name)
  }
  // Safari has no requestIdleCallback.
  if (!('requestIdleCallback' in window)) {
    const timer = setTimeout(run, 2_000)
    return () => clearTimeout(timer)
  }
  const handle = window.requestIdleCallback(run, { timeout: 5_000 })
  return () => window.cancelIdleCallback(handle)
}

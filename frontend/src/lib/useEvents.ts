import { useEffect, useRef, useState } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import type { AppEvent } from './types'

// Which cached answers each event makes out of date.
const STALE: Partial<Record<string, readonly string[]>> = {
  // The watch page starts playback by itself when its channel goes live.
  'channel.live': ['channels', 'dashboard', 'watch'],
  'channel.offline': ['channels', 'dashboard', 'watch'],
  'channel.updated': ['channels', 'dashboard', 'watch'],
  'channels.changed': ['channels', 'dashboard', 'watch'],
  'vods.synced': ['vods', 'dashboard'],
  'vod.progress': ['vods', 'dashboard'],
  'library.published': ['channels'],
  'job.started': ['jobs', 'dashboard'],
  'job.finished': ['jobs', 'dashboard'],
  'job.failed': ['jobs', 'dashboard'],
  log: ['dashboard'],
}

// A sync reports dozens of things at once. The first is acted on immediately;
// what follows within this long is refetched together, instead of each event
// cancelling the request the one before it started.
const COALESCE_MS = 500

/**
 * Subscribes to the backend SSE feed and invalidates the relevant React Query
 * caches so the UI reflects worker activity without polling.
 */
export function useEventStream(enabled: boolean) {
  const queryClient = useQueryClient()
  const [connected, setConnected] = useState(false)
  const retry = useRef<number>(0)

  useEffect(() => {
    if (!enabled) return

    let source: EventSource | null = null
    let timer: number | undefined
    let closed = false

    const pending = new Set<string>()
    let flushTimer: number | undefined
    const flush = () => {
      flushTimer = undefined
      if (pending.size === 0) return
      const keys = [...pending]
      pending.clear()
      flushTimer = window.setTimeout(flush, COALESCE_MS)
      for (const key of keys) void queryClient.invalidateQueries({ queryKey: [key] })
    }

    const connect = () => {
      if (closed) return
      source = new EventSource('/api/events')

      source.onopen = () => {
        setConnected(true)
        retry.current = 0
      }

      source.onmessage = (message) => {
        let event: AppEvent
        try {
          event = JSON.parse(message.data)
        } catch {
          return
        }
        for (const key of STALE[event.type] ?? []) pending.add(key)
        if (flushTimer === undefined) flush()
      }

      source.onerror = () => {
        setConnected(false)
        source?.close()
        source = null
        if (closed) return
        retry.current = Math.min(retry.current + 1, 6)
        timer = window.setTimeout(connect, 1000 * 2 ** retry.current)
      }
    }

    connect()

    return () => {
      closed = true
      window.clearTimeout(timer)
      window.clearTimeout(flushTimer)
      source?.close()
      setConnected(false)
    }
  }, [enabled, queryClient])

  return { connected }
}

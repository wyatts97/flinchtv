import { memo, useCallback, useEffect, useRef, useState, type ReactNode, type RefObject } from 'react'
import { useQuery } from '@tanstack/react-query'
// The light build: no alternate audio, subtitles or DRM, none of which a live
// channel has, and a third less to download.
import Hls, { type ErrorData } from 'hls.js/light'
import hlsWorkerUrl from 'hls.js/dist/hls.worker.js?url'
import {
  Loader2,
  Maximize,
  MessageSquare,
  MessageSquareOff,
  Minimize,
  Pause,
  PictureInPicture2,
  Play,
  RectangleHorizontal,
  RotateCw,
  ShieldCheck,
  Shrink,
  Volume2,
  VolumeX,
} from 'lucide-react'
import { api, watchPlaylistUrl } from '@/lib/api'
import { PREF, readEnumPref, readPref, writePref } from '@/lib/prefs'
import { isIos, isIpad } from '@/lib/push'
import type { WatchMode } from '@/lib/types'

// Full quality, with ad breaks switched to a clean copy of the stream. The
// 360p "adfree" source is no longer offered: breaks are covered at full
// quality now, so it only ever made the picture worse.
const MODE: WatchMode = 'bridged'
import { useUiState } from '@/lib/uiState'
import { cn } from '@/lib/utils'

/**
 * The built-in live player.
 *
 * hls.js plays the playlist FlinchTV's session engine produces for the browser:
 * full quality, with an ad break covered by a clean copy of the stream (a short
 * 360p bridge, then a full-quality backup). Everything that made Jellyfin's
 * ffmpeg freeze - a resolution change mid-stream, a discontinuity - is ordinary
 * input here.
 *
 * Recovery is layered, cheapest first: hls.js's own retries, then
 * `startLoad()` / `recoverMediaError()`, then a full rebuild of the source.
 * A watchdog covers the case none of those see - the clock simply stops - by
 * seeking to the live edge and, if that does not help, rebuilding.
 *
 * None of that recovery may outrank the viewer. A pause from anywhere - the
 * button, the lock screen or Control Center, a headset - sticks until the
 * viewer plays again, through every rebuild. Before this, the watchdog read a
 * lock-screen pause as a stall and resumed it a second and a half later.
 */

// Stall recovery, cheapest first. A pause/play nudge fixes most stalls and is
// invisible, so it comes early; seeking to the live edge loses whatever was
// buffered; a rebuild costs a reconnect. Modelled on VAFT's buffering monitor,
// which samples this often and nudges rather than reloading.
const STALL_SAMPLE_MS = 500
const STALL_NUDGE_MS = 1_500
const STALL_SEEK_MS = 6_000
const STALL_REBUILD_MS = 15_000
// A nudge that did not help must not be repeated every sample.
const STALL_NUDGE_REPEAT_MS = 5_000
// Stuck at the end of one buffered range with the next one just ahead: the seam
// between two sources left a hole. hls.js only jumps holes up to maxBufferHole
// on its own, so a wider one stalled until the seek below - ten seconds of a
// frozen picture with the clean stream already buffered past it.
const STALL_SKIP_MS = 1_000
const STALL_SKIP_MAX_GAP_S = 6
// During a break the source is being switched underneath the player, and a
// nudge mid-switch fights it. Give a break longer before intervening.
const AD_BREAK_GRACE_MS = 4_000
const MAX_NETWORK_RETRIES = 6
// The controls go this long after the viewer last did anything with the player,
// and at once when the mouse leaves it.
const CONTROLS_HIDE_MS = 3_000

// A break no clean source could cover is served as our own hold segments,
// which are black. Rather than show that black, the player keeps the last frame
// of the stream on screen - dimmed, so it reads as a pause rather than a
// freeze - until real content plays again. Detected per fragment as hls.js
// plays it, not from the status poll: the player runs seconds behind the
// server, and the poll would put the cover up and take it down early.
const HOLD_FRAGMENT = /\/hold\?seq=\d+/
// How often the last frame is copied aside, and at what width at most: it is
// shown blurred, so a full-resolution copy would be wasted work.
const FREEZE_FRAME_SAMPLE_MS = 1_000
const FREEZE_FRAME_MAX_WIDTH = 960

// iPhone and iPad: a home-screen app closed from the app switcher can keep
// playing with nothing on screen, and the page cannot tell that apart from
// being in the background. So on iOS the stream stops whenever the player
// leaves the screen, picture-in-picture aside, and reloads at the live edge on
// return. Elsewhere a background tab keeps playing, as it always has.
const STOP_OFF_SCREEN = isIos()
// The page is not always told it went off screen, but it stops being drawn.
// Well past WebKit's slowest throttled frame rate (one every 10s, under thermal
// pressure), so a hot iPad still drawing is never mistaken for a closed app.
const OFF_SCREEN_SAMPLE_MS = 1_000
const OFF_SCREEN_NO_FRAME_MS = 15_000
// Returning to the app from picture-in-picture still reads as hidden for a beat.
const PIP_EXIT_SETTLE_MS = 500

// In seconds, not segment counts: Twitch declares a 6s target duration for 2s
// segments, so "3 target durations" would put the player 18s behind live.
// Sized for an ad break covered from the channel's recording, which is written
// ten seconds at a time: at 8s the buffer ran dry as each one landed.
const LIVE_SYNC_SECONDS = 12
const LIVE_MAX_LATENCY_SECONDS = 30

// Live playlists are cheap and the server answers a slow render with 503 +
// Retry-After rather than making the player wait, so retry them generously.
const PLAYLIST_POLICY = {
  default: {
    maxTimeToFirstByteMs: 10_000,
    maxLoadTimeMs: 20_000,
    timeoutRetry: { maxNumRetry: 4, retryDelayMs: 0, maxRetryDelayMs: 0 },
    errorRetry: { maxNumRetry: 8, retryDelayMs: 1_000, maxRetryDelayMs: 8_000 },
  },
}

/** Chat in full screen: over the picture, beside it, or not at all. */
export type FullscreenChat = 'float' | 'panel' | 'off'
const FULLSCREEN_CHAT: readonly { id: FullscreenChat; label: string }[] = [
  { id: 'float', label: 'Float' },
  { id: 'panel', label: 'Panel' },
  { id: 'off', label: 'Off' },
]

type Phase = 'loading' | 'playing' | 'buffering' | 'error'

type WebkitVideo = HTMLVideoElement & {
  webkitEnterFullscreen?: () => void
  webkitPresentationMode?: string
}

function inPictureInPicture(video: HTMLVideoElement): boolean {
  return (
    document.pictureInPictureElement === video ||
    (video as WebkitVideo).webkitPresentationMode === 'picture-in-picture'
  )
}

/** `1080p60`, the way Twitch and every other player spell a rendition. */
function levelLabel(level: { height?: number; bitrate?: number; attrs?: Record<string, string> }): string {
  if (!level.height) return `${Math.round((level.bitrate ?? 0) / 1000)}k`
  const fps = Number(level.attrs?.['FRAME-RATE'])
  return `${level.height}p${Number.isFinite(fps) && fps >= 50 ? '60' : ''}`
}

/** Start of the next buffered range, when nothing playable lies between here and it. */
function bufferedPastHole(video: HTMLVideoElement): number | null {
  const now = video.currentTime
  const ranges = video.buffered
  for (let i = 0; i < ranges.length; i++) {
    if (ranges.start(i) <= now) continue
    const playableUntil = i > 0 ? ranges.end(i - 1) : now
    return playableUntil - now < 0.5 ? ranges.start(i) : null
  }
  return null
}

export const LivePlayer = memo(function LivePlayer({
  login,
  title,
  poster,
  onOffline,
  chatOpen,
  onToggleChat,
  renderChat,
}: {
  login: string
  /** Shown on the lock screen and in Control Center. */
  title?: string
  poster?: string
  onOffline?: () => void
  /** Theater mode hides the page's own chat button, so the player offers one. */
  chatOpen?: boolean
  onToggleChat?: () => void
  /** Draws chat for full screen, where the page's own panel is out of sight. */
  renderChat?: (mode: 'float' | 'panel') => ReactNode
}) {
  const containerRef = useRef<HTMLDivElement>(null)
  const videoRef = useRef<HTMLVideoElement>(null)
  const hlsRef = useRef<Hls | null>(null)
  // The viewer paused, by any means. Nothing but the viewer clears it.
  const userPaused = useRef(false)
  // The player left the screen and its source was released (see STOP_OFF_SCREEN).
  const [offScreen, setOffScreen] = useState(() => STOP_OFF_SCREEN && document.hidden)
  const offScreenRef = useRef(offScreen)
  const resumeOnReturn = useRef(false)
  // Kept in a ref so a new callback identity never tears the source down.
  const onOfflineRef = useRef(onOffline)
  onOfflineRef.current = onOffline

  const [generation, setGeneration] = useState(0)
  const [phase, setPhase] = useState<Phase>('loading')
  const [error, setError] = useState<string | null>(null)
  const [paused, setPaused] = useState(false)
  const [muted, setMuted] = useState<boolean>(() => readPref(PREF.muted, false))
  const [volume, setVolume] = useState<number>(() => readPref(PREF.volume, 1))
  const [needsUnmute, setNeedsUnmute] = useState(false)
  const [height, setHeight] = useState<number | null>(null)
  const [nativeFullscreen, setNativeFullscreen] = useState(false)
  // Filling the app's window instead (see toggleFullscreen).
  const [filling, setFilling] = useState(false)
  const fullscreen = nativeFullscreen || filling
  const [controlsVisible, setControlsVisible] = useState(true)
  // Follows the page's chat until the viewer picks something for full screen.
  const [chatPick, setChatPick] = useState<FullscreenChat | null>(() => {
    const stored = readEnumPref<FullscreenChat | 'auto'>(PREF.chatFullscreen, 'auto', ['float', 'panel', 'off'])
    return stored === 'auto' ? null : stored
  })
  const chatMode: FullscreenChat =
    fullscreen && renderChat ? (chatPick ?? (chatOpen ? 'float' : 'off')) : 'off'
  // Renditions hls.js found, plus which one is playing (-1 is auto).
  const [levels, setLevels] = useState<{ index: number; label: string }[]>([])
  const [currentLevel, setCurrentLevel] = useState(-1)
  const { theater, setTheater } = useUiState()
  // Playing one of our hold segments (see HOLD_FRAGMENT), and the last frame
  // of real content to show over it.
  const [onHold, setOnHold] = useState(false)
  const onHoldRef = useRef(false)
  const freezeRef = useRef<HTMLCanvasElement>(null)
  const [hasFreezeFrame, setHasFreezeFrame] = useState(false)

  const rebuild = useCallback(() => setGeneration((g) => g + 1), [])
  // Survives rebuilds, so a stream that keeps failing eventually says so.
  const networkRetries = useRef(0)
  useEffect(() => {
    networkRetries.current = 0
    // Picking a source is asking to watch it.
    userPaused.current = false
  }, [login])

  const status = useQuery({
    queryKey: ['watch-status', login, MODE],
    queryFn: () => api.watchStatus(login, MODE),
    refetchInterval: 2_000,
    enabled: phase === 'playing' || phase === 'buffering',
  })

  // Read by the stall watchdog, which treats a break more patiently than an
  // ordinary stall: the source is being switched underneath the player.
  const inAdBreak = useRef(false)
  const wasInAdBreak = useRef(false)
  // Breaks covered since this stream opened, for the ad status in the controls.
  const [breaksSkipped, setBreaksSkipped] = useState(0)
  useEffect(() => setBreaksSkipped(0), [login])
  useEffect(() => {
    const active = status.data?.in_ad_break ?? false
    inAdBreak.current = active
    if (active && !wasInAdBreak.current) setBreaksSkipped((n) => n + 1)
    if (wasInAdBreak.current && !active) {
      // The break is over. Switching sources costs a little latency each time;
      // if it added up, rejoin the live edge rather than drifting behind.
      const video = videoRef.current
      const edge = hlsRef.current?.liveSyncPosition
      if (video && edge && video.currentTime < edge - LIVE_MAX_LATENCY_SECONDS) {
        video.currentTime = edge
      }
    }
    wasInAdBreak.current = active
  }, [status.data?.in_ad_break])

  // ------------------------------------------------------------ source setup
  useEffect(() => {
    const video = videoRef.current
    if (!video) return
    const src = watchPlaylistUrl(login, MODE)
    let disposed = false
    let lastMediaRecovery = 0
    let retryTimer: number | undefined

    setPhase('loading')
    setError(null)
    setHeight(null)
    setLevels([])
    // Released while off screen; set up again when the player is back on it.
    if (offScreen) return

    const start = () => {
      if (disposed) return
      video.muted = readPref(PREF.muted, false)
      video.volume = readPref(PREF.volume, 1)
      // A rebuild reloads the source; it does not overrule a pause.
      if (userPaused.current) return
      video.play().catch((err: unknown) => {
        // Autoplay with sound was refused; muted autoplay is always allowed.
        // Any other refusal - a pause or a reload got there first - is not a
        // cue to start playing anyway.
        if (disposed || userPaused.current || (err as DOMException | null)?.name !== 'NotAllowedError') return
        video.muted = true
        setMuted(true)
        setNeedsUnmute(true)
        video.play().catch(() => setPaused(true))
      })
    }

    if (Hls.isSupported()) {
      const hls = new Hls({
        enableWorker: true,
        // Without a path the module build has no worker to start, and quietly
        // takes every segment apart on the page's own thread.
        workerPath: hlsWorkerUrl,
        lowLatencyMode: false,
        liveSyncDuration: LIVE_SYNC_SECONDS,
        liveMaxLatencyDuration: LIVE_MAX_LATENCY_SECONDS,
        maxLiveSyncPlaybackRate: 1.1,
        backBufferLength: 30,
        // Let hls.js jump the small gaps a source switch can leave before the
        // watchdog below ever sees them as a stall.
        maxBufferHole: 0.5,
        nudgeMaxRetry: 8,
        manifestLoadPolicy: PLAYLIST_POLICY,
        playlistLoadPolicy: PLAYLIST_POLICY,
        // Every url in the playlist is either same-origin (cookie auth) or a
        // Twitch CDN edge that answers `Access-Control-Allow-Origin: *`.
        xhrSetup: (xhr) => {
          xhr.withCredentials = false
        },
      })
      hlsRef.current = hls
      // Safari's ManagedMediaSource needs remote playback off or an AirPlay source.
      if (!('MediaSource' in window) && 'ManagedMediaSource' in window) {
        video.disableRemotePlayback = true
      }

      hls.on(Hls.Events.MANIFEST_PARSED, () => {
        setLevels(hls.levels.map((level, index) => ({ index, label: levelLabel(level) })))
        setCurrentLevel(hls.currentLevel)
        start()
      })
      hls.on(Hls.Events.LEVEL_SWITCHED, (_event, data) => setCurrentLevel(data.level))
      hls.on(Hls.Events.FRAG_CHANGED, (_event, data) => {
        const hold = HOLD_FRAGMENT.test(data.frag.url)
        if (hold !== onHoldRef.current) {
          onHoldRef.current = hold
          setOnHold(hold)
        }
      })
      hls.on(Hls.Events.FRAG_BUFFERED, () => {
        networkRetries.current = 0
      })
      hls.on(Hls.Events.ERROR, (_event, data: ErrorData) => {
        if (disposed) return
        if (!data.fatal) return
        const code = data.response?.code
        if (data.type === Hls.ErrorTypes.NETWORK_ERROR) {
          if (code === 404 || code === 409) {
            setPhase('error')
            setError(code === 404 ? 'This channel is not tracked.' : 'Live playback is disabled for this channel.')
            return
          }
          if (code === 401) {
            setPhase('error')
            setError('Your session expired - sign in again.')
            return
          }
          networkRetries.current += 1
          if (networkRetries.current > MAX_NETWORK_RETRIES) {
            setPhase('error')
            setError(code === 503 ? 'The stream is unavailable - the channel may have gone offline.' : 'Lost connection to the stream.')
            if (code === 503) onOfflineRef.current?.()
            return
          }
          // hls.js's own retries are spent; start over with a fresh instance
          // (a failed manifest cannot be revived with startLoad()).
          setPhase('buffering')
          const delay = Math.min(1000 * 2 ** (networkRetries.current - 1), 10_000)
          retryTimer = window.setTimeout(() => {
            if (!disposed) rebuild()
          }, delay)
          return
        }
        if (data.type === Hls.ErrorTypes.MEDIA_ERROR) {
          const now = Date.now()
          if (now - lastMediaRecovery > 3_000) {
            lastMediaRecovery = now
            hls.recoverMediaError()
          } else {
            // Recovering twice in a row did not help: the usual culprit is an
            // audio codec change at a source switch.
            lastMediaRecovery = now
            hls.swapAudioCodec()
            hls.recoverMediaError()
          }
          return
        }
        rebuild()
      })

      hls.loadSource(src)
      hls.attachMedia(video)
    } else if (video.canPlayType('application/vnd.apple.mpegurl')) {
      // Old iOS without any Media Source: native HLS, driven by the browser.
      video.src = src
      video.addEventListener('loadedmetadata', start, { once: true })
    } else {
      setPhase('error')
      setError('This browser cannot play HLS video.')
    }

    return () => {
      disposed = true
      window.clearTimeout(retryTimer)
      onHoldRef.current = false
      setOnHold(false)
      hlsRef.current?.destroy()
      hlsRef.current = null
      video.removeAttribute('src')
      video.load()
    }
  }, [login, generation, rebuild, offScreen])

  // ------------------------------------------------------ freeze frame
  // Copies the picture aside once a second while real content plays, so a
  // hold has a frame of this stream to show instead of black.
  useEffect(() => {
    setHasFreezeFrame(false)
    const video = videoRef.current
    const canvas = freezeRef.current
    if (!video || !canvas) return
    const context = canvas.getContext('2d')
    if (!context) return
    let captured = false
    const timer = window.setInterval(() => {
      if (onHoldRef.current || video.paused || video.readyState < 2 || !video.videoWidth) return
      const scale = Math.min(1, FREEZE_FRAME_MAX_WIDTH / video.videoWidth)
      const width = Math.round(video.videoWidth * scale)
      const height = Math.round(video.videoHeight * scale)
      try {
        if (canvas.width !== width || canvas.height !== height) {
          canvas.width = width
          canvas.height = height
        }
        context.drawImage(video, 0, 0, width, height)
      } catch {
        // A picture the page may not read; there is simply no freeze frame.
        window.clearInterval(timer)
        return
      }
      if (!captured) {
        captured = true
        setHasFreezeFrame(true)
      }
    }, FREEZE_FRAME_SAMPLE_MS)
    return () => window.clearInterval(timer)
  }, [login])

  // ------------------------------------------------------ media element state
  useEffect(() => {
    const video = videoRef.current
    if (!video) return
    const onPlaying = () => {
      setPhase('playing')
      setPaused(false)
    }
    const onWaiting = () => setPhase((p) => (p === 'error' ? p : 'buffering'))
    const onPause = () => {
      // Not `true`: the stall nudge has resumed by now, and calling that a pause
      // would flash the controls up.
      setPaused(video.paused)
      // Whatever paused it - our button, the lock screen, Control Center, a
      // headset, the picture-in-picture window - meant it. Two pauses are not
      // anyone's: the stall nudge, which has already resumed by the time this
      // runs, and a source being torn down, which leaves no media behind.
      if (video.paused && video.readyState > 0) userPaused.current = true
    }
    const onPlay = () => {
      setPaused(false)
      // Only the viewer plays a video the viewer paused (see start()).
      userPaused.current = false
    }
    const onResize = () => setHeight(video.videoHeight || null)
    const onVolume = () => {
      setMuted(video.muted)
      setVolume(video.volume)
    }
    video.addEventListener('playing', onPlaying)
    video.addEventListener('waiting', onWaiting)
    video.addEventListener('pause', onPause)
    video.addEventListener('play', onPlay)
    video.addEventListener('resize', onResize)
    video.addEventListener('volumechange', onVolume)
    return () => {
      video.removeEventListener('playing', onPlaying)
      video.removeEventListener('waiting', onWaiting)
      video.removeEventListener('pause', onPause)
      video.removeEventListener('play', onPlay)
      video.removeEventListener('resize', onResize)
      video.removeEventListener('volumechange', onVolume)
    }
  }, [])

  // ------------------------------------------------------------ off screen
  // iOS only (see STOP_OFF_SCREEN). Leaving stops the sound at once and drops
  // the stream; React then releases the source, and setup declines to rebuild
  // it - whatever asks, a network retry included - until the player is back.
  useEffect(() => {
    if (!STOP_OFF_SCREEN) return
    const video = videoRef.current
    if (!video) return
    let lastFrame = performance.now()
    let pipTimer: number | undefined

    const leave = () => {
      if (offScreenRef.current || inPictureInPicture(video)) return
      resumeOnReturn.current = !video.paused && !userPaused.current
      video.pause()
      hlsRef.current?.stopLoad()
      offScreenRef.current = true
      setOffScreen(true)
    }
    const back = () => {
      if (!offScreenRef.current || document.hidden) return
      // Our own pause on the way out read as the viewer's; undo just that one.
      if (resumeOnReturn.current) userPaused.current = false
      resumeOnReturn.current = false
      offScreenRef.current = false
      setOffScreen(false)
    }
    const onVisibility = () => {
      if (document.hidden) return leave()
      // Frames were not expected while hidden; start counting afresh.
      lastFrame = performance.now()
      back()
    }
    const onPipChange = () => {
      window.clearTimeout(pipTimer)
      pipTimer = window.setTimeout(() => {
        if (document.hidden) leave()
      }, PIP_EXIT_SETTLE_MS)
    }

    // Covers the page that is never told it went off screen: nothing has been
    // drawn for far longer than any throttling explains, so nobody is watching.
    const timer = window.setInterval(() => {
      requestAnimationFrame(() => {
        lastFrame = performance.now()
      })
      if (document.hidden || performance.now() - lastFrame > OFF_SCREEN_NO_FRAME_MS) leave()
      else back()
    }, OFF_SCREEN_SAMPLE_MS)

    document.addEventListener('visibilitychange', onVisibility)
    window.addEventListener('pagehide', leave)
    window.addEventListener('pageshow', onVisibility)
    video.addEventListener('leavepictureinpicture', onPipChange)
    video.addEventListener('webkitpresentationmodechanged', onPipChange)
    return () => {
      window.clearInterval(timer)
      window.clearTimeout(pipTimer)
      document.removeEventListener('visibilitychange', onVisibility)
      window.removeEventListener('pagehide', leave)
      window.removeEventListener('pageshow', onVisibility)
      video.removeEventListener('leavepictureinpicture', onPipChange)
      video.removeEventListener('webkitpresentationmodechanged', onPipChange)
    }
  }, [])

  // ----------------------------------------------------------- stall watchdog
  // The clock stopping is the one failure hls.js cannot report: no error fires,
  // the player simply stops. Escalates only as far as it has to.
  useEffect(() => {
    let lastTime = -1
    let lastBuffered = -1
    let lastAdvance = Date.now()
    let lastNudge = 0
    let seeked = false

    const bufferedEnd = (video: HTMLVideoElement) =>
      video.buffered.length ? video.buffered.end(video.buffered.length - 1) : 0

    const timer = window.setInterval(() => {
      const video = videoRef.current
      if (!video) return
      const hls = hlsRef.current

      // A paused, hidden or not-yet-started player is not stalled.
      if (userPaused.current || document.hidden || video.readyState === 0) {
        lastAdvance = Date.now()
        lastTime = video.currentTime
        return
      }

      const buffered = bufferedEnd(video)
      if (video.currentTime !== lastTime || buffered !== lastBuffered) {
        // Either the picture or the buffer moved: not stuck.
        lastTime = video.currentTime
        lastBuffered = buffered
        lastAdvance = Date.now()
        seeked = false
        return
      }

      const stuckFor = Date.now() - lastAdvance
      const pastHole = bufferedPastHole(video)
      if (
        stuckFor > STALL_SKIP_MS &&
        pastHole !== null &&
        pastHole - video.currentTime < STALL_SKIP_MAX_GAP_S
      ) {
        // No ad-break grace: this is the one stall a break makes likelier.
        lastAdvance = Date.now()
        video.currentTime = pastHole + 0.1
        void video.play().catch(() => undefined)
        return
      }
      const grace = inAdBreak.current ? AD_BREAK_GRACE_MS : 0
      if (stuckFor > STALL_REBUILD_MS + grace) {
        lastAdvance = Date.now()
        seeked = false
        rebuild()
      } else if (stuckFor > STALL_SEEK_MS + grace && !seeked) {
        // The nudge did not help: give up the buffer and rejoin at the edge.
        seeked = true
        const edge =
          hls?.liveSyncPosition ??
          (video.seekable.length ? video.seekable.end(video.seekable.length - 1) - 3 : null)
        if (edge !== null && edge !== undefined && Number.isFinite(edge)) video.currentTime = edge
        void video.play().catch(() => undefined)
      } else if (
        stuckFor > STALL_NUDGE_MS + grace &&
        Date.now() - lastNudge > STALL_NUDGE_REPEAT_MS
      ) {
        // The cheap fix, and the one that resolves most stalls: a pause/play
        // makes the browser re-evaluate the buffer without losing it.
        lastNudge = Date.now()
        video.pause()
        void video.play().catch(() => undefined)
      }
    }, STALL_SAMPLE_MS)
    return () => window.clearInterval(timer)
  }, [rebuild])

  // ------------------------------------------------------------ fullscreen
  useEffect(() => {
    const onChange = () => setNativeFullscreen(document.fullscreenElement === containerRef.current)
    document.addEventListener('fullscreenchange', onChange)
    return () => document.removeEventListener('fullscreenchange', onChange)
  }, [])
  // The page behind must not scroll while the player covers it.
  useEffect(() => {
    if (!filling) return
    const root = document.documentElement
    const before = root.style.overflow
    root.style.overflow = 'hidden'
    return () => {
      root.style.overflow = before
    }
  }, [filling])

  // ------------------------------------------------------------- actions
  const play = useCallback(() => {
    const video = videoRef.current
    if (!video) return
    userPaused.current = false
    if (offScreenRef.current) {
      // The source was released: setting it up again starts at the live edge.
      resumeOnReturn.current = false
      offScreenRef.current = false
      setOffScreen(false)
      return
    }
    // Resuming a live stream from a pause means rejoining at the live edge.
    const edge = hlsRef.current?.liveSyncPosition
    if (edge && video.currentTime < edge - 10) video.currentTime = edge
    void video.play().catch(() => undefined)
  }, [])

  const pause = useCallback(() => {
    userPaused.current = true
    videoRef.current?.pause()
  }, [])

  const togglePlay = useCallback(() => {
    if (videoRef.current?.paused) play()
    else pause()
  }, [play, pause])

  const retry = useCallback(() => {
    userPaused.current = false
    rebuild()
  }, [rebuild])

  // The lock screen, Control Center and headset buttons. Without handlers the
  // browser pauses the element itself, which onPause honours as well; with
  // them the intent is explicit, and the lock screen names the channel.
  useEffect(() => {
    if (!('mediaSession' in navigator)) return
    const session = navigator.mediaSession
    if (typeof MediaMetadata !== 'undefined') {
      session.metadata = new MediaMetadata({
        title: title ?? login,
        artist: 'FlinchTV',
        artwork: poster ? [{ src: new URL(poster, window.location.href).href }] : [],
      })
    }
    const handlers: [MediaSessionAction, MediaSessionActionHandler][] = [
      ['play', play],
      ['pause', pause],
      ['stop', pause],
    ]
    for (const [action, handler] of handlers) {
      try {
        session.setActionHandler(action, handler)
      } catch {
        /* this browser does not offer the action */
      }
    }
    return () => {
      for (const [action] of handlers) {
        try {
          session.setActionHandler(action, null)
        } catch {
          /* never set */
        }
      }
      session.metadata = null
    }
  }, [login, title, poster, play, pause])

  const toggleMute = useCallback(() => {
    const video = videoRef.current
    if (!video) return
    video.muted = !video.muted
    if (!video.muted && video.volume === 0) video.volume = 0.5
    setNeedsUnmute(false)
    writePref(PREF.muted, video.muted)
  }, [])

  const changeVolume = useCallback((value: number) => {
    const video = videoRef.current
    if (!video) return
    video.volume = value
    video.muted = value === 0
    setNeedsUnmute(false)
    writePref(PREF.volume, value)
    writePref(PREF.muted, video.muted)
  }, [])

  const jumpToLive = useCallback(() => {
    const video = videoRef.current
    const edge = hlsRef.current?.liveSyncPosition
    if (video && edge) video.currentTime = edge
  }, [])

  // An iPad app opened from the home screen can only put a bare video in full
  // screen, in Apple's player: no chat, none of our controls. There is no
  // browser around it either, so filling its window comes to the same thing with
  // both. An iPhone keeps Apple's player, which turns the picture sideways.
  const toggleFullscreen = useCallback(() => {
    const container = containerRef.current
    const video = videoRef.current as WebkitVideo | null
    if (filling) {
      setFilling(false)
    } else if (document.fullscreenElement) {
      void document.exitFullscreen()
    } else if (container?.requestFullscreen && document.fullscreenEnabled) {
      container.requestFullscreen().catch(() => {
        if (isIpad()) setFilling(true)
      })
    } else if (isIpad()) {
      setFilling(true)
    } else {
      video?.webkitEnterFullscreen?.()
    }
  }, [filling])

  const toggleTheater = useCallback(() => setTheater(!theater), [setTheater, theater])

  const pickChat = useCallback((mode: FullscreenChat) => {
    setChatPick(mode)
    writePref(PREF.chatFullscreen, mode)
  }, [])
  const toggleAnyChat = useCallback(() => {
    if (!fullscreen) onToggleChat?.()
    else if (renderChat) pickChat(chatMode === 'off' ? 'float' : 'off')
  }, [fullscreen, onToggleChat, renderChat, pickChat, chatMode])

  const changeLevel = useCallback((index: number) => {
    const hls = hlsRef.current
    if (!hls) return
    // -1 is hls.js's "pick for me"; anything else pins the rendition.
    hls.currentLevel = index
    setCurrentLevel(index)
  }, [])

  const togglePip = useCallback(async () => {
    const video = videoRef.current
    if (!video) return
    try {
      if (document.pictureInPictureElement) await document.exitPictureInPicture()
      else await video.requestPictureInPicture()
    } catch {
      /* not supported or refused */
    }
  }, [])

  // ---------------------------------------------------------- keyboard + UI
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      const target = e.target as HTMLElement | null
      if (target && (target.isContentEditable || ['INPUT', 'TEXTAREA', 'SELECT'].includes(target.tagName))) return
      if (e.metaKey || e.ctrlKey || e.altKey) return
      // Space scrolls chat and presses its buttons; it does not pause from there.
      if (e.key === ' ' && target?.closest('[data-chat]')) return
      switch (e.key.toLowerCase()) {
        case ' ':
        case 'k':
          e.preventDefault()
          togglePlay()
          break
        case 'm':
          toggleMute()
          break
        case 'f':
          toggleFullscreen()
          break
        case 'escape':
          setFilling(false)
          break
        case 't':
          toggleTheater()
          break
        case 'l':
          jumpToLive()
          break
        case 'c':
          toggleAnyChat()
          break
      }
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [togglePlay, toggleMute, toggleFullscreen, jumpToLive, toggleTheater, toggleAnyChat])

  const hideTimer = useRef<number | undefined>(undefined)
  const pokeControls = useCallback(() => {
    setControlsVisible(true)
    window.clearTimeout(hideTimer.current)
    hideTimer.current = window.setTimeout(() => setControlsVisible(false), CONTROLS_HIDE_MS)
  }, [])
  const hideControls = useCallback(() => {
    window.clearTimeout(hideTimer.current)
    setControlsVisible(false)
  }, [])
  useEffect(() => () => window.clearTimeout(hideTimer.current), [])

  // Nothing is playing, so there is nothing for the controls to be in the way
  // of. Buffering is not on the list: it has a spinner, and a bar that came up
  // with every hiccup was up for much of a bad connection.
  const holdControls = paused || phase === 'loading' || phase === 'error'
  // Start the countdown when playback does. Waiting for the mouse to move over
  // the player left the controls up for good when it was anywhere else.
  useEffect(() => {
    if (!holdControls) pokeControls()
  }, [holdControls, pokeControls])

  const lastPointer = useRef<{ x: number; y: number } | null>(null)
  const onPointerMove = (e: React.PointerEvent) => {
    // A finger moving is the page being scrolled.
    if (e.pointerType === 'touch') return
    // Browsers also report a move when the page shifts under a still mouse.
    const last = lastPointer.current
    if (last && last.x === e.clientX && last.y === e.clientY) return
    lastPointer.current = { x: e.clientX, y: e.clientY }
    pokeControls()
  }
  const onPointerLeave = (e: React.PointerEvent) => {
    // Lifting a finger counts as leaving too.
    if (e.pointerType === 'touch') return
    lastPointer.current = null
    // The quality menu opens outside the player; leave that to the timer.
    if (document.activeElement instanceof HTMLSelectElement) return
    hideControls()
  }

  const showControls = controlsVisible || holdControls

  // A tap brings the controls up or puts them away, as in any phone's player;
  // there is no hovering to do it with. A click still pauses.
  const touched = useRef(false)
  const onVideoClick = () => {
    if (!touched.current || paused) togglePlay()
    else if (showControls) hideControls()
    else pokeControls()
  }
  const adBreak = status.data?.in_ad_break ?? false
  const pipSupported = typeof document !== 'undefined' && 'pictureInPictureEnabled' in document && document.pictureInPictureEnabled

  return (
    <div
      ref={containerRef}
      className={cn(
        'flex overflow-hidden bg-black',
        // `m-0!`: the column it sits in spaces its children with margins.
        filling ? 'fixed inset-0 z-50 m-0! pt-(--top-buffer)' : 'aspect-video w-full',
        fullscreen
          ? 'rounded-none'
          : 'rounded-(--r-card) glass:shadow-[0_30px_80px_rgb(0_0_0/0.45),inset_0_0_0_1px_rgb(255_255_255/0.1)]',
        // Theater fills the window rather than overflowing it: the aspect ratio
        // still drives the width, but never past the viewport height.
        theater && !filling && 'mx-auto max-h-[calc(100vh-2rem-var(--top-buffer))] w-auto max-w-full rounded-none',
      )}
    >
      <div
        className={cn('group relative min-w-0 flex-1', !showControls && 'cursor-none')}
        onPointerMove={onPointerMove}
        onPointerLeave={onPointerLeave}
      >
        <video
          ref={videoRef}
          className="size-full bg-black object-contain"
          playsInline
          poster={poster}
          onPointerDown={(e) => {
            touched.current = e.pointerType === 'touch'
          }}
          onClick={onVideoClick}
          onDoubleClick={toggleFullscreen}
        />

        {/* Hold cover: the last frame of the stream over our black hold segments. */}
        <canvas
          ref={freezeRef}
          aria-hidden
          className={cn(
            'pointer-events-none absolute inset-0 size-full scale-105 object-contain blur-sm brightness-50 transition-opacity duration-300',
            onHold && hasFreezeFrame ? 'opacity-100' : 'opacity-0',
          )}
        />
        {onHold && !hasFreezeFrame && poster && (
          <img
            src={poster}
            alt=""
            aria-hidden
            className="pointer-events-none absolute inset-0 size-full scale-105 object-cover blur-sm brightness-50"
          />
        )}
        {onHold && phase !== 'error' && (
          <div className="pointer-events-none absolute inset-0 grid place-items-center p-6 text-center">
            <div className="inline-flex items-center gap-2 rounded-full bg-black/60 px-4 py-2 text-sm font-medium text-white backdrop-blur">
              <ShieldCheck className="size-4 text-emerald-400" aria-hidden />
              Skipping an ad break - the stream picks up right after
            </div>
          </div>
        )}

        {/* Centre state */}
        {(phase === 'loading' || phase === 'buffering') && !paused && (
          <div className="pointer-events-none absolute inset-0 grid place-items-center">
            <Loader2 className="size-10 animate-spin text-white/80" aria-label="Loading" />
          </div>
        )}
        {phase === 'error' && (
          <div className="absolute inset-0 grid place-items-center bg-black/75 p-6 text-center">
            <div className="space-y-3">
              <p className="text-sm text-ink-200">{error}</p>
              <button
                type="button"
                onClick={retry}
                className="inline-flex items-center gap-2 rounded-lg bg-twitch-600 px-3 py-1.5 text-sm font-medium text-white hover:bg-twitch-500"
              >
                <RotateCw className="size-4" /> Retry
              </button>
            </div>
          </div>
        )}
        {needsUnmute && phase !== 'error' && (
          <button
            type="button"
            onClick={toggleMute}
            className="absolute left-3 top-3 inline-flex items-center gap-2 rounded-lg bg-black/70 px-3 py-1.5 text-sm font-medium text-white backdrop-blur hover:bg-black/85"
          >
            <VolumeX className="size-4" /> Tap to unmute
          </button>
        )}

        {/* Over the picture, clear of the control bar while that is up. */}
        {chatMode === 'float' && (
          <div
            className={cn(
              'pointer-events-none absolute top-16 right-4 w-[min(22.5rem,42vw)] transition-[bottom] duration-200',
              showControls ? 'bottom-19' : 'bottom-4',
            )}
          >
            {renderChat?.('float')}
          </div>
        )}

        <div className="pointer-events-none absolute top-3 right-3 flex items-center gap-2">
          {adBreak && phase !== 'error' && (
            <div className="inline-flex items-center gap-1.5 rounded-full bg-emerald-600/85 px-3 py-1 text-xs font-medium text-white shadow backdrop-blur">
              <ShieldCheck className="size-3.5" aria-hidden />
              Hiding ads
            </div>
          )}
          {fullscreen && renderChat && (
            <div
              role="group"
              aria-label="Chat in full screen (c)"
              onPointerDown={pokeControls}
              onFocus={pokeControls}
              className={cn(
                'flex items-center gap-0.5 rounded-full border border-white/14 bg-black/60 p-1 pl-3 text-white transition-opacity duration-200',
                showControls ? 'pointer-events-auto opacity-100' : 'opacity-0',
              )}
            >
              <MessageSquare className="mr-1.5 size-4" aria-hidden />
              {FULLSCREEN_CHAT.map(({ id, label }) => (
                <button
                  key={id}
                  type="button"
                  aria-pressed={chatMode === id}
                  onClick={() => pickChat(id)}
                  className={cn(
                    'h-8 rounded-full px-3 text-xs font-semibold transition-colors',
                    chatMode === id ? 'bg-white text-[#14101f]' : 'hover:bg-white/15',
                  )}
                >
                  {label}
                </button>
              ))}
            </div>
          )}
        </div>

        {/* Control bar */}
        <div
          className={cn(
            'absolute inset-x-0 bottom-0 bg-linear-to-t from-black/85 via-black/40 to-transparent px-3 pt-10 pb-2.5 transition-opacity duration-200',
            // Glass: a floating capsule instead of a shade across the picture.
            'glass:inset-x-3 glass:bottom-3 glass:rounded-full glass:border glass:border-white/14 glass:bg-black/40 glass:bg-none glass:px-1.5 glass:py-1 glass:shadow-[inset_0_1px_0_rgb(255_255_255/0.2),0_12px_32px_rgb(0_0_0/0.35)] glass:backdrop-blur-xl glass:backdrop-saturate-150',
            showControls ? 'opacity-100' : 'pointer-events-none opacity-0',
          )}
          // Any use of a control, by touch or keyboard as much as by mouse.
          onPointerDown={pokeControls}
          onFocus={pokeControls}
          onKeyDown={pokeControls}
          onInput={pokeControls}
        >
          <div className="flex items-center gap-1.5 text-white sm:gap-2">
            <IconButton label={paused ? 'Play (k)' : 'Pause (k)'} onClick={togglePlay}>
              {paused ? <Play className="size-5" /> : <Pause className="size-5" />}
            </IconButton>
            <IconButton label={muted ? 'Unmute (m)' : 'Mute (m)'} onClick={toggleMute}>
              {muted || volume === 0 ? <VolumeX className="size-5" /> : <Volume2 className="size-5" />}
            </IconButton>
            <input
              type="range"
              min={0}
              max={1}
              step={0.05}
              value={muted ? 0 : volume}
              onChange={(e) => changeVolume(Number(e.target.value))}
              aria-label="Volume"
              className="hidden w-20 accent-twitch-500 sm:block"
            />
            <LiveIndicator hlsRef={hlsRef} onJump={jumpToLive} />

            <div className="flex-1" />

            {levels.length > 1 ? (
              <label className="relative">
                <span className="sr-only">Quality</span>
                <select
                  value={currentLevel}
                  onChange={(event) => changeLevel(Number(event.target.value))}
                  className="cursor-pointer appearance-none rounded-(--r-control) bg-white/10 px-2 py-1 text-xs font-medium text-white tabular-nums hover:bg-white/20 focus-visible:ring-1 glass:px-2.5"
                  title="Quality"
                >
                  <option value={-1}>Auto{height ? ` (${height}p)` : ''}</option>
                  {levels.map((level) => (
                    <option key={level.index} value={level.index}>
                      {level.label}
                    </option>
                  ))}
                </select>
              </label>
            ) : (
              height && (
                <span className="rounded bg-white/10 px-1.5 py-0.5 text-xs font-medium tabular-nums">
                  {height}p
                </span>
              )
            )}
            <AdStatus active={adBreak} skipped={breaksSkipped} />
            {pipSupported && (
              <IconButton label="Picture-in-picture" onClick={togglePip}>
                <PictureInPicture2 className="size-5" />
              </IconButton>
            )}
            {theater && onToggleChat && !fullscreen && (
              <IconButton label={chatOpen ? 'Hide chat (c)' : 'Show chat (c)'} onClick={onToggleChat}>
                {chatOpen ? <MessageSquareOff className="size-5" /> : <MessageSquare className="size-5" />}
              </IconButton>
            )}
            <IconButton
              label={theater ? 'Exit theater mode (t)' : 'Theater mode (t)'}
              onClick={toggleTheater}
            >
              {theater ? <Shrink className="size-5" /> : <RectangleHorizontal className="size-5" />}
            </IconButton>
            <IconButton label={fullscreen ? 'Exit fullscreen (f)' : 'Fullscreen (f)'} onClick={toggleFullscreen}>
              {fullscreen ? <Minimize className="size-5" /> : <Maximize className="size-5" />}
            </IconButton>
          </div>
        </div>
      </div>
      {chatMode === 'panel' && renderChat?.('panel')}
    </div>
  )
})

/**
 * The live button and the delay beside it. The delay changes twice a second,
 * so it is kept here rather than redrawing the whole player each time.
 */
function LiveIndicator({ hlsRef, onJump }: { hlsRef: RefObject<Hls | null>; onJump: () => void }) {
  // As shown: tenths of a second, so an unchanged reading redraws nothing.
  const [latency, setLatency] = useState<number | null>(null)
  useEffect(() => {
    const timer = window.setInterval(() => {
      const value = hlsRef.current?.latency
      if (value !== undefined && Number.isFinite(value)) setLatency(Math.round(value * 10) / 10)
    }, STALL_SAMPLE_MS)
    return () => window.clearInterval(timer)
  }, [hlsRef])
  const behindLive = latency !== null && latency > LIVE_SYNC_SECONDS + 10

  return (
    <>
      <button
        type="button"
        onClick={onJump}
        title="Jump to live (l)"
        className={cn(
          'ml-1 inline-flex items-center gap-1.5 rounded px-1.5 py-0.5 text-xs font-semibold uppercase tracking-wide',
          behindLive ? 'text-ink-300 hover:text-white' : 'text-white',
        )}
      >
        <span className={cn('size-2 rounded-full', behindLive ? 'bg-ink-400' : 'bg-rose-500')} />
        Live
      </button>
      {latency !== null && (
        <span className="hidden text-xs tabular-nums text-ink-300 sm:inline" title="Delay behind the broadcast">
          {latency.toFixed(1)}s
        </span>
      )}
    </>
  )
}

function IconButton({
  label,
  onClick,
  children,
}: {
  label: string
  onClick: () => void
  children: React.ReactNode
}) {
  return (
    <button
      type="button"
      onClick={onClick}
      aria-label={label}
      title={label}
      className="grid size-9 place-items-center rounded-(--r-control) text-white/90 transition-colors hover:bg-white/10 hover:text-white"
    >
      {children}
    </button>
  )
}

/**
 * Ad blocking, made visible: a quiet "Ad-free" while the stream plays, a count
 * once breaks have been skipped, and a different look while one is.
 */
function AdStatus({ active, skipped }: { active: boolean; skipped: number }) {
  const label = active
    ? 'Skipping ad break'
    : skipped > 0
      ? `Ad-free · ${skipped} ${skipped === 1 ? 'break' : 'breaks'} skipped`
      : 'Ad-free'
  return (
    <span
      title="Ad breaks are replaced with a clean copy of the stream"
      className={cn(
        'hidden h-7 items-center gap-1.5 rounded-full px-2.5 text-xs font-semibold sm:inline-flex',
        active ? 'bg-emerald-500/90 text-white' : 'bg-emerald-400/15 text-emerald-200',
        'glass:shadow-[inset_0_1px_0_rgb(255_255_255/0.18)]',
      )}
    >
      <ShieldCheck className="size-3.5" aria-hidden />
      {label}
    </span>
  )
}

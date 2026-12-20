import { useEffect, useState, type ReactNode } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import {
  AlertTriangle,
  Check,
  ChevronRight,
  CircleAlert,
  KeyRound,
  Minus,
  RotateCcw,
  Save,
  Zap,
} from 'lucide-react'
import { toast } from 'sonner'
import { api, ApiError, VOD_MODE_LABELS } from '@/lib/api'
import type { Diagnostics, Settings as SettingsData, VodMode } from '@/lib/types'
import {
  Badge,
  Button,
  CopyRow,
  Field,
  Input,
  PageHeader,
  QueryError,
  Select,
  Spinner,
  Toggle,
} from '@/components/ui'
import { cn, formatBytes } from '@/lib/utils'
import { PushDevices } from '@/components/PushDevices'
import { AppIconPicker } from '@/components/AppIconPicker'
import { ThemePicker } from '@/components/ThemePicker'

type Draft = Record<string, unknown>

const TABS = [
  { id: 'general', label: 'General' },
  { id: 'twitch', label: 'Twitch' },
  { id: 'jellyfin', label: 'Jellyfin' },
  { id: 'library', label: 'Library' },
  { id: 'system', label: 'System' },
] as const
type TabId = (typeof TABS)[number]['id']

// Section anchors from before the page had tabs, so old links still land.
const LEGACY_ANCHORS: Record<string, TabId> = {
  notifications: 'general',
  'app-icon': 'general',
  player: 'general',
  urls: 'twitch',
  'jellyfin-urls': 'jellyfin',
  streaming: 'jellyfin',
  defaults: 'library',
  diagnostics: 'system',
  account: 'system',
}

function tabFromHash(): TabId {
  const hash = window.location.hash.slice(1)
  if (TABS.some((t) => t.id === hash)) return hash as TabId
  return LEGACY_ANCHORS[hash] ?? 'general'
}

export default function Settings() {
  const queryClient = useQueryClient()
  const [draft, setDraft] = useState<Draft>({})
  const [secrets, setSecrets] = useState<Record<string, string>>({})
  const [tab, setTab] = useState<TabId>(tabFromHash)

  const settings = useQuery({ queryKey: ['settings'], queryFn: api.settings })
  const diagnostics = useQuery({ queryKey: ['diagnostics'], queryFn: api.diagnostics })

  useEffect(() => {
    setDraft({})
    setSecrets({})
  }, [settings.dataUpdatedAt])

  useEffect(() => {
    const onHash = () => setTab(tabFromHash())
    window.addEventListener('hashchange', onHash)
    return () => window.removeEventListener('hashchange', onHash)
  }, [])

  const chooseTab = (id: TabId) => {
    setTab(id)
    // Replace, not push: switching tabs should not fill the back button.
    window.history.replaceState(null, '', `#${id}`)
  }

  const save = useMutation({
    mutationFn: () => api.saveSettings({ ...draft, ...secrets }),
    onSuccess: () => {
      toast.success('Settings saved')
      void queryClient.invalidateQueries({ queryKey: ['settings'] })
      void queryClient.invalidateQueries({ queryKey: ['diagnostics'] })
      void queryClient.invalidateQueries({ queryKey: ['dashboard'] })
    },
    onError: (error: ApiError) => toast.error(error.message),
  })

  const rotate = useMutation({
    mutationFn: api.rotateTunerToken,
    onSuccess: () => {
      toast.success('Tuner key rotated — update the URLs in Jellyfin')
      void queryClient.invalidateQueries({ queryKey: ['settings'] })
    },
    onError: (error: ApiError) => toast.error(error.message),
  })

  const testTwitch = useMutation({
    mutationFn: () => api.testTwitch(),
    onSuccess: (r) => (r.ok ? toast.success(r.message) : toast.error(r.message)),
    onError: (error: ApiError) => toast.error(error.message),
  })

  const reconcile = useMutation({
    mutationFn: api.reconcileEventsub,
    onSuccess: () => toast.success('EventSub reconcile queued'),
    onError: (error: ApiError) => toast.error(error.message),
  })

  // Three states, not two. Collapsing these into `isLoading || !data` is what
  // left the page spinning forever: on a failed request react-query clears
  // isLoading but never populates data, so `!data` stayed true with nothing on
  // screen to say why.
  if (settings.isError) {
    return (
      <div className="space-y-6">
        <PageHeader title="Settings" />
        <QueryError
          title="Could not load settings"
          error={settings.error}
          onRetry={() => void settings.refetch()}
          pending={settings.isFetching}
        />
      </div>
    )
  }

  if (settings.isLoading || !settings.data) {
    return (
      <div className="grid place-items-center py-24">
        <Spinner className="size-6" />
      </div>
    )
  }

  const current = settings.data
  const get = <K extends keyof SettingsData>(key: K): SettingsData[K] =>
    (draft[key as string] as SettingsData[K]) ?? current[key]
  const set = (key: string, value: unknown) => setDraft((d) => ({ ...d, [key]: value }))
  // Proxy, ad-blocking and segment options only exist on the legacy HLS path.
  const legacyHls = get('live_delivery') === 'hls'
  const setSecret = (key: string, value: string) => setSecrets((s) => ({ ...s, [key]: value }))
  const dirty = Object.keys(draft).length > 0 || Object.keys(secrets).length > 0

  const publicUrl = String(get('public_base_url') ?? '')
  const eventsubPossible = publicUrl.startsWith('https://')
  const diag = diagnostics.data

  return (
    <div className="pb-28">
      <PageHeader
        title="Settings"
        description={`FlinchTV ${diag ? `v${diag.version}` : ''} · this device's choices apply at once; the rest when you save`}
      />

      <div
        role="tablist"
        aria-label="Settings sections"
        className={cn(
          'mt-6 flex gap-1 overflow-x-auto border-b border-ink-700/70',
          'glass:inline-flex glass:max-w-full glass:gap-0.5 glass:rounded-full glass:border glass:border-white/14 glass:bg-white/6 glass:p-1 glass:shadow-[inset_0_1px_0_rgb(255_255_255/0.18)] glass:backdrop-blur-xl',
        )}
      >
        {TABS.map((t) => (
          <button
            key={t.id}
            type="button"
            role="tab"
            id={`tab-${t.id}`}
            aria-selected={tab === t.id}
            aria-controls={`panel-${t.id}`}
            onClick={() => chooseTab(t.id)}
            className={cn(
              'h-11 shrink-0 px-4 text-sm font-semibold transition-colors',
              'glass:h-9 glass:rounded-full glass:px-5',
              tab === t.id
                ? cn(
                    'text-white shadow-[inset_0_-2px_0_var(--color-twitch-500)]',
                    'glass:bg-linear-to-b glass:from-white/26 glass:to-white/10 glass:shadow-[inset_0_1px_0_rgb(255_255_255/0.4),0_4px_14px_rgb(0_0_0/0.25)]',
                  )
                : 'text-ink-400 hover:text-ink-200',
            )}
          >
            {t.label}
          </button>
        ))}
      </div>

      <div className="mt-7 grid items-start gap-8 lg:grid-cols-[minmax(0,1fr)_18rem] xl:grid-cols-[minmax(0,48rem)_20rem]">
        <div role="tabpanel" id={`panel-${tab}`} aria-labelledby={`tab-${tab}`} className="space-y-7">
          {tab === 'general' && (
            <>
              <Group title="Appearance" description="For this device. Changes apply straight away.">
                <Block>
                  <BlockLabel title="Look" />
                  <ThemePicker />
                </Block>
                <Block>
                  <BlockLabel
                    title="App icon"
                    description="The tab icon, and the icon you get when you install FlinchTV or add it to your home screen."
                  />
                  <AppIconPicker />
                  <p className="mt-3 text-xs text-ink-400">
                    Choose before installing. An app already on your home screen keeps the icon it
                    was installed with: Chrome and Edge may swap it the next time they check for
                    updates; on iPhone or iPad, remove it and add it again.
                  </p>
                </Block>
              </Group>

              <Group title="Go-live notifications" description="Mute single channels with the bell on the Channels page.">
                <Block tight>
                  <Toggle
                    checked={Boolean(get('webpush_enabled'))}
                    onChange={(v) => set('webpush_enabled', v)}
                    label="Send go-live notifications"
                    description="To every device that has them enabled below. Tapping one opens the stream."
                  />
                </Block>
                <Block>
                  <PushDevices />
                </Block>
                <Block>
                  <div className="grid gap-4 sm:grid-cols-2">
                    <Field label="Title" hint="Placeholders: {display_name} {login} {title} {game} {viewers}">
                      <Input
                        placeholder="{display_name} is live"
                        value={String(get('notify_title_template') ?? '')}
                        onChange={(e) => set('notify_title_template', e.target.value)}
                      />
                    </Field>
                    <Field label="Body" hint="Falls back to the category if this renders empty.">
                      <Input
                        placeholder="{title}"
                        value={String(get('notify_body_template') ?? '')}
                        onChange={(e) => set('notify_body_template', e.target.value)}
                      />
                    </Field>
                  </div>
                </Block>
              </Group>

              <Group title="Built-in player">
                <Block tight>
                  <Toggle
                    checked={Boolean(get('web_proxy_segments'))}
                    onChange={(v) => set('web_proxy_segments', v)}
                    label="Stream video through FlinchTV"
                    description="Off (recommended): your browser fetches video straight from Twitch and FlinchTV only serves the ad-filtered playlist. Turn on only for devices that can't reach Twitch directly; every stream then uses this server's upload."
                  />
                </Block>
              </Group>
            </>
          )}

          {tab === 'twitch' && (
            <>
              <Group
                title="Twitch app"
                description="Credentials from dev.twitch.tv/console/apps. Sending chat needs them too; each device connects its own Twitch account from the chat panel."
                action={
                  <Button size="sm" variant="outline" onClick={() => testTwitch.mutate()} loading={testTwitch.isPending}>
                    Test connection
                  </Button>
                }
              >
                <Block>
                  <div className="grid gap-4 sm:grid-cols-2">
                    <Field label="Client ID">
                      <Input
                        value={String(get('twitch_client_id') ?? '')}
                        onChange={(e) => set('twitch_client_id', e.target.value)}
                      />
                    </Field>
                    <Field
                      label="Client secret"
                      hint={current.twitch_client_secret_set ? 'Stored — leave blank to keep it.' : 'Not set.'}
                    >
                      <Input
                        type="password"
                        placeholder={current.twitch_client_secret_set ? '••••••••' : ''}
                        value={secrets.twitch_client_secret ?? ''}
                        onChange={(e) => setSecret('twitch_client_secret', e.target.value)}
                      />
                    </Field>
                  </div>
                </Block>
              </Group>

              <Group
                title="Go-live detection"
                action={
                  <Button size="sm" variant="outline" onClick={() => reconcile.mutate()} loading={reconcile.isPending}>
                    <Zap className="size-3.5" /> Reconcile
                  </Button>
                }
              >
                <Block>
                  <Field
                    label="Public HTTPS URL"
                    hint="Twitch calls this address when a channel goes live. Needs port 443 and a valid certificate."
                  >
                    <Input
                      placeholder="https://flinchtv.example.com"
                      value={publicUrl}
                      onChange={(e) => set('public_base_url', e.target.value)}
                    />
                  </Field>
                  <div className="mt-3 flex min-w-0 items-center gap-2">
                    <Badge tone={current.eventsub_enabled && current.eventsub_possible ? 'success' : 'info'}>
                      {current.eventsub_enabled && current.eventsub_possible ? 'Webhook mode' : 'Polling mode (every 2 min)'}
                    </Badge>
                    {current.eventsub_callback_url && (
                      <code className="truncate font-mono text-xs text-ink-400">{current.eventsub_callback_url}</code>
                    )}
                  </div>
                </Block>
                <Block tight>
                  <Toggle
                    checked={Boolean(get('eventsub_enabled')) && eventsubPossible}
                    disabled={!eventsubPossible}
                    onChange={(v) => set('eventsub_enabled', v)}
                    label="Use EventSub webhooks"
                    description={
                      eventsubPossible
                        ? 'Instant go-live detection. Polling stays on as a safety net.'
                        : 'Set a public https:// URL above to enable this.'
                    }
                  />
                </Block>
              </Group>

              <Advanced count={3}>
                <Block>
                  <Field
                    label="User OAuth token (optional)"
                    hint={
                      (current.twitch_user_token_set ? 'Stored. ' : '') +
                      'Unlocks 1440p/H.265 and reduces stitched ads. The raw token, without the "oauth:" prefix.'
                    }
                  >
                    <Input
                      type="password"
                      placeholder={current.twitch_user_token_set ? '••••••••' : ''}
                      value={secrets.twitch_user_token ?? ''}
                      onChange={(e) => setSecret('twitch_user_token', e.target.value)}
                    />
                  </Field>
                </Block>
                <Block tight>
                  <Toggle
                    checked={Boolean(get('direct_playback'))}
                    onChange={(v) => set('direct_playback', v)}
                    label="Resolve streams directly from Twitch"
                    description="Keep this on: it is what lets ad breaks be covered before you notice them and streams start without a wait. Turn off only to force streamlink everywhere if Twitch changes its API and playback starts failing."
                  />
                </Block>
                <Block tight>
                  <Toggle
                    checked={Boolean(get('ad_spoofing'))}
                    onChange={(v) => set('ad_spoofing', v)}
                    label="Report blocked ads as watched"
                    description="Sends Twitch the ad-progress signals its own player would have sent, which reduces anti-adblock detection. It changes nothing about which ads you see."
                  />
                </Block>
              </Advanced>
            </>
          )}

          {tab === 'jellyfin' && (
            <>
              <Group
                title="Add to Jellyfin"
                description="Paste these into Jellyfin's Dashboard → Live TV. Channel mapping is automatic."
                action={
                  <Button size="sm" variant="outline" onClick={() => rotate.mutate()} loading={rotate.isPending}>
                    <RotateCcw className="size-3.5" /> Rotate key
                  </Button>
                }
              >
                <Block>
                  <div className="space-y-4">
                    <CopyRow label="Tuner Devices → M3U Tuner" value={current.m3u_url} />
                    <CopyRow label="TV Guide Data Providers → XMLTV" value={current.xmltv_url} />
                  </div>
                </Block>
                <Block>
                  <Field
                    label="FlinchTV address, as Jellyfin reaches it"
                    hint="Used in the tuner playlist and every .strm file. Changing it rewrites them all."
                  >
                    <Input
                      placeholder="http://192.168.1.10:8730"
                      value={String(get('self_base_url') ?? '')}
                      onChange={(e) => set('self_base_url', e.target.value)}
                    />
                  </Field>
                </Block>
                <Block>
                  <p className="rounded-xl border border-amber-500/30 bg-amber-500/10 px-3.5 py-3 text-xs leading-relaxed text-amber-200">
                    <AlertTriangle className="mr-1.5 inline size-3.5" aria-hidden />
                    In the Jellyfin library that points at{' '}
                    <code className="font-mono">{diag?.paths.media_root}</code>, enable the{' '}
                    <strong>NFO metadata reader</strong> and disable every internet metadata provider —
                    otherwise Jellyfin overwrites FlinchTV's metadata with TVDB/TMDB matches.
                  </p>
                </Block>
              </Group>

              <Group title="Live TV">
                <Block tight>
                  <Toggle
                    checked={Boolean(get('strip_ads'))}
                    disabled={(legacyHls && !get('proxy_enabled')) || Boolean(get('ad_free_source'))}
                    onChange={(v) => set('strip_ads', v)}
                    label="Skip ads"
                    description="During a break, plays the same channel from another Twitch player type kept ready in the background, holding on a frozen frame while a clean one is found. Off passes ads through."
                  />
                </Block>
                <Block tight>
                  <Toggle
                    checked={Boolean(get('tuner_include_offline'))}
                    onChange={(v) => set('tuner_include_offline', v)}
                    label="Keep offline channels in the guide"
                    description="Recommended: Jellyfin keys channels by id, so removing them churns its database and loses favourites."
                  />
                </Block>
                <Block>
                  <div className="grid gap-4 sm:grid-cols-2">
                    <Field label="Stream quality">
                      <Select
                        value={String(get('default_quality') ?? 'best')}
                        onChange={(e) => set('default_quality', e.target.value)}
                      >
                        {['best', '1080p', '720p', '480p', '360p', 'worst'].map((q) => (
                          <option key={q} value={q}>
                            {q}
                          </option>
                        ))}
                      </Select>
                    </Field>
                    <Field label="Guide length" hint="Hours of programme data in the guide.">
                      <Input
                        type="number"
                        min={6}
                        max={336}
                        value={Number(get('guide_window_hours') ?? 48)}
                        onChange={(e) => set('guide_window_hours', Number(e.target.value))}
                      />
                    </Field>
                  </div>
                </Block>
              </Group>

              <Advanced count={5}>
                <Block>
                  <Field
                    label="Live delivery"
                    hint="MPEG-TS hands Jellyfin one continuous stream, with ad breaks switched out as it goes. Legacy HLS is the old rewritten-playlist proxy, kept only as a fallback. Changing it asks Jellyfin to refresh its guide."
                  >
                    <Select
                      value={String(get('live_delivery') ?? 'ts')}
                      onChange={(e) => set('live_delivery', e.target.value as 'ts' | 'hls')}
                    >
                      <option value="ts">MPEG-TS (recommended)</option>
                      <option value="hls">Legacy HLS proxy</option>
                    </Select>
                  </Field>
                </Block>
                <Block tight>
                  <Toggle
                    checked={Boolean(get('ad_free_source'))}
                    disabled={legacyHls && !get('proxy_enabled')}
                    onChange={(v) => set('ad_free_source', v)}
                    label="Use Twitch's 360p source instead"
                    description="Fallback only. Plays every channel from Twitch's picture-by-picture source through streamlink, capped at 360p, instead of full quality with ad breaks switched out."
                  />
                </Block>
                <Block tight>
                  <Toggle
                    checked={Boolean(get('proxy_enabled'))}
                    disabled={!legacyHls}
                    onChange={(v) => set('proxy_enabled', v)}
                    label="Proxy playlists through FlinchTV"
                    description="Legacy HLS only. Required for ad stripping there; off redirects Jellyfin straight to Twitch."
                  />
                </Block>
                <Block tight>
                  <Toggle
                    checked={Boolean(get('proxy_segments'))}
                    disabled={!legacyHls || !get('proxy_enabled')}
                    onChange={(v) => set('proxy_segments', v)}
                    label="Proxy video segments too"
                    description="Legacy HLS only. Turn on only if the Jellyfin host cannot reach Twitch directly; it costs bandwidth and CPU."
                  />
                </Block>
                <Block>
                  <Field
                    label="Twitch player type"
                    hint="Leave on web. Other types are often denied the highest qualities and do not reduce ads."
                  >
                    <Select
                      value={String(get('twitch_player_type') ?? 'web')}
                      onChange={(e) => set('twitch_player_type', e.target.value)}
                    >
                      {[
                        ['web', 'web (recommended)'],
                        ['frontpage', 'frontpage'],
                        ['thunderdome', 'thunderdome'],
                        ['embed', 'embed'],
                        ['autoplay', 'autoplay'],
                        ['picture-by-picture', 'picture-by-picture (preview tier)'],
                      ].map(([value, label]) => (
                        <option key={value} value={value}>
                          {label}
                        </option>
                      ))}
                    </Select>
                  </Field>
                </Block>
              </Advanced>
            </>
          )}

          {tab === 'library' && (
            <>
              <Group title="Defaults for new channels" description="Existing channels keep their own settings.">
                <Block>
                  <div className="grid gap-4 sm:grid-cols-2">
                    <Field label="Past broadcasts">
                      <Select
                        value={String(get('default_vod_mode') ?? 'strm')}
                        onChange={(e) => set('default_vod_mode', e.target.value as VodMode)}
                      >
                        <option value="off">{VOD_MODE_LABELS.off}</option>
                        <option value="strm">{VOD_MODE_LABELS.strm}</option>
                        <option value="archive">{VOD_MODE_LABELS.archive}</option>
                      </Select>
                    </Field>
                    <Field label="Keep newest" hint="Episodes. Blank keeps them all.">
                      <Input
                        type="number"
                        min={0}
                        value={String(get('default_retention_keep_count') ?? '')}
                        onChange={(e) =>
                          set('default_retention_keep_count', e.target.value === '' ? null : Number(e.target.value))
                        }
                      />
                    </Field>
                    <Field label="Size limit" hint="GB per channel.">
                      <Input
                        type="number"
                        min={0}
                        step="0.5"
                        value={String(get('default_retention_max_gb') ?? '')}
                        onChange={(e) =>
                          set('default_retention_max_gb', e.target.value === '' ? null : Number(e.target.value))
                        }
                      />
                    </Field>
                    <Field label="Delete after" hint="Days.">
                      <Input
                        type="number"
                        min={0}
                        value={String(get('default_retention_max_age_days') ?? '')}
                        onChange={(e) =>
                          set('default_retention_max_age_days', e.target.value === '' ? null : Number(e.target.value))
                        }
                      />
                    </Field>
                  </div>
                </Block>
              </Group>

              <Group title="Storage">
                <Block>
                  {diag ? (
                    <dl className="grid gap-4 text-xs sm:grid-cols-2">
                      <Diag
                        label="Library folder"
                        value={`${diag.paths.media_root}${diag.paths.media_root_writable ? '' : ' (NOT WRITABLE)'}`}
                      />
                      <Diag
                        label="Disk"
                        value={`${formatBytes(diag.disk.library)} library · ${formatBytes(diag.disk.free)} free`}
                      />
                    </dl>
                  ) : (
                    <Spinner />
                  )}
                </Block>
              </Group>
            </>
          )}

          {tab === 'system' && (
            <>
              <ChangePassword username={current.admin_username ?? 'admin'} />
              <Group title="Diagnostics" description="Paste this into a bug report.">
                <Block>
                  {diag ? (
                    <dl className="grid gap-4 text-xs sm:grid-cols-2">
                      <Diag label="Version" value={diag.version} />
                      <Diag label="streamlink" value={diag.binaries.streamlink ?? 'missing'} />
                      <Diag label="yt-dlp" value={diag.binaries['yt-dlp'] ?? 'missing'} />
                      <Diag label="ffmpeg" value={diag.binaries.ffmpeg ?? 'missing'} />
                      <Diag label="Database" value={diag.paths.database} />
                      <Diag
                        label="EventSub subscriptions"
                        value={`${diag.eventsub.total} (${diag.eventsub.healthy ? 'healthy' : 'check status'})`}
                      />
                      <Diag label="Max concurrent downloads" value={String(diag.config.max_concurrent_downloads)} />
                    </dl>
                  ) : diagnostics.isError ? (
                    <p className="text-xs text-ink-400">
                      Could not load diagnostics:{' '}
                      {diagnostics.error instanceof Error ? diagnostics.error.message : 'unknown error'}{' '}
                      <button
                        type="button"
                        className="text-twitch-400 underline underline-offset-2 hover:text-twitch-300"
                        onClick={() => void diagnostics.refetch()}
                      >
                        Retry
                      </button>
                    </p>
                  ) : (
                    <Spinner />
                  )}
                </Block>
              </Group>
            </>
          )}
        </div>

        <StatusPanel settings={current} diagnostics={diag} onOpen={chooseTab} />
      </div>

      {dirty && (
        <div className="fixed inset-x-0 bottom-0 z-30 px-4 pb-4 lg:pl-[calc(var(--sidebar-w)+1rem)]">
          <div
            role="status"
            className={cn(
              'mx-auto flex max-w-3xl items-center justify-between gap-4 rounded-2xl border border-ink-700 bg-[#1a1c28] py-2.5 pr-2.5 pl-5 shadow-2xl shadow-black/50',
              'glass:rounded-full glass:border-white/14 glass:bg-black/45 glass:shadow-[inset_0_1px_0_rgb(255_255_255/0.2),0_16px_40px_rgb(0_0_0/0.45)] glass:backdrop-blur-xl glass:backdrop-saturate-150',
            )}
          >
            <p className="text-sm text-ink-200">You have unsaved changes</p>
            <div className="flex gap-2">
              <Button
                variant="ghost"
                onClick={() => {
                  setDraft({})
                  setSecrets({})
                }}
              >
                Discard
              </Button>
              <Button variant="primary" onClick={() => save.mutate()} loading={save.isPending}>
                <Save className="size-4" /> Save changes
              </Button>
            </div>
          </div>
        </div>
      )}
    </div>
  )
}

/* ---------------------------------------------------------------- layout */
function Group({
  title,
  description,
  action,
  children,
}: {
  title: string
  description?: string
  action?: ReactNode
  children: ReactNode
}) {
  return (
    <section>
      <div className="mb-2.5 flex items-end justify-between gap-4 px-1">
        <div className="min-w-0">
          <h2 className="text-sm font-semibold text-white">{title}</h2>
          {description && <p className="mt-0.5 text-xs text-ink-400">{description}</p>}
        </div>
        {action && <div className="shrink-0">{action}</div>}
      </div>
      <div className="card-surface divide-y divide-ink-700/70">{children}</div>
    </section>
  )
}

/** One row of a group. `tight` for a Toggle, which brings its own spacing. */
function Block({ children, tight }: { children: ReactNode; tight?: boolean }) {
  // A container, so pickers lay out by the room they have, not the window's.
  return <div className={cn('@container', tight ? 'px-5 py-2' : 'px-5 py-4')}>{children}</div>
}

function BlockLabel({ title, description }: { title: string; description?: string }) {
  return (
    <div className="mb-3">
      <p className="text-sm text-ink-200">{title}</p>
      {description && <p className="mt-0.5 text-xs text-ink-400">{description}</p>}
    </div>
  )
}

/** Options most people never need, folded away. A real <details>: keyboard and screen readers just work. */
function Advanced({ count, children }: { count: number; children: ReactNode }) {
  return (
    <details className="group">
      <summary className="card-surface flex cursor-pointer list-none items-center gap-3 px-5 py-3.5 [&::-webkit-details-marker]:hidden">
        <span className="min-w-0 flex-1">
          <span className="block text-sm font-semibold text-white">Advanced</span>
          <span className="block text-xs text-ink-400">
            {count} options for troubleshooting. The defaults are right for almost everyone.
          </span>
        </span>
        <ChevronRight className="size-4 text-ink-400 transition-transform group-open:rotate-90" aria-hidden />
      </summary>
      <div className="card-surface mt-3 divide-y divide-ink-700/70">{children}</div>
    </details>
  )
}

/* ---------------------------------------------------------------- status */
type Health = 'ok' | 'warn' | 'off'

function StatusPanel({
  settings,
  diagnostics,
  onOpen,
}: {
  settings: SettingsData
  diagnostics?: Diagnostics
  onOpen: (tab: TabId) => void
}) {
  const webhooks = settings.eventsub_enabled && settings.eventsub_possible
  const freePct = diagnostics?.disk.total ? (diagnostics.disk.free / diagnostics.disk.total) * 100 : null
  const missingTools = diagnostics
    ? ['streamlink', 'yt-dlp', 'ffmpeg'].filter((tool) => !diagnostics.binaries[tool])
    : []

  const items: { label: string; detail: string; health: Health; tab: TabId }[] = [
    settings.twitch_client_id && settings.twitch_client_secret_set
      ? { label: 'Twitch app', detail: 'Credentials stored', health: 'ok', tab: 'twitch' }
      : { label: 'Twitch app', detail: 'Add your app credentials', health: 'warn', tab: 'twitch' },
    webhooks
      ? diagnostics && !diagnostics.eventsub.healthy
        ? { label: 'Go-live detection', detail: 'EventSub needs attention', health: 'warn', tab: 'twitch' }
        : { label: 'Go-live detection', detail: 'Instant, via EventSub', health: 'ok', tab: 'twitch' }
      : { label: 'Go-live detection', detail: 'Polling every 2 minutes', health: 'off', tab: 'twitch' },
    settings.webpush_enabled
      ? { label: 'Notifications', detail: 'On', health: 'ok', tab: 'general' }
      : { label: 'Notifications', detail: 'Off', health: 'off', tab: 'general' },
  ]
  if (diagnostics) {
    items.push(
      diagnostics.paths.media_root_writable
        ? { label: 'Library folder', detail: 'Writable', health: 'ok', tab: 'library' }
        : { label: 'Library folder', detail: 'Not writable', health: 'warn', tab: 'library' },
      freePct !== null && freePct < 10
        ? { label: 'Disk', detail: `${formatBytes(diagnostics.disk.free)} free`, health: 'warn', tab: 'library' }
        : { label: 'Disk', detail: `${formatBytes(diagnostics.disk.free)} free`, health: 'ok', tab: 'library' },
      missingTools.length
        ? { label: 'Tools', detail: `Missing: ${missingTools.join(', ')}`, health: 'warn', tab: 'system' }
        : { label: 'Tools', detail: 'streamlink, yt-dlp and ffmpeg found', health: 'ok', tab: 'system' },
    )
  }
  const problems = items.filter((item) => item.health === 'warn').length

  return (
    <aside aria-label="Status" className="card-surface p-5 lg:sticky lg:top-8">
      <h2 className="text-[15px] font-semibold text-white">
        {problems === 0 ? "Everything's working" : `${problems} ${problems === 1 ? 'thing needs' : 'things need'} attention`}
      </h2>
      <ul className="mt-4 space-y-1">
        {items.map((item) => (
          <li key={item.label}>
            <button
              type="button"
              onClick={() => onOpen(item.tab)}
              className="-mx-2 flex w-[calc(100%+1rem)] items-start gap-3 rounded-xl px-2 py-2 text-left transition-colors hover:bg-ink-800"
            >
              <HealthIcon health={item.health} />
              <span className="min-w-0">
                <span className="block text-[13px] font-medium text-ink-200">{item.label}</span>
                <span className="block text-xs text-ink-400">{item.detail}</span>
              </span>
            </button>
          </li>
        ))}
      </ul>
    </aside>
  )
}

function HealthIcon({ health }: { health: Health }) {
  const shared = 'mt-0.5 grid size-5 shrink-0 place-items-center rounded-full'
  if (health === 'ok')
    return (
      <span className={cn(shared, 'bg-emerald-500/15 text-emerald-300')}>
        <Check className="size-3" strokeWidth={3} aria-label="OK" />
      </span>
    )
  if (health === 'warn')
    return (
      <span className={cn(shared, 'bg-amber-500/15 text-amber-300')}>
        <CircleAlert className="size-3.5" aria-label="Needs attention" />
      </span>
    )
  return (
    <span className={cn(shared, 'bg-ink-700 text-ink-300')}>
      <Minus className="size-3" strokeWidth={3} aria-label="Off" />
    </span>
  )
}

/* ---------------------------------------------------------------- pieces */
function Diag({ label, value }: { label: string; value: string }) {
  return (
    <div className="min-w-0">
      <dt className="text-ink-400">{label}</dt>
      <dd className="mt-0.5 truncate font-mono text-ink-200" title={value}>
        {value}
      </dd>
    </div>
  )
}

function ChangePassword({ username }: { username: string }) {
  const [name, setName] = useState(username)
  const [password, setPassword] = useState('')

  const change = useMutation({
    mutationFn: () => api.changePassword(name, password),
    onSuccess: () => {
      toast.success('Credentials updated')
      setPassword('')
    },
    onError: (error: ApiError) => toast.error(error.message),
  })

  return (
    <Group title="Admin account">
      <Block>
        <div className="grid items-start gap-4 sm:grid-cols-[1fr_1fr_auto]">
          <Field label="Username">
            <Input value={name} onChange={(e) => setName(e.target.value)} />
          </Field>
          <Field label="New password" hint="At least 8 characters.">
            <Input
              type="password"
              value={password}
              autoComplete="new-password"
              onChange={(e) => setPassword(e.target.value)}
            />
          </Field>
          <Button
            variant="secondary"
            onClick={() => change.mutate()}
            loading={change.isPending}
            disabled={password.length < 8}
            // Level with the fields: past the height of their labels.
            className="justify-self-start sm:mt-5.5"
          >
            <KeyRound className="size-4" /> Update
          </Button>
        </div>
      </Block>
    </Group>
  )
}

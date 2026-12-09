import { useQuery } from '@tanstack/react-query'
import { Link } from 'react-router-dom'
import { Activity, Play, Plus, Radio, RefreshCw } from 'lucide-react'
import { api } from '@/lib/api'
import type { Dashboard as DashboardData, LiveChannel } from '@/lib/types'
import {
  Badge,
  Card,
  CardHeader,
  EmptyState,
  LiveBadge,
  PageHeader,
  PlayOverlay,
  Progress,
  Skeleton,
  SkeletonCards,
} from '@/components/ui'
import { cn, formatBytes, formatNumber, formatRelative, formatUptime } from '@/lib/utils'

/** Home: who is live first, then the state of the library and what FlinchTV is doing. */
export default function Home() {
  const { data, isLoading } = useQuery({
    queryKey: ['dashboard'],
    queryFn: api.dashboard,
    refetchInterval: 30_000,
  })

  if (isLoading || !data) {
    return (
      <div className="space-y-7">
        <PageHeader title="Home" description="Loading…" />
        <div className="grid gap-5 lg:grid-cols-3">
          <Skeleton className="aspect-video rounded-(--r-card) lg:col-span-2" />
          <SkeletonCards count={3} className="sm:grid-cols-1 xl:grid-cols-1" cardClassName="h-20" />
        </div>
      </div>
    )
  }

  const live = [...data.live].sort((a, b) => (b.viewers ?? 0) - (a.viewers ?? 0))
  const [featured, ...others] = live
  const beside = others.slice(0, 4)
  const more = others.slice(4)
  const diskUsedPct = data.disk.total ? (data.disk.used / data.disk.total) * 100 : 0
  const detection = data.eventsub.mode === 'webhook' ? 'EventSub webhooks' : 'polling every 2 minutes'

  return (
    <div className="space-y-7">
      <PageHeader
        title="Home"
        description={`${data.channels.live} of your ${data.channels.total} channels ${
          data.channels.live === 1 ? 'is' : 'are'
        } live · go-live detection by ${detection}`}
        actions={
          <Link
            to="/channels?add"
            className={cn(
              'inline-flex h-10 items-center gap-2 rounded-(--r-control) bg-twitch-600 px-4 text-sm font-semibold text-white transition-colors hover:bg-twitch-500',
              'glass:bg-linear-to-b glass:from-[#a66bff] glass:to-[#8136f2] glass:px-5 glass:shadow-[inset_0_1px_0_rgb(255_255_255/0.35),0_8px_24px_rgb(145_70_255/0.35)]',
            )}
          >
            <Plus className="size-4" aria-hidden /> Add channel
          </Link>
        }
      />

      <SetupWarnings data={data} />

      {featured ? (
        <section aria-label="Live now" className="grid gap-5 lg:grid-cols-3">
          <Featured channel={featured} />
          {beside.length > 0 && (
            <div className="flex flex-col gap-3">
              <h2 className="text-[13px] font-semibold text-ink-400">Also live</h2>
              {beside.map((channel) => (
                <LiveRow key={channel.id} channel={channel} />
              ))}
            </div>
          )}
          {more.length > 0 && (
            <div className="grid gap-4 sm:grid-cols-2 lg:col-span-3 xl:grid-cols-4">
              {more.map((channel) => (
                <LiveCard key={channel.id} channel={channel} />
              ))}
            </div>
          )}
        </section>
      ) : (
        <Card>
          <EmptyState
            icon={<Radio className="size-7" />}
            title="Nobody is live right now"
            description="Channels show up here the moment they go live. Turn on go-live notifications in Settings and your devices will tell you too."
          />
        </Card>
      )}

      <section
        aria-label="At a glance"
        className="grid gap-px overflow-hidden rounded-(--r-card) border border-ink-700/70 bg-ink-700/70 sm:grid-cols-2 xl:grid-cols-4 glass:gap-4 glass:overflow-visible glass:border-0 glass:bg-transparent"
      >
        <Stat label="Live now" value={String(data.channels.live)} hint={`of ${data.channels.total} channels`} />
        <Stat
          label="VODs saved"
          value={formatNumber(data.vods.complete ?? 0)}
          hint={`${formatNumber(data.vods.queued ?? 0)} queued · ${formatNumber(data.vods.failed ?? 0)} failed`}
        />
        <Stat label="Library" value={formatBytes(data.disk.library)} hint={`${formatBytes(data.disk.free)} free`}>
          <Progress value={diskUsedPct} className="mt-3" />
        </Stat>
        <Stat
          label="Go-live detection"
          value={data.eventsub.mode === 'webhook' ? 'Instant' : 'Polling'}
          hint={data.eventsub.mode === 'webhook' ? 'EventSub webhooks' : 'Checks every 2 minutes'}
        />
      </section>

      <div className="grid gap-5 lg:grid-cols-2">
        <Card>
          <CardHeader
            title="Activity"
            action={
              <Link to="/jobs" className="text-xs text-twitch-400 hover:underline">
                View all
              </Link>
            }
          />
          {data.logs.length === 0 ? (
            <EmptyState icon={<Activity className="size-6" />} title="No activity yet" />
          ) : (
            <ul className="divide-y divide-ink-700/70">
              {data.logs.slice(0, 8).map((entry) => (
                <li key={entry.id} className="flex items-start justify-between gap-3 px-5 py-3">
                  <div className="min-w-0">
                    <p className="text-sm text-ink-200">{entry.message}</p>
                    <p className="text-xs text-ink-400">{entry.category}</p>
                  </div>
                  <span className="shrink-0 text-xs text-ink-400">{formatRelative(entry.created_at)}</span>
                </li>
              ))}
            </ul>
          )}
        </Card>

        <Card>
          <CardHeader title="Working on" description="Syncs, downloads and library writes in flight." />
          {data.jobs.length === 0 ? (
            <EmptyState icon={<RefreshCw className="size-6" />} title="Nothing running" />
          ) : (
            <ul className="divide-y divide-ink-700/70">
              {data.jobs.map((job) => (
                <li key={job.id} className="flex items-center justify-between gap-3 px-5 py-3">
                  <div className="min-w-0">
                    <p className="truncate text-sm text-ink-200">{job.type}</p>
                    <p className="truncate text-xs text-ink-400">{job.message ?? job.key ?? '—'}</p>
                  </div>
                  <Badge tone={job.state === 'running' ? 'info' : 'neutral'}>{job.state}</Badge>
                </li>
              ))}
            </ul>
          )}
        </Card>
      </div>
    </div>
  )
}

/** The most-watched live channel, large, with the way in front and centre. */
function Featured({ channel }: { channel: LiveChannel }) {
  return (
    <Link
      to={`/watch/${channel.login}`}
      className={cn(
        'group relative block aspect-video overflow-hidden rounded-(--r-card) bg-ink-800 lg:col-span-2',
        'glass:shadow-[0_30px_70px_rgb(0_0_0/0.45),inset_0_0_0_1px_rgb(255_255_255/0.12)]',
      )}
    >
      <img src={channel.thumbnail_url} alt="" className="absolute inset-0 size-full object-cover" />
      <span
        aria-hidden
        className="absolute inset-0 bg-linear-to-b from-transparent from-40% to-black/90 glass:to-black/60"
      />
      <span className="absolute top-4 left-4 flex items-center gap-2">
        <LiveBadge />
        <span className="rounded-md bg-black/70 px-2 py-0.5 text-xs font-semibold text-white glass:rounded-full glass:border glass:border-white/20 glass:bg-white/12 glass:backdrop-blur-md">
          {formatNumber(channel.viewers)} watching
        </span>
      </span>
      <span
        className={cn(
          'absolute inset-x-0 bottom-0 flex items-end gap-5 p-5 sm:p-7',
          'glass:inset-x-4 glass:bottom-4 glass:items-center glass:rounded-[1.25rem] glass:border glass:border-white/14 glass:bg-black/35 glass:p-4 glass:pl-5 glass:shadow-[inset_0_1px_0_rgb(255_255_255/0.2)] glass:backdrop-blur-xl glass:backdrop-saturate-150 sm:glass:p-4 sm:glass:pl-5',
        )}
      >
        <span className="min-w-0 flex-1">
          <span className="flex items-center gap-2.5 text-sm text-ink-200">
            <img src={channel.avatar_url} alt="" className="size-7 rounded-full bg-ink-700" />
            <span className="truncate">
              <span className="font-semibold text-white">{channel.display_name}</span>
              {channel.game && ` · ${channel.game}`} · {formatUptime(channel.started_at)}
            </span>
          </span>
          <span className="mt-2 line-clamp-2 text-xl font-bold tracking-tight text-white sm:text-2xl">
            {channel.title ?? 'Untitled stream'}
          </span>
        </span>
        <span className="hidden h-11 shrink-0 items-center gap-2 rounded-(--r-control) bg-white px-5 text-sm font-bold text-ink-950 shadow-lg transition-transform group-hover:scale-105 sm:inline-flex">
          <Play className="size-4 fill-current" aria-hidden /> Watch
        </span>
      </span>
    </Link>
  )
}

function LiveRow({ channel }: { channel: LiveChannel }) {
  return (
    <Link
      to={`/watch/${channel.login}`}
      className="group -mx-2 flex gap-3 rounded-2xl p-2 transition-colors hover:bg-ink-800 glass:mx-0 glass:card-surface glass:hover:bg-ink-700"
    >
      <span className="relative aspect-video w-32 shrink-0 overflow-hidden rounded-xl bg-ink-800">
        <img src={channel.thumbnail_url} alt="" className="size-full object-cover" loading="lazy" />
        <span className="absolute bottom-1.5 left-1.5 rounded-md bg-black/75 px-1.5 py-0.5 text-[11px] font-semibold text-white">
          {formatNumber(channel.viewers)}
        </span>
      </span>
      <span className="min-w-0 py-0.5">
        <span className="block truncate text-sm font-semibold text-white">{channel.display_name}</span>
        <span className="mt-0.5 line-clamp-2 text-[13px] leading-snug text-ink-300">
          {channel.title ?? 'Untitled stream'}
        </span>
        {channel.game && <span className="mt-1 block truncate text-xs text-ink-400">{channel.game}</span>}
      </span>
    </Link>
  )
}

function LiveCard({ channel }: { channel: LiveChannel }) {
  return (
    <Link to={`/watch/${channel.login}`} className="group card-surface overflow-hidden transition-colors hover:border-twitch-500/60">
      <div className="relative">
        <img src={channel.thumbnail_url} alt="" className="aspect-video w-full bg-ink-800 object-cover" loading="lazy" />
        <PlayOverlay />
      </div>
      <div className="space-y-1.5 p-3.5">
        <div className="flex items-center gap-2">
          <img src={channel.avatar_url} alt="" className="size-6 rounded-full bg-ink-700" loading="lazy" />
          <span className="min-w-0 flex-1 truncate text-sm font-semibold text-white">{channel.display_name}</span>
          <span className="text-xs text-ink-400 tabular-nums">{formatNumber(channel.viewers)}</span>
        </div>
        <p className="line-clamp-2 text-xs text-ink-300">{channel.title ?? 'Untitled stream'}</p>
      </div>
    </Link>
  )
}

function SetupWarnings({ data }: { data: DashboardData }) {
  const warnings: string[] = []
  if (!data.setup.twitch) warnings.push('Twitch credentials are missing — nothing can be tracked.')
  if (data.eventsub.enabled && !data.eventsub.healthy && data.eventsub.total > 0)
    warnings.push('Some EventSub subscriptions are unhealthy — check Settings → Twitch.')
  if (data.eventsub.enabled && !data.eventsub.possible)
    warnings.push('EventSub is enabled but no public HTTPS URL is set — falling back to polling.')

  if (warnings.length === 0) return null

  return (
    <div className="space-y-2">
      {warnings.map((warning) => (
        <div
          key={warning}
          className="rounded-(--r-card) border border-amber-500/30 bg-amber-500/10 px-4 py-2.5 text-xs text-amber-200"
        >
          {warning}{' '}
          <Link to="/settings#twitch" className="underline">
            Open settings
          </Link>
        </div>
      ))}
    </div>
  )
}

function Stat({
  label,
  value,
  hint,
  children,
}: {
  label: string
  value: string
  hint?: string
  children?: React.ReactNode
}) {
  return (
    <div className="bg-ink-900 px-5 py-4 simple:bg-[#11121a] glass:card-surface">
      <p className="text-xs font-medium text-ink-400">{label}</p>
      <p className="mt-1 text-2xl font-bold tracking-tight text-white tabular-nums">{value}</p>
      {hint && <p className="mt-0.5 text-xs text-ink-400">{hint}</p>}
      {children}
    </div>
  )
}

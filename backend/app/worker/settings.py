"""The background jobs and their schedule, run in-process by app.worker.queue."""

from __future__ import annotations

from app.worker import tasks
from app.worker.queue import cron

FUNCTIONS = [
    tasks.reconcile_eventsub,
    tasks.prune_eventsub_messages,
    tasks.poll_live,
    tasks.handle_stream_online,
    tasks.handle_stream_offline,
    tasks.notify_live,
    tasks.sync_vods,
    tasks.sync_all_vods,
    tasks.download_vod,
    tasks.retention_sweep,
    tasks.publish_channel,
    tasks.publish_channel_by_login,
    tasks.publish_all,
    tasks.refresh_artwork,
    tasks.token_maintenance,
    tasks.check_chat_accounts,
    tasks.prune_jobs,
]

CRON_JOBS = [
    # Go-live safety net. Cheap (one Helix call for up to 100 channels) and the
    # only detection mechanism when EventSub is unavailable.
    cron(tasks.poll_live, minute=set(range(0, 60, 2)), run_at_startup=True),
    # Keep Twitch's subscription list in sync with our enabled channels.
    cron(tasks.reconcile_eventsub, minute={7}, run_at_startup=True),
    # Periodic VOD catalogue refresh in case an offline event was missed.
    cron(tasks.sync_all_vods, hour={1, 7, 13, 19}, minute={11}),
    cron(tasks.retention_sweep, hour={3}, minute={17}),
    cron(tasks.refresh_artwork, hour={4}, minute={23}),
    cron(tasks.token_maintenance, minute={31}),
    # Twitch requires it: at startup, and every hour after that.
    cron(tasks.check_chat_accounts, minute={43}, run_at_startup=True),
    cron(tasks.prune_eventsub_messages, hour={5}, minute={5}),
    cron(tasks.prune_jobs, hour={5}, minute={35}),
]

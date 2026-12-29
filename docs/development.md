# Development

## Layout

```
backend/
  app/
    main.py              FastAPI app, static SPA mount
    static_files.py      serves the web build: precompressed, cached for good
    compression.py       gzip for API answers and playlists, never for streams
    config.py            env-driven process config (paths, secret)
    db.py                async SQLite engine, create_all + additive migrations
    models.py            SQLModel tables
    schemas.py           pydantic request/response models
    security.py          admin session cookie + tuner-key guards
    crypto.py            Fernet secret encryption, argon2 password hashing
    util.py              time, filename sanitising, Twitch parsing helpers
    routers/
      api_auth.py        login / logout / setup wizard
      api_settings.py    settings, connection tests
      api_channels.py    channel CRUD + sync/publish/preview
      api_vods.py        VOD listing and per-VOD actions
      api_chat.py        connecting a device's Twitch account, sending chat
      api_system.py      dashboard, jobs, logs, diagnostics, SSE feed
      tuner.py           M3U + XMLTV for Jellyfin's Live TV
      hls.py             HLS proxy, ad handling, hold segment, VOD redirects
      eventsub.py        Twitch webhook receiver
    services/
      twitch.py          Helix client + app-token lifecycle
      category_art.py    box art for the category a channel is streaming
      chat_accounts.py   each device's Twitch sign-in, token renewal, sending
      resolver.py        streamlink/yt-dlp -> playable url, with caching
      hls.py             playlist rewriting + Twitch ad detection  <-- most tested
      adblock.py         backup-stream search: the recording, the TV apps' streams, then other player types
      reopened.py        last resort for a midroll: Twitch's mobile stream, reopened every few seconds
      recording.py       the channel's in-progress recording, cut into live segments
      stream_session.py  per-channel output continuity, ad-break coverage
      tuner.py           M3U / XMLTV generation
      library.py         .strm / NFO / artwork writing, pruning
      episodes.py        deterministic season/episode numbering
      channels.py        channel add/refresh, live-state transitions
      vods.py            catalogue sync, yt-dlp archiving, retention
      eventsub.py        signature verification + subscription reconciler
      events.py          in-process event bus for SSE
      settings_store.py  settings singleton with decrypted accessors
    worker/
      settings.py        job list and cron schedule
      tasks.py           all background jobs
      queue.py           enqueue helper shared with the API
  tests/                 pytest suite
frontend/
  src/
    App.tsx              routing + auth gating
    lib/                 api client, types, formatters, SSE hook, lazy pages
    components/          ui.tsx primitives, Layout
    pages/               Setup, Login, Dashboard, Channels, Vods, Jobs, Settings
docker/                  Dockerfile, entrypoint, Caddyfile
```

## The ad-break hold segment

`backend/app/assets/hold.ts` is the black, silent second served while an ad
break is waiting on a clean backup stream. It is committed as a file rather than
generated at runtime, deliberately: nothing on the playback path should need
ffmpeg, and a break is the worst possible moment to discover it is missing.

Regenerate it only if the shape needs to change:

```bash
ffmpeg -y \
  -f lavfi -i color=c=black:s=640x360:r=30:d=1 \
  -f lavfi -i anullsrc=channel_layout=stereo:sample_rate=48000 \
  -t 1 -shortest -c:v libx264 -profile:v baseline -g 30 -pix_fmt yuv420p \
  -c:a aac -b:a 64k -f mpegts backend/app/assets/hold.ts
```

48 kHz matches Twitch's audio, so a seam into or out of a hold is not also an
audio sample-rate change. The file is served re-stamped by its `seq` (see
`retime_ts` in `routers/hls.py`), so its own starting timestamp does not
matter, but its length must stay one second - `HOLD_SEGMENT_SECONDS`.

Baseline profile and a keyframe every frame are the point: it has to be
decodable by anything, starting from any segment, with no reference to what
played before it. It is marked `binary` in `.gitattributes` so the `.ts`
extension does not get it treated as TypeScript and eol-normalised.

`hold.mp4` is the same second as fragmented MP4. Twitch delivers some channels
that way, and a player cannot change container in the middle of a stream, so an
MPEG-TS hold froze it. The track order (audio, then video) and the 48 kHz stereo
audio follow Twitch's own segments. The server splits it into the header that
`#EXT-X-MAP` names and the fragment, and re-stamps the fragment by `seq` (see
`services/fmp4.py`):

```bash
ffmpeg -y \
  -f lavfi -i anullsrc=channel_layout=stereo:sample_rate=48000 \
  -f lavfi -i color=c=black:s=640x360:r=30:d=1 -map 0:a -map 1:v \
  -c:v libx264 -profile:v main -g 30 -bf 0 -pix_fmt yuv420p -video_track_timescale 90000 \
  -c:a aac -b:a 64k -frames:a 47 -frames:v 30 -use_editlist 0 -avoid_negative_ts make_zero \
  -map_metadata -1 -fflags +bitexact -flags:v +bitexact -flags:a +bitexact \
  -movflags +empty_moov+default_base_moof+frag_custom -f mp4 backend/app/assets/hold.mp4
```

## Running without Docker

Needs Python 3.12+, Node 22+, and `ffmpeg` / `streamlink` / `yt-dlp` on `PATH`.

```bash
cd backend
python -m venv .venv
.venv/bin/pip install -r requirements-dev.txt

export FLINCHTV_SESSION_SECRET=dev-secret
export FLINCHTV_CONFIG_DIR=../data/config
export FLINCHTV_MEDIA_ROOT=../data/media

.venv/bin/python -m uvicorn app.main:app --reload --port 8730
```

Second terminal (Vite dev server proxies `/api`, `/tuner`, `/hls` to `:8730`):

```bash
cd frontend && npm install && npm run dev   # http://localhost:5173
```

> On Windows, `greenlet` and `lxml` may not have wheels for the newest Python releases. Use Python
> 3.12, or just develop against the Docker image.

## Tests

```bash
cd backend
python -m pytest -q                 # 356 tests
python -m ruff check .
ty check                            # advisory

cd ../frontend
npm run build                       # includes tsc type checking; writes .br/.gz
```

The test suite deliberately concentrates on the fragile, high-value logic:

| File | Covers |
|---|---|
| `test_hls.py` | Twitch ad-segment detection and playlist rewriting |
| `test_tuner.py` | M3U ↔ XMLTV id consistency, guide window, offline handling |
| `test_fmp4.py` | channels delivered as fragmented MP4: headers per segment, the MP4 hold |
| `test_performance.py` | compression, static files, caches and counts answer the same as without them |
| `test_library.py` | paths, NFO contents, idempotency, pruning, archive/strm modes |
| `test_twitch.py` | token caching, 401 refresh, pagination, EventSub payloads (respx) |
| `test_eventsub.py` | HMAC verification and timestamp freshness |
| `test_util_and_episodes.py` | filename sanitising, duration parsing, episode numbering |

No test makes a real network call or spawns a real subprocess.

## Adding a background job

1. Write `async def my_job(ctx, ...)` in `app/worker/tasks.py`, wrapping the body in
   `async with job_record("my_job", key=...) as job:` so it shows up in the Activity page.
2. Add it to `FUNCTIONS` in `app/worker/settings.py` (and `CRON_JOBS` if scheduled).
3. Enqueue it with `await enqueue("my_job", arg, job_id="my_job:unique")` — passing `job_id` makes
   the enqueue idempotent, which matters because several code paths trigger the same work.

## Schema changes

`init_db()` runs `create_all` plus automatic `ALTER TABLE … ADD COLUMN` for any new columns, so
adding a nullable column requires no migration step for users. Renames, type changes and drops are
**not** handled — those would need a real migration tool (Alembic) adding at that point.

## Design notes

- **Jellyfin only ever sees our URLs.** Twitch tokens expire in minutes; ours never do. This is why
  the HLS proxy and the `/vod/{id}` redirect exist rather than writing Twitch URLs into `.strm`
  files.
- **Segments are redirected, not proxied,** by default. Rewriting a few KB of playlist text is
  cheap; relaying gigabytes of video is not.
- **Episode numbers are computed, not sequential,** so two instances of FlinchTV pointed at the same
  channel produce identical numbering and nothing renumbers when an old VOD is discovered late.
- **Writes are atomic** (temp file + `os.replace`) so a Jellyfin scan never reads a half-written NFO.
- **The ad heuristic is isolated** in `services/hls.py`. Twitch will change its format; that file and
  its tests are the only things that should need touching.

<p align="center">
  <img src="backend/app/icons/icon-512.png" width="128" height="128" alt="FlinchTV icon" />
</p>

<h1 align="center">FlinchTV</h1>

<p align="center">
  <strong>Self-hosted Twitch, without the ads.</strong><br />
  Watch your channels ad-free, get go-live alerts on every device, archive VODs,
  and bring it all into Jellyfin if you want to.
</p>

<p align="center">
  <a href="LICENSE"><img alt="License: AGPL-3.0" src="https://img.shields.io/badge/license-AGPL--3.0-9146ff" /></a>
  <a href="https://github.com/wyatts97/flinchtv/stargazers"><img alt="GitHub stars" src="https://img.shields.io/github/stars/wyatts97/flinchtv?color=9146ff" /></a>
  <a href="https://github.com/wyatts97/flinchtv/issues"><img alt="Open issues" src="https://img.shields.io/github/issues/wyatts97/flinchtv?color=9146ff" /></a>
  <a href="https://github.com/wyatts97/flinchtv/commits/main"><img alt="Last commit" src="https://img.shields.io/github/last-commit/wyatts97/flinchtv?color=9146ff" /></a>
</p>

<p align="center">
  <img alt="Python 3.12+" src="https://img.shields.io/badge/python-3.12%2B-3776ab?logo=python&logoColor=white" />
  <img alt="FastAPI" src="https://img.shields.io/badge/FastAPI-009688?logo=fastapi&logoColor=white" />
  <img alt="React 19" src="https://img.shields.io/badge/react-19-149eca?logo=react&logoColor=white" />
  <img alt="TypeScript" src="https://img.shields.io/badge/TypeScript-3178c6?logo=typescript&logoColor=white" />
  <img alt="Docker Compose" src="https://img.shields.io/badge/docker-compose-2496ed?logo=docker&logoColor=white" />
  <img alt="Installable PWA" src="https://img.shields.io/badge/PWA-installable-5a0fc8?logo=pwa&logoColor=white" />
</p>

<p align="center">
  <a href="#features">Features</a> ·
  <a href="#quick-start">Quick start</a> ·
  <a href="#configuration">Configuration</a> ·
  <a href="#how-it-works">How it works</a> ·
  <a href="#tech-stack">Tech stack</a> ·
  <a href="#faq">FAQ</a> ·
  <a href="#development">Development</a> ·
  <a href="#contributing">Contributing</a>
</p>

<p align="center">
  <img src="docs/images/hero.webp" width="900" alt="FlinchTV playing a live channel with chat beside it and an ad break being skipped, next to the home screen on a phone" />
</p>

---

## About

FlinchTV is a small server you run at home, on a NAS or on a VPS. Tell it which Twitch channels you
follow and it gives you a web app to watch them at full quality with the ads taken out, push
notifications the moment a channel goes live, and an archive of past broadcasts. If you use
[Jellyfin](https://jellyfin.org), it can also turn every channel into a Live TV channel with a
real programme guide, and every past broadcast into an episode.

Everything is configured from the browser. One container, one SQLite database, no external
services beyond Twitch itself.

## Features

### Watch

- **Ad-free player.** Plays the channel at full quality. When Twitch starts an ad break, FlinchTV
  carries on from a clean copy of the same stream, usually the channel's own recording of the
  broadcast, and switches back when the break ends. If there is no clean copy, the last frame
  stays on screen with a short *Skipping an ad break* note instead of an ad.
- **Built for long sessions.** Picture-in-picture, theater mode,
  [keyboard shortcuts](#keyboard-shortcuts) and automatic recovery from stalls.
- **Low server load.** The browser player normally fetches video straight from Twitch's CDN; your
  server hands out playlists, and relays video only while it covers an ad break.

### Chat

- **Native chat panel.** Emotes (7TV, BTTV and FFZ included), badges, replies, subs and raids, with
  filters for mods and mentions, and emote spam counted instead of listed. No Twitch login needed
  to read it. In full screen it floats over the picture.
- **Send and reply.** Connect your Twitch account from the panel; each device connects its own. The
  emote button opens a searchable list, or a wheel of your favourites when you hold it.

### Get alerted

- **Push notifications.** Every subscribed device gets a push when a channel goes live, and tapping
  it opens the stream.
- **Installable app.** FlinchTV is a PWA for phone and desktop, with a purple or dark icon per
  device.
- **Instant go-live detection.** Twitch EventSub webhooks when you have a public HTTPS address, with
  automatic polling when you don't.

### Archive

- **Past broadcasts, kept your way.** Save each channel's VODs as zero-storage links that always
  resolve to a fresh Twitch URL, or as full downloads with retention rules.

### Jellyfin (optional)

- **Live TV.** A dynamic M3U tuner and XMLTV guide, showing each channel's title, category and
  viewer count. Ads are skipped here too, at full quality.
- **Series.** Each channel becomes a show and each broadcast an episode, with NFO metadata, artwork
  and stable numbering.

> [!NOTE]
> FlinchTV is for personal use with content you are entitled to access. You are responsible for
> complying with the [Twitch Terms of Service](https://www.twitch.tv/p/legal/terms-of-service/)
> and Developer Agreement.

## Quick start

### Prerequisites

- [Docker](https://docs.docker.com/get-docker/) with Compose
- A Twitch application, for its Client ID and Secret. Create one at
  [dev.twitch.tv/console/apps](https://dev.twitch.tv/console/apps) with client type
  **Confidential**.

### Run it

**1. Get the code**

```bash
git clone https://github.com/wyatts97/flinchtv.git
cd flinchtv
cp .env.example .env
```

**2. Generate a session secret** and paste it into `.env` as `FLINCHTV_SESSION_SECRET`:

```bash
python3 -c "import secrets; print(secrets.token_urlsafe(48))"
# or: openssl rand -hex 32
```

**3. Start it**

```bash
docker compose up -d
```

This builds the image from source. To download a ready-made one instead (Intel/AMD and ARM 64-bit),
add `FLINCHTV_IMAGE=ghcr.io/wyatts97/flinchtv:latest` to `.env` and run `docker compose pull` first.

**4. Open http://localhost:8730** (or your server's address) and follow the setup wizard: create
the admin account, enter the Twitch app credentials, and choose how go-live is detected. Then
add the channels you follow on the **Channels** page.

### HTTPS, notifications and EventSub

Browsers only allow push notifications and app installs over HTTPS (except on `localhost`), and
Twitch only delivers EventSub webhooks to a public HTTPS address. The bundled Caddy profile gets
you a certificate automatically. Set `FLINCHTV_DOMAIN` (and optionally `CADDY_EMAIL`) in `.env`,
point the domain at your server, then:

```bash
docker compose --profile with-caddy up -d
```

Enter the same `https://` address under **Settings → URLs & go-live → Public HTTPS URL** to turn
on EventSub.

### Install the app

1. Open FlinchTV over HTTPS.
2. Choose an icon under **Settings → App icon**, then install: **Install app** in Settings or the
   browser's install button. On iPhone or iPad, tap **Share → Add to Home Screen** and open
   FlinchTV from the home screen. iOS only allows push in installed apps.
3. **Settings → Go-live notifications → Enable notifications**, once per device. **Send test**
   confirms it works. Mute channels with the bell on the Channels page.

### Updating

```bash
git pull
docker compose up -d --build
```

With the ready-made image:

```bash
git pull
docker compose pull
docker compose up -d
```

What changed is listed under [Releases](https://github.com/wyatts97/flinchtv/releases).

## Configuration

Only paths and the session secret come from the environment (see [`.env.example`](.env.example)).
**Everything else is set in the web UI** and stored in SQLite, with credentials encrypted at rest.

| Variable | Default | Purpose |
|---|---|---|
| `FLINCHTV_SESSION_SECRET` | none | **Required.** Signs admin session cookies |
| `FLINCHTV_IMAGE` | `flinchtv:local` | Image to run; set to `ghcr.io/wyatts97/flinchtv:latest` to skip building |
| `FLINCHTV_PORT` | `8730` | Published HTTP port |
| `FLINCHTV_PUBLIC_BASE_URL` | empty | Public HTTPS URL; enables EventSub webhooks |
| `CONFIG_ROOT` | `./data/config` | Database, encryption key and logs |
| `MEDIA_ROOT` | `./data/media` | Archived VODs and Jellyfin library files |
| `PUID` / `PGID` | `1000` | User and group the files are written as |
| `TZ` | `UTC` | Container time zone |
| `FLINCHTV_LOG_LEVEL` | `INFO` | `DEBUG` for verbose logs |
| `FLINCHTV_LOG_FORMAT` | `console` | `json` for structured logs |
| `FLINCHTV_DOMAIN` | `localhost` | Domain for the `with-caddy` profile |
| `CADDY_EMAIL` | empty | Let's Encrypt contact for the `with-caddy` profile |

> [!IMPORTANT]
> `CONFIG_ROOT` holds the database and `secret.key`, the key that decrypts your stored credentials.
> Back up both together, and never commit them or your `.env`.

### Keyboard shortcuts

| Key | Action |
|---|---|
| <kbd>Space</kbd> / <kbd>K</kbd> | Play or pause |
| <kbd>M</kbd> | Mute |
| <kbd>F</kbd> | Full screen |
| <kbd>T</kbd> | Theater mode |
| <kbd>C</kbd> | Show or hide chat |
| <kbd>L</kbd> | Jump to live |

### Using Jellyfin

Jellyfin **12.0 or newer** is required (10.11 and earlier are not supported).

1. Add an *M3U Tuner* pointing at FlinchTV's playlist URL.
2. Add an XMLTV guide provider.
3. Mount `MEDIA_ROOT` into Jellyfin as a *Shows* library.

**Settings → Add to Jellyfin** shows the exact URLs. Read
**[docs/jellyfin-setup.md](docs/jellyfin-setup.md)** before you start: three library settings must
be right or the library will look wrong.

## How it works

```mermaid
flowchart TB
    twitch["<b>Twitch</b><br/>Helix API · EventSub · playback"]

    subgraph flinch["FlinchTV: one container, one SQLite database"]
        api["<b>FastAPI</b><br/>dashboard API · ad-free playlists<br/>tuner · VOD resolver · webhooks"]
        jobs["<b>Background jobs</b><br/>channel sync · downloads<br/>retention"]
    end

    twitch <--> api
    twitch --> jobs
    api --> web["<b>Web app / PWA</b><br/>player · chat · alerts"]
    api --> tv["<b>Jellyfin Live TV</b><br/>/tuner/playlist.m3u<br/>/tuner/guide.xml"]
    jobs --> lib["<b>MEDIA_ROOT library</b><br/>.strm · .nfo · artwork<br/>Jellyfin Shows"]
```

- **Ads.** Twitch inserts ads into live playback sessions, but not into the recording it makes of
  the broadcast, which runs a few seconds behind. FlinchTV watches every playlist for ad markers and
  covers a break from that recording, cut back into the live segments it is made of, so the player
  sees one continuous stream. The recording is relayed through your server while a break lasts. For
  channels that keep no public recording it falls back to a few spare sessions, and shows whichever
  of them is clean.
- **Stable URLs.** Jellyfin and `.strm` files only ever see FlinchTV's own URLs (`/stream/…`,
  `/vod/…`). Short-lived Twitch tokens are re-resolved behind them, so playback and archived
  episodes keep working after Twitch's signed URLs expire.
- **Library layout.** Each broadcast is numbered by date (season = year,
  episode = `day_of_year × 10 + index`), so episodes sort chronologically and never get
  renumbered:

  ```
  /media/twitch/
  └── Example Streamer/
      ├── tvshow.nfo  poster.jpg  fanart.jpg
      └── Season 2026/
          ├── Example Streamer - S2026E0630 - Ranked grind.strm
          ├── Example Streamer - S2026E0630 - Ranked grind.nfo
          └── Example Streamer - S2026E0630 - Ranked grind-thumb.jpg
  ```

## Tech stack

| Layer | Built with |
|---|---|
| Backend | Python 3.12, [FastAPI](https://fastapi.tiangolo.com), Uvicorn, SQLModel + SQLite (aiosqlite), HTTPX, structlog |
| Streaming | Twitch's playback API, HLS playlist rewriting, [streamlink](https://streamlink.github.io), [yt-dlp](https://github.com/yt-dlp/yt-dlp), ffmpeg |
| Frontend | [React 19](https://react.dev), TypeScript, [Vite](https://vite.dev), [Tailwind CSS 4](https://tailwindcss.com), TanStack Query, [hls.js](https://github.com/video-dev/hls.js) |
| App & alerts | Installable PWA, service worker, Web Push (VAPID, pywebpush) |
| Security | Argon2 password hashing, encrypted credentials (cryptography), signed sessions, rate limiting |
| Deployment | Docker multi-stage build, Docker Compose, optional [Caddy](https://caddyserver.com) for automatic HTTPS |

## FAQ

<details>
<summary><strong>Do I need Jellyfin?</strong></summary>

No. The web app, player, chat, alerts and archive all work without it.
</details>

<details>
<summary><strong>Do I need a domain or HTTPS?</strong></summary>

Not to watch or archive. Without HTTPS, FlinchTV polls Twitch to detect go-live. You need it for
push notifications, installing the app on other devices, and instant EventSub detection.
</details>

<details>
<summary><strong>Why does the picture sometimes pause during an ad break?</strong></summary>

FlinchTV found no clean copy of the stream, so it holds until one appears or the break ends. This is
most common on channels that don't store past broadcasts. See
[Troubleshooting](docs/troubleshooting.md#the-picture-freezes-or-goes-black-during-ad-breaks).
</details>

<details>
<summary><strong>How much disk space do VODs use?</strong></summary>

Almost none as links. Full downloads of a 1080p stream are roughly 2–8 GB per hour; use the
retention rules to cap them.
</details>

<details>
<summary><strong>Something isn't working. Where do I look?</strong></summary>

Start with **Settings → Diagnostics** and the **Activity** page, then
[docs/troubleshooting.md](docs/troubleshooting.md).
</details>

## Documentation

| Guide | What's in it |
|---|---|
| [Jellyfin setup](docs/jellyfin-setup.md) | Tuner, guide, and the library settings that matter |
| [Troubleshooting](docs/troubleshooting.md) | Nothing plays, no episodes, wrong metadata, ads still showing |
| [Development](docs/development.md) | Running without Docker, tests, project layout |
| [Jellyfin plugin notes](docs/jellyfin-plugin.md) | Why ad skipping lives in the stream rather than in a Jellyfin plugin |

## Development

Requires Python 3.12+, Node 22+, and `ffmpeg`, `streamlink` and `yt-dlp` on your `PATH`.

```bash
# Backend (http://localhost:8730)
cd backend
python -m venv .venv && .venv/bin/pip install -r requirements-dev.txt
FLINCHTV_SESSION_SECRET=dev-secret .venv/bin/python -m uvicorn app.main:app --reload --port 8730

# Frontend (http://localhost:5173, proxies the API to :8730)
cd frontend
npm install && npm run dev
```

Tests and build:

```bash
cd backend && .venv/bin/python -m pytest -q
cd frontend && npm run build
```

Project layout:

```
backend/    FastAPI app, background jobs and the pytest suite
frontend/   React app, service worker and icons
docker/     Dockerfile, entrypoint and Caddyfile
docs/       Setup, troubleshooting and development guides
```

App icons are generated by `frontend/scripts/make_icons.py` (needs Pillow and NumPy). See
[docs/development.md](docs/development.md) for more.

## Contributing

Issues and pull requests are welcome. For anything bigger than a small fix, open an issue first to
talk it through.

1. Fork the repository and create a branch.
2. Make your change, with tests where they make sense.
3. Run `python -m pytest -q` in `backend` and `npm run build` in `frontend`.
4. Open a pull request that says what changed and why.

When reporting a bug, please remove tokens, tuner keys and private addresses from any logs you paste.

## Credits

Ad blocking follows the technique worked out by **[TTV AB](https://github.com/GosuDRM/TTV-AB)** by
GosuDRM: the backup-stream strategy (`backend/app/services/adblock.py`), its fast low-quality
bridge and hold segment (`backend/app/services/stream_session.py`), and the ad-progress signalling
(`backend/app/services/ad_events.py`). Covering a break from the channel's recording
(`backend/app/services/recording.py`) is an idea from its version 42. Used under its MIT-based licence with attribution, and
reimplemented from observed behaviour; no source was copied.

Further refinements come from
**[Alternate Player for Twitch.tv](https://addons.mozilla.org/firefox/addon/twitch_5/)** by
Alexander Choporov (CoolCmd), BSD-3-Clause: the `picture-by-picture` player type, starting the
backup search as soon as an ad pod appears at the live edge, and the shape of the replayed ad
telemetry. Reimplemented from observed behaviour; no source was copied.

Covering breaks with the streams Twitch gives its PlayStation 4 and Apple TV apps, and reopening its
mobile player's through a midroll (`backend/app/services/reopened.py`), are findings of
**[VideoAdBlockForTwitch](https://github.com/cleanlock/VideoAdBlockForTwitch)** by cleanlock,
GPL-3.0. Reimplemented; no source was copied.

FlinchTV is not affiliated with or endorsed by Twitch or Jellyfin.

## License

FlinchTV is free software, licensed under the
**[GNU Affero General Public License v3.0](LICENSE)**. You may use, study, modify and share it. If
you distribute it, or let other people use a modified version over a network, you must make your
source code available under the same license.

<p align="right"><a href="#flinchtv">Back to top ↑</a></p>

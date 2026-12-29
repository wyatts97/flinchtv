# Troubleshooting

Start with **Settings → Diagnostics** in the UI — it shows binary versions, whether the media root
is writable, free disk space and EventSub health. Then **Activity** shows every job and its result.

```bash
docker compose logs -f flinchtv
```

---

## Channels do not appear in Jellyfin's Live TV

1. Fetch the playlist yourself:
   ```bash
   curl -s "http://localhost:8730/tuner/playlist.m3u?key=YOUR_KEY"
   ```
   - Empty apart from `#EXTM3U`? The channels are disabled, or **Show in Live TV guide** is off.
   - `403 Invalid or missing tuner key`? The `?key=` in Jellyfin is stale — copy it again from
     Settings.
2. Check the URL is reachable **from the Jellyfin container**, not just your browser:
   ```bash
   docker compose exec jellyfin curl -sI "http://flinchtv:8730/api/health"
   ```
   `localhost` in the tuner URL is the single most common mistake.
3. Re-save the tuner in Jellyfin to force a channel refresh.

## A channel plays nothing / errors immediately

```bash
curl -s -o /dev/null -w "%{http_code}\n" "http://localhost:8730/stream/SOMELOGIN.ts?key=YOUR_KEY" --max-time 15
```

| Response | Meaning |
|---|---|
| `200` and bytes keep arriving | FlinchTV is streaming; the problem is in Jellyfin — see *stutters, pauses* below. |
| `503 … is offline` | The channel genuinely is not live. |
| `503 could not start …` | streamlink failed to start the stream. The message carries streamlink's own reason. |
| `503 all N live stream slots are in use` | Raise `FLINCHTV_MAX_LIVE_STREAMS`, or stop streams nobody is watching. |
| `404 channel … is not tracked` | Login mismatch; the channel was renamed on Twitch. |

To test streamlink directly, run the same kind of command FlinchTV runs:

```bash
docker compose exec flinchtv streamlink --stdout \
  --twitch-access-token-param playerType=picture-by-picture \
  https://www.twitch.tv/SOMELOGIN best | head -c 1000000 | wc -c
```

Common causes: an outdated streamlink after a Twitch backend change (`docker compose pull &&
docker compose up -d`), subscriber-only content (add a user OAuth token in Settings), or the host
being geo/IP-blocked by Twitch.

## One channel works in Streamyfin but not in the Jellyfin web UI

Almost always an ad difference between the two channels, not a client difference.
A Twitch user OAuth token only yields an ad-free playlist for channels the account
is **subscribed** to (or everywhere, with Turbo); every other channel still gets
ads stitched in.

On Jellyfin 10.11 this also had a client-side component: Streamyfin played the HLS
URL natively and kept retrying a playlist, while the web UI was driven by ffmpeg
on the server, which gives up quickly. **On 12.0 both clients go through that same
server-side ffmpeg**, so the two should now fail and succeed together. If they
still differ on 12.0, the cause is the ad difference above, not the client.

Confirm it by comparing a working and a failing channel while both are live:

```bash
curl -s "http://localhost:8730/api/debug/hls/FAILING?fmt=json" | jq '.upstream, .result'
```

`upstream.ad_segments > 0` with `result.ad_pod: true` means the channel is in a
break. Then time the endpoint itself — it must answer promptly even mid-break:

```bash
curl -s -o /dev/null -w '%{http_code} %{time_total}\n' "http://localhost:8730/hls/FAILING/master.m3u8?key=YOUR_KEY"
```

Anything above a couple of seconds is a bug: the backup-stream search runs
detached from the request and `PLAYLIST_DEADLINE_SECONDS` caps the handler. Check
`GET /api/debug/hls/sessions` for `backup_searching` stuck true or a large
`backup_last_attempt_s`.

## A channel stutters, pauses, or dies after a few minutes

First confirm **Settings → Live delivery** is *MPEG-TS via streamlink*. The legacy HLS proxy is the
known cause of this symptom: a recreated session restarted its playlist numbering at 0, which makes
Jellyfin's ffmpeg wait for segments that never come until it gives up. The MPEG-TS path has no
playlist at all, so that failure cannot happen there.

With MPEG-TS delivery, see what FlinchTV is doing (admin session required, not the tuner key):

```bash
curl -s "http://localhost:8730/api/debug/streams"
docker compose logs -f api | grep -i "live stream\|streamlink"
```

| What you see | Meaning |
|---|---|
| `megabytes` climbing steadily | FlinchTV is delivering. A pause is downstream, in Jellyfin. |
| `streamlink exited mid-stream` then `live stream restarted in place` | streamlink's playlist url expired or Twitch dropped the connection. The stream is restarted inside the same response, so Jellyfin sees a short gap, not an end. Occasional restarts on a long watch are normal. |
| `live stream keeps dropping; ending it` | Restarts happened too often in five minutes. The `stderr_tail` in that line says why. |
| `broadcast ended; closing live stream` | The streamer went offline. Expected. |
| No `live stream started` at all while playing | Jellyfin is not using the `.ts` url — refresh its guide (see [Jellyfin setup](jellyfin-setup.md)). |

If FlinchTV is delivering steadily and playback still pauses, the remaining causes are in Jellyfin 12:

- **A simultaneous stream limit is set on the M3U tuner.** That disables direct play, so Jellyfin
  re-muxes the stream, which is the path with its timestamp/judder bug
  [#17788](https://github.com/jellyfin/jellyfin/issues/17788). Leave the limit blank.
- **The first play after restarting Jellyfin fails**, then works on retry — open Jellyfin bug
  [#17593](https://github.com/jellyfin/jellyfin/issues/17593).
- **Very long sessions** grow Jellyfin's live buffer file without limit — open Jellyfin PR
  [#17128](https://github.com/jellyfin/jellyfin/pull/17128). Stopping and restarting playback clears it.

### Legacy HLS delivery

Only relevant with **Live delivery → Legacy HLS proxy**. The HLS debug endpoint prints the raw
upstream playlist next to the one FlinchTV serves:

```bash
curl -s "http://localhost:8730/api/debug/hls/SOMELOGIN?fmt=text"
```

`GET /api/debug/hls/sessions` lists every active session. A `media_sequence` that ever moves
backwards will freeze Jellyfin's player; so will a steadily climbing `resolves` count. Note that
`?refresh=1` on the debug endpoint drops the live session and resets its numbering, which itself
interrupts anyone watching.

## Audio drifts out of sync with video

Specifically: a few stutters or freezes, then the picture returns with audio
seconds behind — and the gap grows over a session rather than recovering.

The delay is not arbitrary. **It is the amount of content missing from the
timeline.** ffmpeg's HLS demuxer does not implement `#EXT-X-DISCONTINUITY`
([ffmpeg trac #5419](https://trac.ffmpeg.org/ticket/5419)), and on Jellyfin 12.0
no client can avoid that demuxer: `M3UTunerHost` refuses direct play for any
channel URL ending `.m3u8`, and `StreamBuilder` refuses it again for anything
probing as `hls`/`applehttp`/`dash`. Every client is remuxed server-side, so any
hole in the stream arrives as a raw timestamp jump, which video and audio absorb
differently.

On 10.11 this was a web-client-only problem and native clients played the URL
directly. If you are comparing against older notes or an older server, that is
what changed.

FlinchTV therefore never cuts a hole. A break is covered by a clean backup
stream, and while none has been found the picture **holds on black** — our own
silent, decodable second, repeated. Either way the timeline keeps advancing at
real time with nothing missing from it, so there is no jump to absorb.

What that same demuxer still cannot absorb is a **format change**. A backup at a
different resolution, and the hold segment itself, are both signalled only by a
discontinuity tag it ignores, so the decoder keeps its old context and the
picture can freeze at the seam until it recovers. That is the known cost of
covering breaks without re-encoding, and the only real fix is to stop routing
through that demuxer at all — which 12.0 made considerably harder. See
[jellyfin-plugin.md](jellyfin-plugin.md).

Jellyfin 12.0 also ships FFmpeg 8.1, and the path is now a remux rather than a
full transcode, so the severity of this seam may differ from what is described
here. If you are seeing it, the log check below is what settles it.

If you see drift:

- Confirm it from Jellyfin's side. Its transcode log (`/var/log/jellyfin/
  ffmpeg-transcode-*.log`, or Dashboard → Logs) shows the exact ffmpeg command
  and any `Non-monotonous DTS` / timestamp-jump warnings. **A reported jump
  close to the length of an ad break is this bug**; no warnings means the cause
  is elsewhere.
- `GET /api/debug/hls/sessions` — `ad_pod_polls` should stay low. A large count
  means breaks are being detected constantly, which is worth reporting.
- Check for `timeline gap detected from program-date-time` in the API log. That
  is FlinchTV noticing upstream itself skipped time; it marks the seam, but
  ffmpeg will still ignore the marker. Frequent occurrences point at a flaky
  connection to Twitch rather than at ad handling.
- **Compare against a native client.** Android, iOS, Kodi and most TV clients
  direct-play HLS through a player that honours discontinuities. If the stream
  is smooth there and only the web client drifts, the cause is the demuxer above
  and not the ad handling.

## The picture freezes or goes black during ad breaks

Jellyfin at full quality (the default) covers a break with a clean copy of the
same picture from another Twitch player type, and holds on the stream's last
frame, with silence, for any part of the break that has none. So a **frozen
picture** during a break in Jellyfin is the hold, not a playback fault. Black
filler only ever appears in the built-in player and in legacy HLS, which hold on
a black second instead.

With **Settings → Use Twitch's 360p source instead** on, nothing is switched or
held at all: Jellyfin plays `picture-by-picture` through streamlink as it is. A
black or frozen picture with that setting on is not ad handling — look at
*Nothing plays* instead.

`GET /api/debug/streams` lists every full-quality Jellyfin stream with its
`holds` (seconds frozen), `rebases` (times a source was re-stamped onto the
stream's clock) and `dropped` (segments that could not be fetched). Its session
is the `jellyfin-ts` one in the session list below.

That hold means no clean copy was found — not that ad blocking failed. Breaks
are covered from the channel's own recording of the broadcast, which never has
ads in it. A channel without a usable one falls back to asking Twitch for the
same stream as another player or app. Since late 2026 most of those carry the
same ads; the ones for its PlayStation 4 and Apple TV apps (`ps4` and `tvos`)
are the likeliest to be clean, at the start of a stream at least. A mid-stream
break is given to all of them, and is covered by opening Twitch's mobile player
stream afresh every few seconds instead. That is limited to 150 an hour over all
channels, because Twitch is reported to put an ad at the start of every stream
once an address has opened a few hundred (`mobile_opened_last_hour` in
`GET /api/debug/hls/sessions`). Past the limit, or if those start with the ad
too, a break on these channels is the hold:

- channels that do not store past broadcasts;
- channels whose recording Twitch is not offering *yet*: one took half an hour
  to appear after the channel went live. FlinchTV keeps asking, more often
  during a break, and covers breaks from then on;
- channels whose past broadcasts are for subscribers only — a **user OAuth
  token** (Settings → Twitch) of a subscribed account opens those;
- channels whose recording is fragmented MP4, which FlinchTV cannot cut yet.

A recording runs up to 10 to 20 seconds behind live, depending on the channel,
and grows ten seconds at a time. So the built-in player can pause for a moment as a break begins, and
Jellyfin receives the stream in ten-second bursts until the break is over. A
viewer who joined during a break stays that much further behind live. If
breaks stutter rather than pause once, check that the server can download
faster than the stream's own bitrate: recordings are relayed through it.

`GET /api/debug/hls/sessions` separates the cases:

- `recording` → the recording in use and how far behind live it is. When it is
  null, `recording_error` says why the channel has none.
- `stats.backup_polls` climbing → breaks are being covered. Every warm token in
  `spare_player_types` is re-checked on the poll that sees the break and the
  best clean one is spliced in there and then, so in the built-in player a
  break with any clean token shows no black at all. Black at the start of a
  break means none of them was clean at that moment.
- `stats.hold_segments` climbing for the whole break, with `backup_exhausted`
  true → nothing clean exists for this channel right now.
- `serving_bridge` true → the break is covered, but by a lower-quality
  rendition. `bridge_upgrades` counts how often that was traded up.

A Turbo subscription or a per-channel sub is the only thing that removes ads
upstream and so avoids the question entirely.

## Ads still play

- **Settings → Always use the ad-free source** is no longer a fix. It plays a
  360p source with fewer and shorter ads. It used to have none, but as of
  December 2026 Twitch puts ads there too, so leave it off unless a channel has
  no recording to cover breaks from. Everything below applies with it off.
- Ad handling needs **Settings → Proxy playlists through FlinchTV**
  and **Block ads** both enabled.
- Twitch changes its ad-stitching format periodically. Set `FLINCHTV_LOG_LEVEL=DEBUG` and look for
  `stripped twitch ad segments`. If the count is always 0 during an ad break, the detection heuristic
  needs updating — it lives in one small file, `backend/app/services/hls.py`, with tests in
  `backend/tests/test_hls.py`.
- Adding a **user OAuth token** (Settings → Twitch) significantly reduces the ads Twitch serves in
  the first place, and unlocks 1440p/H.265.

## The guide is stale — live/offline changes take ages to appear

FlinchTV no longer connects to Jellyfin, so it cannot ask Jellyfin to refresh its
guide. Jellyfin caches the downloaded XMLTV file on disk for **one hour** and
re-reads it on its own "Refresh Guide" schedule, so a channel going live or
offline can take up to an hour to show in Jellyfin's guide. The built-in player
and dashboard are not affected.

- Offline channels deliberately have **no programmes at all**, so Jellyfin's
  "On Now" cannot show them; they still appear under Channels. A blank guide row
  for a channel that is not streaming is working as intended.

## No episodes show up

1. **Activity** → is there a `vod_sync` job? What does its result say?
2. Force one: **Channels → Sync VODs**.
3. Is the channel's VOD mode set to `No VODs`?
4. Does Twitch actually have VODs? Broadcasters must enable *Store past broadcasts*, and they expire
   after 7–60 days depending on the account.
5. Check the files exist on disk:
   ```bash
   docker compose exec flinchtv find /media/twitch -maxdepth 3
   ```
6. If files exist but Jellyfin does not show them: run a library scan in Jellyfin (Dashboard → Libraries → Scan All Libraries), and confirm the library
   folder is the same path you mounted.

VODs are synced 15 minutes after a stream ends (Twitch needs time to publish them) and every 6 hours.

## Wrong titles, posters or plots on episodes

Internet metadata providers are enabled on the library. See
[jellyfin-setup.md § 3](jellyfin-setup.md#3-the-shows-library--read-this-one). After disabling them,
select the library → `…` → **Refresh metadata** → *Replace all metadata*.

## Episodes have no duration / no video info

Expected for `.strm` items — Jellyfin skips `ffprobe` on remote files during a scan. Duration comes
from the `<runtime>` NFO tag FlinchTV writes; codec details populate after first playback. Switch the
channel to **Archive to disk** if you want fully probed files.

## Downloads fail or stall

- `only X GiB free, need at least 5.0 GiB` — free space, or lower retention limits.
- Check the error text on the VOD row in the **VODs** page; it is the tail of yt-dlp's output.
- Downloads resume (`--continue`), so **Retry** on a failed row is cheap.
- Two downloads run at once by default. A 1080p Twitch stream is roughly 2–8 GB per hour.

## EventSub is not working

- Badge shows *Polling mode*? Either **Use EventSub webhooks** is off or the public URL is not
  `https://`.
- Subscriptions stuck at `webhook_callback_verification_pending`: Twitch cannot reach your callback.
  Verify from **outside** your network:
  ```bash
  curl -sI https://flinchtv.example.com/api/health
  ```
  Also make sure `/eventsub/*` is not behind an auth proxy (Cloudflare Access, basic auth, …).
- Signature failures in the logs mean the stored secret and Twitch's copy diverged. Click
  **Reconcile** to recreate the subscriptions.

## Everything is slow / high CPU

Turn **off** *Proxy video segments*. When off (the default), FlinchTV only rewrites tiny text
playlists and redirects the actual video to Twitch's CDN. When on, all video flows through the
container.

## Built-in player: "Lost connection" or it will not start

- Playback normally starts in well under a second. If it does not, check the logs for
  `direct playback resolve failed; falling back to streamlink` — Twitch may have changed its API,
  and FlinchTV is on the slow fallback path (5–15 s per lookup). The player keeps retrying on its
  own; *Retry* starts it again.
- Check that the viewing device can reach `*.ttvnw.net`. The browser fetches video directly from
  Twitch's CDN. If that's blocked on your network, turn on *Settings → Built-in player → Stream
  video through FlinchTV*.
- A green *Ad break blocked — finding a clean source* badge that stays up for the whole break
  means no clean copy was found for this channel, and you are watching black filler. Each such
  break logs `nothing clean to cover the ad break; holding` once, and its `recording=` says why the
  channel's recording was not used. `recording=ready` means there is one, but it had nothing new to
  show in time.

## Chat does not load next to the player

FlinchTV reads chat from Twitch directly in your browser, over a WebSocket to
`irc-ws.chat.twitch.tv` on port 443. If the panel stays on *Connecting to chat…* or keeps
*Reconnecting…*, something between the viewing device and Twitch is blocking it: a DNS blocklist,
a firewall, or a reverse proxy that adds its own `Content-Security-Policy`. Emote and badge
pictures come from `static-cdn.jtvnw.net`.

If some emotes show as plain words, they are 7TV, BTTV or FFZ emotes and the viewing device could
not reach that service: allow `7tv.io` and `cdn.7tv.app`, `api.betterttv.net` and
`cdn.betterttv.net`, `api.frankerfacez.com` and `cdn.frankerfacez.com`. They are also words if
*7TV, BTTV and FFZ emotes* is off in the chat options, which each device keeps for itself. An
emote that only one person has, such as a 7TV personal emote, is always a word.

In full screen, chat shows over the picture on computers and on an iPad, where the player fills the
app's window if the browser's own full screen is not available. An iPhone only has Apple's video
player for full screen, which cannot show chat.

Messages from before you opened the page are not shown; Twitch only sends new ones. If there are
icons instead of badge pictures, check the Twitch credentials under *Settings*, which fetch them.

If you switched the panel to *Twitch's own chat* and that does not load: Twitch's chat embed must
be told which site hosts it (`parent=`), and FlinchTV sends the hostname you opened it on. Twitch
accepts `localhost` and real domain names, but may refuse a bare IP address. Open FlinchTV through
its domain name.

## Sending chat messages does not work

Chat can be read by anyone, but a message is sent as a Twitch account, and each browser or
installed app connects its own with *Connect Twitch to chat*. Approve the code on Twitch, signed in
as the account you want to write as. FlinchTV is only given permission to send chat messages. The
sign-in is stored encrypted on the server, and only the device that made it can use it.

- **There is only a *Send a message on Twitch* link:** FlinchTV has no Twitch Client ID and secret.
  Add them under *Settings*. The *User OAuth token* there is for something else and cannot send chat.
- **It asks to connect again:** the approval was withdrawn on Twitch (*Settings > Connections*), the
  Twitch password changed, the browser's cookies were cleared, or the device was not used for 180
  days. Losing `data/config/secret.key` disconnects every device.
- **A message comes back with a reason under the box:** that is the channel's own rule, such as
  followers-only or slow mode, or AutoMod. Your text is kept so you can try again.
- **An emote was sent as a plain word:** 7TV, BTTV and FFZ emotes are pictures only in channels that
  have added them. The emote wheel offers only what works in the channel you are in; the emote list
  shows the rest faded, at the end. Your most used emotes are remembered by each device.
- **Commands** such as `/ban` or `/w` are not sent. Use Twitch for those. `/me` works.

To disconnect a device, open the chat options on it and choose *Disconnect*. Disconnecting FlinchTV
on Twitch's side disconnects every device that uses that account, within the hour.

## Push notifications do not arrive

- *Enable notifications* is greyed out: the page isn't on HTTPS, or (on iPhone/iPad) you're
  in a Safari tab rather than the installed home-screen app. The card explains which.
- "Notifications are blocked for this site": you declined the prompt earlier. Re-allow
  notifications in the browser's site settings.
- *Send test* reports failures: the device list shows a failure count. A device that the push
  service reports as gone (uninstalled app, cleared site data) is removed automatically, and so
  is one that fails 5 times in a row. Re-enable notifications on it.
- Android may delay notifications for apps under battery optimisation. Exempt your browser.

## Reset

```bash
docker compose down
rm -rf ./data/config          # database + encryption key -> setup wizard runs again
rm -rf ./data/media           # generated library (deletes archived VODs!)
docker compose up -d
```

To keep credentials working across a move, copy **both** the database
(`data/config/flinchtv.db`) and
`data/config/secret.key`.

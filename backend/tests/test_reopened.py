"""The mobile stream reopened through a midroll. Twitch is a fake throughout."""

from __future__ import annotations

import httpx
import pytest

from app.services import adblock, hls, reopened, stream_session, twitch_playback

LIVE = """#EXTM3U
#EXT-X-TARGETDURATION:2
#EXT-X-MEDIA-SEQUENCE:100
#EXT-X-PROGRAM-DATE-TIME:2026-01-01T00:00:00.000Z
#EXTINF:2.000,live
https://video-weaver.b.hls.ttvnw.net/v1/playlist/seg100.ts
#EXTINF:2.000,live
https://video-weaver.b.hls.ttvnw.net/v1/playlist/seg101.ts
"""
AD_RANGE = (
    '#EXT-X-DATERANGE:ID="stitched-ad-1",CLASS="twitch-stitched-ad",'
    'START-DATE="2026-01-01T00:00:04.000Z",DURATION=30.0'
)
STITCHED = f"""{LIVE}{AD_RANGE}
#EXT-X-DISCONTINUITY
#EXT-X-PROGRAM-DATE-TIME:2026-01-01T00:00:04.000Z
#EXTINF:2.000,Amazon|2474283100494
https://video-weaver.b.hls.ttvnw.net/v1/playlist/ad0.ts
"""

# The poll before: the pod is announced, and none of it is listed yet.
ANNOUNCED = f"{LIVE}{AD_RANGE}\n"


class Twitch:
    """Hands out numbered tokens; `stitched` ones carry the ad."""

    def __init__(self) -> None:
        self.minted: list[tuple[str, str | None]] = []
        self.stitched: set[int] = set()
        self.announced: set[int] = set()
        self.stitch_all = False
        self.now = 1000.0

    async def fetch_master(self, login, player_type, **kwargs):
        self.minted.append((player_type, kwargs.get("device_id")))
        variant = twitch_playback.Variant(
            url=f"https://weaver.test/{len(self.minted)}",
            group_id="chunked",
            name="1080p60",
            bandwidth=1,
            codecs="avc1",
            width=1920,
            height=1080,
            frame_rate=60.0,
        )
        return twitch_playback.Master(login=login, player_type=player_type, variants=[variant])

    def handle(self, request: httpx.Request) -> httpx.Response:
        number = int(request.url.path[1:])
        dirty = self.stitch_all or number in self.stitched
        clean = ANNOUNCED if number in self.announced else LIVE
        return httpx.Response(200, text=STITCHED if dirty else clean)


@pytest.fixture
async def twitch(monkeypatch: pytest.MonkeyPatch):
    fake = Twitch()
    client = httpx.AsyncClient(transport=httpx.MockTransport(fake.handle))
    monkeypatch.setattr(reopened.shared_http, "get_client", lambda: client)
    monkeypatch.setattr(twitch_playback, "fetch_master", fake.fetch_master)
    monkeypatch.setattr(reopened.time, "monotonic", lambda: fake.now)
    reopened.reset()
    yield fake
    reopened.reset()
    await client.aclose()


def stream() -> reopened.Reopened:
    return reopened.source("chan", quality="best", match=None)


async def test_a_clean_token_is_kept(twitch: Twitch):
    """Tokens are the cost: one is only replaced when it has to be."""
    url = stream().url
    assert twitch.minted == [], "nothing is opened until a break needs it"
    for _ in range(5):
        assert await reopened.fetch_playlist(url) == (200, LIVE)
        twitch.now += 2
    assert len(twitch.minted) == 1
    assert twitch.minted[0][0] == "mobile"


async def test_a_stitched_token_is_replaced_within_the_poll(twitch: Twitch):
    url = stream().url
    await reopened.fetch_playlist(url)
    twitch.stitched.add(1)
    twitch.now += reopened.MIN_INTERVAL_SECONDS
    assert await reopened.fetch_playlist(url) == (200, LIVE)
    assert len(twitch.minted) == 2
    assert twitch.minted[0][1] != twitch.minted[1][1], "each is a viewer of its own"


async def test_tokens_are_spaced_out_without_ever_showing_the_ad(twitch: Twitch):
    url = stream().url
    await reopened.fetch_playlist(url)
    twitch.stitched.add(1)
    twitch.now += 2
    assert await reopened.fetch_playlist(url) == (200, LIVE), "the last clean playlist stands in"
    assert len(twitch.minted) == 1
    twitch.now += reopened.MIN_INTERVAL_SECONDS - 2
    assert await reopened.fetch_playlist(url) == (200, LIVE)
    assert len(twitch.minted) == 2


async def test_one_tokens_announced_ad_is_not_held_against_the_next(twitch: Twitch):
    """Every hand-over was held on black for it, through two whole breaks.

    The session remembers the ad ranges its backup lists. The next token has
    programme at those moments, and the session took that for the ad.
    """
    url = stream().url
    twitch.announced.add(1)
    status, playlist = await reopened.fetch_playlist(url)
    assert (status, playlist) == (200, LIVE)

    known = {r.id: r for r in hls.parse_media_playlist(playlist, url, strip_ads=True).ad_ranges}
    later = LIVE.replace("00:00:00.000Z", "00:00:04.000Z")
    parsed = hls.parse_media_playlist(later, url, strip_ads=True, known_ad_ranges=known)
    assert parsed.ad_segment_count == 0


async def test_a_new_break_starts_on_a_new_token(twitch: Twitch):
    """The last break's playlist is the past, and must not be served as live."""
    url = stream().url
    await reopened.fetch_playlist(url)
    twitch.now += reopened.IDLE_SECONDS + 1
    await reopened.fetch_playlist(url)
    assert len(twitch.minted) == 2


async def test_a_channel_whose_new_tokens_open_on_the_ad_is_left_alone(twitch: Twitch):
    twitch.stitch_all = True
    mobile = stream()
    for _ in range(10):
        status, playlist = await reopened.fetch_playlist(mobile.url)
        assert (status, playlist) == (503, ""), "an ad is never passed on"
        twitch.now += 2
    assert len(twitch.minted) == reopened.GIVE_UP_AFTER
    assert not mobile.available()
    twitch.now += reopened.REST_SECONDS
    assert mobile.available()


async def test_the_hourly_limit_holds_across_channels(twitch: Twitch, monkeypatch):
    monkeypatch.setattr(reopened, "MAX_PER_HOUR", 2)
    mobiles = [reopened.source(name, quality="best", match=None) for name in ("a", "b", "c")]
    answers = [(await reopened.fetch_playlist(m.url))[0] for m in mobiles]
    assert answers == [200, 200, 503]
    assert mobiles[0].available(), "one already on air costs nothing to keep"
    assert not mobiles[2].available()
    twitch.now += 3600
    assert mobiles[2].available()


async def test_it_is_offered_last_and_never_traded_up_to(twitch: Twitch, monkeypatch):
    async def master(login, player_type, **_):
        return await twitch.fetch_master(login, player_type)

    monkeypatch.setattr(twitch_playback, "master", master)

    async def fetch(url: str):
        return 200, LIVE

    state = adblock.BackupState()
    search = {
        "login": "chan", "quality": "best", "native_player_type": "web",
        "state": state, "fetch": fetch,
    }
    await adblock.find_backups(**search)
    offered = await adblock.find_backups(**search, use_reopened=True)
    assert offered[-1].player_type == reopened.PLAYER_TYPE
    assert offered[-1].on_demand and not offered[-1].seasoned
    assert len(offered) == len(adblock.BACKUP_PLAYER_TYPES) + 1
    assert all(c.player_type != "mobile" for c in await adblock.find_backups(**search))


def test_no_scouts_are_sent_while_it_covers():
    session = stream_session.StreamSession(key="k", login="chan", quality="best")
    session.in_break = session.serving_backup = True
    session.backup.active = adblock.BackupCandidate(
        player_type="mobile", quality="best", url="reopened://chan", playlist="",
        seasoned=False, on_demand=True,
    )
    stream_session._update_scouting(session)
    assert session.backup.scout_wanted is False

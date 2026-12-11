"""BBC radio -> ICY stream proxy for Music Assistant.

GET /<station_id> streams the station's live HLS audio as ADTS AAC (no re-encode)
with ICY metadata built from the BBC now-playing feed:

    StreamTitle='Artist - Track';StreamUrl='<cover art>';

Music Assistant splits "Artist - Track" into fields and uses StreamUrl as the cover.
ffmpeg and the feed polling only run while a client is connected.
"""

import asyncio
import json
import logging
import os
import time
from collections import deque
from datetime import datetime, timezone
from pathlib import Path

import aiohttp
from aiohttp import web

log = logging.getLogger("bbc-radio-proxy")

HLS_URL = (
    "http://as-hls-ww-live.akamaized.net/{pool}/live/ww/{id}/{id}.isml/"
    "{id}-audio%3d{bitrate}.norewind.m3u8"
)
RMS_API = "https://rms.api.bbc.co.uk/v2"
BITRATES = (320000, 128000, 96000)

PORT = int(os.environ.get("PORT", "8100"))
META_INT = 16000  # audio bytes between ICY metadata blocks
POLL_SECONDS = float(os.environ.get("POLL_SECONDS", "20"))
# The HLS audio runs behind the live feed; hold title changes back by this much.
META_DELAY = float(os.environ.get("META_DELAY", "30"))
ART_SIZE = os.environ.get("ART_SIZE", "640x640")
HTTP_TIMEOUT = aiohttp.ClientTimeout(total=10)

STATIONS: dict[str, dict] = json.loads(
    (Path(__file__).parent / "stations.json").read_text()
)


def clean(text: str) -> str:
    """Make feed text safe inside StreamTitle='...'; and keep MA's ' - ' split meaningful."""
    return " ".join(text.replace("';", "'").split())


def icy_text(title: str, image: str = "") -> str:
    text = f"StreamTitle='{title}';"
    if image:
        text += f"StreamUrl='{image}';"
    return text


def icy_block(text: str) -> bytes:
    """Encode one ICY metadata block: a length byte (x16) then NUL-padded text."""
    data = text.encode()[: 255 * 16]
    n = -(-len(data) // 16)
    return bytes([n]) + data.ljust(n * 16, b"\0")


def art_url(template: str | None) -> str:
    return template.replace("{recipe}", ART_SIZE) if template else ""


async def fetch_json(session: aiohttp.ClientSession, url: str) -> dict:
    async with session.get(url, timeout=HTTP_TIMEOUT) as resp:
        resp.raise_for_status()
        return await resp.json()


async def now_playing(session: aiohttp.ClientSession, station: str) -> tuple[str, str]:
    """Return (title, image) for what is on air: the current track, else the programme."""
    segments = await fetch_json(session, f"{RMS_API}/services/{station}/segments/latest?limit=1")
    for seg in segments.get("data", []):
        titles = seg.get("titles") or {}
        if seg.get("offset", {}).get("now_playing") and titles.get("primary") and titles.get("secondary"):
            return f"{clean(titles['primary'])} - {clean(titles['secondary'])}", art_url(seg.get("image_url"))

    # Between tracks: show the programme. No " - " so MA doesn't look up art for it.
    broadcasts = await fetch_json(session, f"{RMS_API}/broadcasts/poll/{station}")
    now = datetime.now(timezone.utc)
    for b in broadcasts.get("data", []):
        if datetime.fromisoformat(b["start"]) <= now < datetime.fromisoformat(b["end"]):
            titles = b.get("titles") or {}
            parts = [clean(t).replace(" - ", " – ") for t in (titles.get("primary"), titles.get("secondary")) if t]
            if parts:
                return ": ".join(parts), ""
    return STATIONS[station]["name"], ""


class NowPlaying:
    """Polls the feed for one listener and releases title changes after META_DELAY."""

    def __init__(self, session: aiohttp.ClientSession, station: str):
        self._session = session
        self._station = station
        self._text = icy_text(STATIONS[station]["name"])
        self._pending: deque[tuple[float, str]] = deque()
        self._task = asyncio.create_task(self._poll())

    async def _poll(self) -> None:
        last = None
        while True:
            try:
                title, image = await now_playing(self._session, self._station)
            except Exception as err:  # feed hiccups must never stop the audio
                log.warning("%s: now-playing lookup failed: %s", self._station, err)
            else:
                if title != last:
                    # The first title applies at once; later changes wait for the audio to catch up.
                    delay = META_DELAY if last is not None else 0
                    self._pending.append((time.monotonic() + delay, icy_text(title, image)))
                    log.info("%s: %s", self._station, title)
                    last = title
            await asyncio.sleep(POLL_SECONDS)

    def current(self) -> str:
        now = time.monotonic()
        while self._pending and self._pending[0][0] <= now:
            self._text = self._pending.popleft()[1]
        return self._text

    def stop(self) -> None:
        self._task.cancel()


async def hls_url(app: web.Application, station: str) -> str:
    """Highest-bitrate HLS URL the station serves outside the UK (cached)."""
    cache = app["hls_cache"]
    if station not in cache:
        session = app["session"]
        for bitrate in BITRATES:
            url = HLS_URL.format(pool=STATIONS[station]["pool"], id=station, bitrate=bitrate)
            async with session.get(url, timeout=HTTP_TIMEOUT) as resp:
                if resp.status == 200:
                    cache[station] = url
                    break
        else:
            raise web.HTTPBadGateway(text=f"No stream available for {station}")
    return cache[station]


async def stream(request: web.Request) -> web.StreamResponse:
    station = request.match_info["station"]
    if station not in STATIONS:
        raise web.HTTPNotFound(text=f"Unknown station {station}")
    url = await hls_url(request.app, station)
    want_meta = request.headers.get("Icy-MetaData") == "1"

    proc = await asyncio.create_subprocess_exec(
        "ffmpeg", "-nostdin", "-loglevel", "error", "-i", url,
        "-vn", "-c:a", "copy", "-f", "adts", "pipe:1",
        stdout=asyncio.subprocess.PIPE,
    )
    meta = NowPlaying(request.app["session"], station) if want_meta else None
    log.info("%s: client %s connected (metadata=%s)", station, request.remote, want_meta)
    resp = web.StreamResponse(headers={
        "Content-Type": "audio/aac",
        "Cache-Control": "no-cache",
        "icy-name": STATIONS[station]["name"],
        **({"icy-metaint": str(META_INT)} if want_meta else {}),
    })
    try:
        try:
            first = await asyncio.wait_for(proc.stdout.read(META_INT), timeout=20)
        except TimeoutError:
            first = b""
        if not first:
            raise web.HTTPBadGateway(text="Upstream stream did not start")
        await resp.prepare(request)
        if meta:
            await pump_icy(proc.stdout, resp, meta, first)
        else:
            await resp.write(first)
            while chunk := await proc.stdout.read(8192):
                await resp.write(chunk)
    except ConnectionResetError:
        pass  # listener went away
    finally:
        if meta:
            meta.stop()
        if proc.returncode is None:
            proc.kill()
        await proc.wait()
        log.info("%s: client %s disconnected", station, request.remote)
    return resp


async def pump_icy(stdout: asyncio.StreamReader, resp: web.StreamResponse, meta: NowPlaying, first: bytes) -> None:
    buf = bytearray(first)
    sent = None
    while True:
        while len(buf) < META_INT:
            chunk = await stdout.read(8192)
            if not chunk:
                return
            buf += chunk
        await resp.write(bytes(buf[:META_INT]))
        del buf[:META_INT]
        text = meta.current()
        await resp.write(icy_block(text) if text != sent else b"\0")
        sent = text


async def playlist(request: web.Request) -> web.Response:
    """M3U of all stations, ready for Music Assistant's radio import."""
    base = f"http://{request.host}"
    lines = ["#EXTM3U"]
    for sid, s in STATIONS.items():
        lines += [f"#EXTINF:-1,{s['name']}", f"{base}/{sid}"]
    return web.Response(text="\n".join(lines) + "\n", content_type="audio/x-mpegurl")


async def index(request: web.Request) -> web.Response:
    return web.json_response({sid: s["name"] for sid, s in STATIONS.items()})


async def health(request: web.Request) -> web.Response:
    return web.Response(text="ok")


async def session_ctx(app: web.Application):
    app["session"] = aiohttp.ClientSession(headers={"User-Agent": "bbc-radio-proxy/1.0"})
    app["hls_cache"] = {}
    yield
    await app["session"].close()


def make_app() -> web.Application:
    app = web.Application()
    app.cleanup_ctx.append(session_ctx)
    app.router.add_get("/", index)
    app.router.add_get("/health", health)
    app.router.add_get("/stations.m3u", playlist)
    app.router.add_get("/{station}", stream)
    return app


if __name__ == "__main__":
    logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"), format="%(asctime)s %(levelname)s %(message)s")
    web.run_app(make_app(), port=PORT, access_log=None)

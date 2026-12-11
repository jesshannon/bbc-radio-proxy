# bbc-radio-proxy

Serves BBC radio stations as ICY (Shoutcast-style) streams with now-playing titles and
cover art, so [Music Assistant](https://www.music-assistant.io/) shows what's playing
without a BBC Sounds login.

For each listener it:

1. pulls the station's international HLS stream (320 kbps AAC) with ffmpeg and passes the
   audio through untouched (`-c:a copy`, ADTS);
2. polls the BBC now-playing feed (`rms.api.bbc.co.uk`) and interleaves ICY metadata:
   `StreamTitle='Artist - Track';StreamUrl='<BBC cover art>';`, or the programme name
   between tracks.

Music Assistant splits `Artist - Track` into fields and uses `StreamUrl` as the cover.
Nothing runs while nobody is listening: no ffmpeg, no feed polling.

## Endpoints

| Path | |
|---|---|
| `/<station_id>` | the stream, e.g. `/bbc_6music` |
| `/stations.m3u` | playlist of all stations (importable into Music Assistant) |
| `/` | JSON list of station IDs and names |
| `/health` | liveness check |

Stations are in `stations.json` (BBC service ID → name and Akamai pool). To add one, find
its `as-hls-ww-live.akamaized.net/pool_…/live/ww/<id>/` URL (Radio Browser lists most) and
add an entry.

## Settings (environment)

| Variable | Default | |
|---|---|---|
| `META_DELAY` | `30` | seconds to hold back title changes so they line up with the delayed audio |
| `POLL_SECONDS` | `20` | feed polling interval while someone is listening |
| `ART_SIZE` | `640x640` | BBC image size for cover art |
| `PORT` | `8100` | |
| `LOG_LEVEL` | `INFO` | |

## Run

```
docker compose up -d --build
```

Add a station to Music Assistant by URL, e.g. `http://<host>:8100/bbc_6music`.

## Test

```
docker run --rm -v "$PWD":/app -w /app python:3.13-alpine sh -c "pip install -q -r requirements.txt pytest && pytest -q"
```

## Notes

- The now-playing feed is public but undocumented and may change; if it does, audio keeps
  working and only titles stop.
- Uses the BBC's international (`ww`) streams, which play outside the UK. Personal use.

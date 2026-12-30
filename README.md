# Canada IPTV — self-updating playlist

**Main playlist (everything, with NBA Live (Canada) first):**

```
https://raw.githubusercontent.com/QinrenK/iptv-canada/main/iptv.m3u
```

**NBA Live (Canada) only:**

```
https://raw.githubusercontent.com/QinrenK/iptv-canada/main/nba-live.m3u
```

**NBA Live (Canada) direct-only (no TSN headers, four header-free streams):**

```
https://raw.githubusercontent.com/QinrenK/iptv-canada/main/nba-direct.m3u
```

**GitHub Pages host** — same files, but served with the
`audio/x-mpegurl` MIME type. Several IPTV players reject GitHub's raw files
(`text/plain`), so try these first if the raw links will not load:

```
https://qinrenk.github.io/iptv-canada/iptv.m3u
https://qinrenk.github.io/iptv-canada/nba-live.m3u
https://qinrenk.github.io/iptv-canada/nba-direct.m3u
```

**APTV (iOS) host** — the same lists with the pipe-header duplicates removed
(APTV does not understand `URL|Header=Value` entries):

```
https://qinrenk.github.io/iptv-canada/aptv.m3u
https://qinrenk.github.io/iptv-canada/aptv-nba.m3u
```

Paste the main link into VLC, TiviMate, OTT Navigator, IPTVnator, Kodi (PVR
IPTV Simple Client), Jellyfin Live TV, or any other M3U/live-stream player.
The URLs stay the same; the files are rebuilt every hour by GitHub Actions.

[![Update IPTV playlist](https://github.com/QinrenK/iptv-canada/actions/workflows/update.yml/badge.svg)](https://github.com/QinrenK/iptv-canada/actions/workflows/update.yml)

## What's inside

- **The full iptv-org catalogue** (about 11,200 channels at the time of writing)
  from [iptv-org/iptv](https://github.com/iptv-org/iptv),
  merged into 13 clear sections: Sports, News, Movies, Series, Kids, Music,
  Documentary, Entertainment, Lifestyle, Religious, Culture & Education,
  General, Other.
- **NBA Live (Canada)** as the first section:
  - **First four entries are header-free** and work in the widest range of
    players: NBA TV, The NBA Channel (Pluto TV), NBA FAST Channel (Tubi),
    NBA AntenaPlay.
  - **TSN 1–5** live channels (the other Canadian NBA rights holder)
  - **Sportsnet 360 / East / One / Ontario / West** — only when their upstream
    is actually answering (see status below)
- Every stream added on top of iptv-org is **health-checked on every hourly
  run**, all the way down to the **newest HLS media segment** (not just the
  manifest) and dropped if that fails. One exception: the NBA TV mirror can
  return 403 to GitHub's US datacenter runner even while it works from Canada,
  so a 403 for that one URL is treated as "still available in Canada, keep";
  404/timeouts still drop it. The bulk iptv-org list is maintained and
  validated by iptv-org itself.
- No blank lines, one `group-title` per entry, channels sorted inside each
  section.

## Status — Sportsnet

Checked from Ontario on **2026-12-29 23:00 ET**:

| Channel source | Result |
| --- | --- |
| TSN 1, 2, 3, 4, 5 | **Healthy** (200 / HLS manifest) |
| Sportsnet 360, East, One, Ontario, West | **502 `upstream_unavailable`** at TVNow — excluded |
| NBA TV (TVNow mirror) | **502** — excluded; the iptv-org NBA TV mirror is included instead |
| Sportsnet Pacific, World | Not offered by the TVNow API |
| NBA TV, The NBA Channel, NBA FAST, NBA AntenaPlay | Healthy |

Sportsnet is **not permanently excluded** — the builder re-checks it every run.
The moment TVNow's Sportsnet upstream returns 200/HLS, those channels are added
automatically; no link change and no manual action needed. The same applies to
anything else that comes back.

One runner-versus-Canada gotcha: the NBA TV mirror `rezofoot.tv` has answered
200 from Ontario but 403 from GitHub's US runners at times, so the generator
keeps that particular mirror when the probe sees 403. Other links are treated
normally.

## How the updating works

- `.github/workflows/update.yml` runs **every hour at :17 UTC** and on-demand
  (`workflow_dispatch`).
- `build_playlist.py` downloads the latest iptv-org index + repository archive,
  fetches `https://tvnow.st/api/channels`, probes every NBA/Canada candidate
  (manifest, variant playlist, newest segment; 2 attempts, 10 s timeout), and
  writes the two M3U files.
- It only commits if the content changed. If a required upstream (iptv-org or
  the TVNow API) is unreachable, the build fails **without overwriting** the
  published playlist — the previous good version stays live.
- The actions log prints every `OK`/`DROP` line, so you can see exactly why a
  channel is or isn't in the current playlist:
  <https://github.com/QinrenK/iptv-canada/actions/workflows/update.yml/all>

## TSN/Sportsnet headers

TVNow's TSN/Sportsnet streams require these request headers:

- `Origin: https://tvnow.st`
- `Referer: https://tvnow.st/`
- a browser `User-Agent`

Every such entry is present twice in the playlist:

1. `TSN1` — headers supplied through the `EXTINF` attributes and
   `#EXTVLCOPT` lines (the usual VLC-style M3U convention).
2. `TSN1 (pipe headers)` — the same stream with Kodi/TiviMate/OTT-style
   pipe-appended headers (`URL|User-Agent=...&Referer=...&Origin=...`).

Use the entry your player understands. A player that ignores per-channel
headers and cannot send `Origin` will get **403** for TSN/Sportsnet; the
NBA-branded entries and the normal iptv-org channels do not depend on that
header. VLC in particular is known not to always send an `Origin` header from
`#EXTVLCOPT`; if TSN returns 403 in VLC, use TiviMate / OTT Navigator / Kodi
(or another player with custom-header support) for those entries.

If the main playlist still does not play the NBA streams, try
`nba-direct.m3u` first — it contains only the four header-free streams and
exists to isolate player/network problems.

## APTV on iOS — black TSN entries fix

APTV does not send the `Origin` header that TVNow's TSN streams require, and
it does not understand the `(pipe headers)` entries. The TSN entries can be
made to play by setting request headers on the **source** in APTV:

1. In APTV open **Config Center** and add/edit the subscription.
2. Use one of the `aptv*.m3u` Pages links above (no pipe-header entries).
3. Open **Custom Header** (自定义 Header) and enter these lines, one per line:

   ```
   Origin=https://tvnow.st
   Referer=https://tvnow.st/
   User-Agent=Mozilla/5.0
   ```

4. Save, then refresh the source (turning on “auto refresh configuration” is
   recommended).

These headers apply to every channel in that APTV source. For a clean setup
add `aptv-nba.m3u` as its own source with the custom headers, and optionally
`aptv.m3u` as a second source without custom headers for all the other
categories.

The four header-free entries (NBA TV, The NBA Channel, NBA FAST Channel,
NBA AntenaPlay) do not need `Origin`; they should play in APTV directly.

## Research notes

Checked high-star auto-updating IPTV repos before writing anything (star counts
as of 2026-12-29):

| Repo | Stars | Finding |
| --- | ---: | --- |
| [iptv-org/iptv](https://github.com/iptv-org/iptv) | 148k | Best global catalogue; **does not carry** Sportsnet, TSN, or NBA TV Canada streams (paid channels, no public links) |
| [fanmingming/live](https://github.com/fanmingming/live) | 29k | China-focused |
| [Guovin/TV](https://github.com/Guovin/TV) | 27k | China-focused |
| [Free-TV/IPTV](https://github.com/Free-TV/IPTV) | 23k | Legal free channels only; no Canadian paid sports |
| [YanG-1989/m3u](https://github.com/YanG-1989/m3u) | 12k | Aggregated mostly China live sites |
| [HerbertHe/iptv-sources](https://github.com/HerbertHe/iptv-sources) | 9.1k | Other aggregators; no working Sportsnet/TSN |
| [judy-gotv/iptv](https://github.com/judy-gotv/iptv) | 781 | Carries TVPass/UDPTV Sportsnet/TSN links, but those providers/URLs are dead today (TVPass DNS is gone; UDPTV returns 404) |
| [doms9/iptv](https://github.com/doms9/iptv) | 310 | Hourly health-checked playlist; uses the same TVNow provider for TSN — the health-check workflow here is modelled on it |
| [BuddyChewChew/My-Streams](https://github.com/BuddyChewChew/My-Streams) | 146 | Sportsnet links point at dead providers (a1xs.vip no longer resolves; cord-cutter times out) |

No high-star repo carries working **Sportsnet**. The live Canadian feeds that
do work come from TVNow's own API (`tvnow.st`), the same provider behind doms9's
TSN channels. That's why this repo is a small merger: it reuses iptv-org's
maintained catalogue and TVNow's live Canadian channels, then adds the hourly
health check. A previous version of the Sportsnet links from iptv-org's own
issue tracker showed a payment-placeholder video instead of Sportsnet, so those
were deliberately not used.

Other live-event dump lists were tested and skipped: many returned 200 but
showed "press conference has ended"/placeholder slates, or used non-HLS URLs
that ordinary IPTV players cannot play. The channel-based approach above is
more reliable.

## Local rebuild

```bash
python3 build_playlist.py
```

Requires Python 3.10+ and `curl`. iptv-org publishes its index under its own
licence; TVNow links are third-party. No video files are hosted in this repo —
it contains only playlist links and a small generator.

## Disclaimer

This is an unofficial, community-style playlist. Links point to third-party
streams (including paywalled channels' public feeds) and may be geo-restricted,
removed, or change at any time. Use it only where and in the way you are
allowed to; the maintainer does not host or distribute any video content. If
you are a rights holder and want an entry removed, open an issue.

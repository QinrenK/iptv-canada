#!/usr/bin/env python3
"""Build a self-updating, category-grouped IPTV playlist for Canada.

Sources
-------
* https://iptv-org.github.io/iptv/index.m3u
    The iptv-org channel index. Only channels whose tvg-id appears in
    ca-allowlist.txt (built by refresh_ca_allowlist.py from a Canadian
    connection) are kept. Categories are the original iptv-org group-title
    categories; nothing is merged or renamed.
* https://github.com/iptv-org/iptv (master archive)
    Used for the NBA-branded streams that are not in the main index
    (The NBA Channel, NBA FAST Channel).
* https://tvnow.st/api/channels
    Live Canadian sports channels that iptv-org does not carry: TSN 1-5,
    Sportsnet, and NBA TV. This is the same provider used by doms9/iptv's
    hourly health-checked playlist. Streams are probed before being included;
    a channel whose upstream is down is left out and picked up again on a
    later run when it recovers.

Outputs: iptv.m3u (all allowed channels + NBA section), nba-live.m3u,
nba-direct.m3u, aptv.m3u and aptv-nba.m3u (the APTV variants without the
pipe-header duplicates).
"""

from __future__ import annotations

import concurrent.futures as cf
import io
import json
import os
import re
import subprocess
import sys
import time
import urllib.request
import zipfile
from collections import OrderedDict, defaultdict
from pathlib import Path
from urllib.parse import quote, urljoin

INDEX_URL = "https://iptv-org.github.io/iptv/index.m3u"
REPO_ZIP_URL = "https://github.com/iptv-org/iptv/archive/refs/heads/master.zip"
TVNOW_API_URL = "https://tvnow.st/api/channels"
TVNOW_ORIGIN = "https://tvnow.st"
TVNOW_REFERER = "https://tvnow.st/"
BROWSER_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/111.0.0.0 Safari/537.36"
)

OUT_ALL = "iptv.m3u"
OUT_NBA = "nba-live.m3u"
OUT_NBA_DIRECT = "nba-direct.m3u"
OUT_APTV_ALL = "aptv.m3u"
OUT_APTV_NBA = "aptv-nba.m3u"

NBA_SECTION = "NBA Live (Canada)"
# Order copied from https://iptv-org.github.io/api/categories.json (the repo's
# own category list), plus iptv-org's "Undefined" bucket at the end. No category
# names are merged or renamed here.
CATEGORY_ORDER = [
    "Auto",
    "Animation",
    "Business",
    "Classic",
    "Comedy",
    "Cooking",
    "Culture",
    "Documentary",
    "Education",
    "Entertainment",
    "Family",
    "General",
    "Interactive",
    "Kids",
    "Legislative",
    "Lifestyle",
    "Movies",
    "Music",
    "News",
    "Outdoor",
    "Public",
    "Relax",
    "Religious",
    "Series",
    "Science",
    "Shop",
    "Sports",
    "Travel",
    "Weather",
    "Woman",
    "XXX",
    "Undefined",
]

ALLOWLIST_FILE = "ca-allowlist.txt"

# tv-logo/tv-logos paths (verified reachable).
TVLOGOS_CA = (
    "https://raw.githubusercontent.com/tv-logo/tv-logos/main/countries/canada/"
)
NBA_TV_LOGO = (
    "https://raw.githubusercontent.com/tv-logo/tv-logos/main/"
    "countries/united-states/nba-tv-us.png"
)

# Order is intentional: Sportsnet first (the Canadian NBA carrier many users
# look for), then TSN 1-5, then NBA TV's TVNow mirror. Anything missing from
# the TVNow API or failing the health check is simply skipped.
TVNOW_CHANNELS = [
    {"slug": "sportsnet-360", "tvg_id": "Sportsnet360.ca@SD",
     "logo": TVLOGOS_CA + "sportsnet-360-ca.png"},
    {"slug": "sportsnet-east", "tvg_id": "Sportsnet.ca@East",
     "logo": TVLOGOS_CA + "sportsnet-east-ca.png"},
    {"slug": "sportsnet-one", "tvg_id": "SportsnetOne.ca@SD",
     "logo": TVLOGOS_CA + "sportsnet-one-ca.png"},
    {"slug": "sportsnet-ontario", "tvg_id": "Sportsnet.ca@Ontario",
     "logo": TVLOGOS_CA + "sportsnet-ontario-ca.png"},
    {"slug": "sportsnet-west", "tvg_id": "Sportsnet.ca@West",
     "logo": TVLOGOS_CA + "sportsnet-west-ca.png"},
    {"slug": "sportsnet-pacific", "tvg_id": "Sportsnet.ca@Pacific",
     "logo": TVLOGOS_CA + "sportsnet-pacific-ca.png"},
    {"slug": "sportsnet-world", "tvg_id": "SportsnetWorld.ca@SD",
     "logo": TVLOGOS_CA + "sportsnet-world-ca.png"},
    {"slug": "tsn1", "tvg_id": "TSN1.ca@SD",
     "logo": TVLOGOS_CA + "tsn-1-ca.png"},
    {"slug": "tsn2", "tvg_id": "TSN2.ca@SD",
     "logo": TVLOGOS_CA + "tsn-2-ca.png"},
    {"slug": "tsn3", "tvg_id": "TSN3.ca@SD",
     "logo": TVLOGOS_CA + "tsn-3-ca.png"},
    {"slug": "tsn4", "tvg_id": "TSN4.ca@SD",
     "logo": TVLOGOS_CA + "tsn-4-ca.png"},
    {"slug": "tsn5", "tvg_id": "TSN5.ca@SD",
     "logo": TVLOGOS_CA + "tsn-5-ca.png"},
    {"slug": "nba-tv", "tvg_id": "NBATV.us@SD", "label": "NBA TV (TVNow)",
     "logo": NBA_TV_LOGO},
]

# NBA-branded streams that are verified to play from Canada. They are pinned
# to specific mirrors (the US-only mirrors in iptv-org are geo-blocked here).
# Each entry is still health-checked on every build.
# Format: (stream file, stream URL, tvg-id, fallback display name, fallback logo)
NBA_PINNED = [
    ("us.m3u", "http://rezofoot.tv/NBATV/index.m3u8",
     "NBATV.us@SD", "NBA TV (720p)", NBA_TV_LOGO),
    ("us_pluto.m3u", "https://jmp2.uk/plu-6792c30abc03978b9b8bb832.m3u8",
     "", "The NBA Channel (720p)", NBA_TV_LOGO),
    ("us_tubi.m3u",
     "https://live-manifest.production-public.tubi.io/live/"
     "553b8d5e-fd2a-4a61-bdfa-73b34c299d75/playlist.m3u8",
     "", "NBA FAST Channel (720p)", NBA_TV_LOGO),
    ("ro.m3u", "https://stream1.antenaplay.ro/promo/nba-meci/playlist.m3u8",
     "NBAAntenaPlay.ro@SD", "NBA AntenaPlay (576p)", None),
]

# These URLs answer residential Canadian IPs but reject GitHub's US datacenter
# runner with HTTP 403. A 403 from the runner is therefore treated as "still
# available in Canada, keep it", while a 404/timeout still removes the entry.
CA_ONLY_403_URLS = {"http://rezofoot.tv/NBATV/index.m3u8"}


# ---------------------------------------------------------------------------
# M3U helpers
# ---------------------------------------------------------------------------
def fetch_bytes(url: str, headers: dict | None = None, timeout: int = 180) -> bytes:
    request_headers = {"User-Agent": BROWSER_UA}
    if headers:
        request_headers.update(headers)
    req = urllib.request.Request(url, headers=request_headers)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read()


def split_extinf(extinf: str) -> tuple[str, str]:
    """Split an #EXTINF line at the first comma outside double quotes."""
    in_quotes = False
    for i, ch in enumerate(extinf):
        if ch == '"':
            in_quotes = not in_quotes
        elif ch == "," and not in_quotes:
            return extinf[:i], extinf[i + 1:]
    raise ValueError(f"Malformed EXTINF (no unquoted comma): {extinf[:100]}")


def get_attr(extinf: str, name: str):
    m = re.search(rf'(?<=\s){re.escape(name)}="([^"]*)"', extinf)
    return m.group(1) if m else None


def set_attr(extinf: str, name: str, value: str) -> str:
    if re.search(rf'(?<=\s){re.escape(name)}="[^"]*"', extinf):
        return re.sub(
            rf'(?<=\s){re.escape(name)}="[^"]*"',
            lambda _m: f'{name}="{value}"',
            extinf,
            count=1,
        )
    head, title = split_extinf(extinf)
    return f'{head} {name}="{value}",{title}'


def title_of(extinf: str) -> str:
    return split_extinf(extinf)[1]


def replace_title(extinf: str, new_title: str) -> str:
    head, _ = split_extinf(extinf)
    return f"{head},{new_title}"


def pipe_header_url(url: str) -> str:
    """Kodi/TiviMate-style per-URL headers (pipe-separated, URL-encoded)."""
    headers = "&".join(
        [
            f"User-Agent={quote(BROWSER_UA)}",
            f"Referer={quote(TVNOW_REFERER)}",
            f"Origin={quote(TVNOW_ORIGIN)}",
        ]
    )
    return f"{url}|{headers}"


def parse_m3u(text: str) -> list[dict]:
    lines = text.splitlines()
    entries: list[dict] = []
    i = 0
    while i < len(lines):
        line = lines[i]
        if not line.startswith("#EXTINF"):
            i += 1
            continue
        extinf = line
        opts: list[str] = []
        i += 1
        while i < len(lines) and lines[i].startswith("#"):
            opts.append(lines[i])
            i += 1
        url = None
        if i < len(lines) and lines[i] and not lines[i].startswith("#"):
            url = lines[i]
            i += 1
        entries.append(
            {"extinf": extinf, "opts": opts, "url": url, "title": title_of(extinf)}
        )
    return entries


def render_entry(entry: dict) -> list[str]:
    out = [entry["extinf"], *entry["opts"]]
    if entry["url"]:
        out.append(entry["url"])
    return out


def write_playlist(path: str, lines: list[str]) -> None:
    tmp = f"{path}.tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as fh:
        fh.write("\n".join(lines) + "\n")
    # atomic replace so a failed build never leaves a half-written playlist
    os.replace(tmp, path)


# ---------------------------------------------------------------------------
# Health check
# ---------------------------------------------------------------------------
STATUS_MARKER = "\n__HLS_STATUS__"


def curl_manifest(
    url: str, ua: str, referer: str | None, origin: str | None, timeout: int
) -> tuple[str, str, str, str, str]:
    cmd = [
        "curl", "-sS", "-L", "--max-time", str(timeout), "-A", ua,
        "-w", STATUS_MARKER
        + "%{http_code}|%{content_type}|%{size_download}|%{url_effective}",
    ]
    if referer:
        cmd += ["-e", referer]
    if origin:
        cmd += ["-H", f"Origin: {origin}"]
    cmd.append(url)
    try:
        proc = subprocess.run(
            cmd, capture_output=True, text=True, errors="replace",
            timeout=timeout + 5,
        )
    except subprocess.TimeoutExpired:
        return "000", "", "0", "", ""
    out = proc.stdout or ""
    body, marker, status = out.rpartition(STATUS_MARKER)
    if not marker:
        return "000", "", "0", out, ""
    parts = status.split("|", 3)
    return (
        parts[0] if len(parts) > 0 else "000",
        parts[1] if len(parts) > 1 else "",
        parts[2] if len(parts) > 2 else "0",
        body,
        parts[3] if len(parts) > 3 else "",
    )


def curl_segment(
    url: str, ua: str, referer: str | None, origin: str | None, timeout: int
) -> tuple[str, str, str]:
    cmd = [
        "curl", "-sS", "-L", "--max-time", str(timeout), "-o", "/dev/null",
        "-w", "%{http_code}|%{content_type}|%{size_download}",
        "-A", ua, "-r", "0-2048",
    ]
    if referer:
        cmd += ["-e", referer]
    if origin:
        cmd += ["-H", f"Origin: {origin}"]
    cmd.append(url)
    try:
        proc = subprocess.run(
            cmd, capture_output=True, text=True, errors="replace",
            timeout=timeout + 5,
        )
    except subprocess.TimeoutExpired:
        return "000", "", "0"
    parts = (proc.stdout or "").split("|")
    return (
        parts[0] if len(parts) > 0 else "000",
        parts[1] if len(parts) > 1 else "",
        parts[2] if len(parts) > 2 else "0",
    )


def playlist_uris(text: str) -> list[str]:
    return [
        line.strip()
        for line in text.splitlines()
        if line.strip() and not line.startswith("#")
    ]


def curl_probe(
    url: str,
    *,
    ua: str = BROWSER_UA,
    referer: str | None = None,
    origin: str | None = None,
    accept_403: bool = False,
    require_segment: bool = True,
    attempts: int = 2,
    timeout: int = 10,
) -> tuple[bool, str]:
    """Return (healthy, status).

    Checks the manifest *and* the newest media segment. A live HLS manifest
    whose newest segment returns 502 is not healthy; an old first segment
    expiring is normal for a live sliding window, which is why we use the
    last URI in the media playlist.
    """
    last = "no attempt"
    for attempt in range(attempts):
        code, ctype, _size, body, effective_url = curl_manifest(
            url, ua, referer, origin, timeout
        )
        if accept_403 and code == "403":
            return True, "manifest 403 (kept for Canada)"
        is_hls = "mpegurl" in ctype.lower() or body.lstrip().startswith("#EXTM3U")
        if code not in ("200", "206") or not is_hls or not body:
            last = f"manifest {code or '000'} {ctype or '-'}"
            if attempt + 1 < attempts:
                time.sleep(1.0)
            continue
        if not require_segment:
            return True, f"manifest {code} (segment check skipped)"

        # A master playlist points at one or more media playlists.
        if "#EXT-X-STREAM-INF" in body:
            candidates = []
            for variant in playlist_uris(body)[:3]:
                variant_url = urljoin(effective_url or url, variant)
                vcode, _vctype, _vsize, vbody, veffective = curl_manifest(
                    variant_url, ua, referer, origin, timeout
                )
                if vcode in ("200", "206") and vbody:
                    candidates.append((veffective or variant_url, vbody))
            if not candidates:
                last = "manifest 200, variants unavailable"
                if attempt + 1 < attempts:
                    time.sleep(1.0)
                continue
        else:
            candidates = [(effective_url or url, body)]

        checked_any = False
        for playlist_url, playlist_body in candidates:
            segments = playlist_uris(playlist_body)
            if not segments:
                continue
            checked_any = True
            # TVNow's segment upstreams occasionally fail a single request
            # with a transient 502. Try the last three segments before calling
            # a live channel dead.
            for segment_uri in reversed(segments[-3:]):
                segment_url = urljoin(playlist_url, segment_uri)
                scode, sctype, ssize = curl_segment(
                    segment_url, ua, referer, origin, timeout
                )
                last = f"manifest 200, segment {scode} {sctype or '-'} {ssize}B"
                try:
                    size_ok = int(ssize) > 1000
                except ValueError:
                    size_ok = False
                if (
                    scode in ("200", "206")
                    and size_ok
                    and "text/html" not in sctype.lower()
                    and "json" not in sctype.lower()
                ):
                    return True, last

        if not checked_any:
            last = "manifest 200, no segments"
        if attempt + 1 < attempts:
            time.sleep(1.0)
    return False, last


def header_values(entry: dict) -> tuple[str, str | None, str | None]:
    """Extract user-agent/referrer/origin from EXTINF attrs or #EXTVLCOPT."""
    ua = get_attr(entry["extinf"], "http-user-agent") or BROWSER_UA
    referer = get_attr(entry["extinf"], "http-referrer")
    origin = get_attr(entry["extinf"], "http-origin")
    for opt in entry["opts"]:
        if opt.startswith("#EXTVLCOPT:http-user-agent="):
            ua = opt.split("=", 1)[1]
        elif opt.startswith("#EXTVLCOPT:http-referrer="):
            referer = opt.split("=", 1)[1]
        elif opt.startswith("#EXTVLCOPT:http-origin="):
            origin = opt.split("=", 1)[1]
    return ua, referer, origin


# ---------------------------------------------------------------------------
# Build
# ---------------------------------------------------------------------------
def load_tvnow_channels() -> dict[str, dict]:
    raw = fetch_bytes(TVNOW_API_URL, {"Accept": "application/json"}, timeout=60)
    data = json.loads(raw.decode("utf-8"))
    if not data.get("ok"):
        raise RuntimeError(f"TVNow API returned ok=false: {data.get('error')}")
    return {
        c["slug"]: c
        for c in data.get("channels", [])
        if c.get("slug") and c.get("playback")
    }


def load_allowlist() -> set[str]:
    path = Path(ALLOWLIST_FILE)
    if not path.exists():
        raise RuntimeError(
            f"{ALLOWLIST_FILE} is missing; run refresh_ca_allowlist.py from "
            "a Canadian connection first"
        )
    ids = {
        line.strip()
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.startswith("#")
    }
    if not ids:
        raise RuntimeError(f"{ALLOWLIST_FILE} contains no channel ids")
    return ids


def build() -> None:
    print("Downloading iptv-org index ...", file=sys.stderr)
    index_entries = parse_m3u(
        fetch_bytes(INDEX_URL).decode("utf-8", errors="replace")
    )
    print(f"  {len(index_entries)} channels", file=sys.stderr)

    print("Downloading iptv-org repository archive ...", file=sys.stderr)
    archive = fetch_bytes(REPO_ZIP_URL)

    print("Fetching TVNow channel API ...", file=sys.stderr)
    tvnow_channels = load_tvnow_channels()
    print(f"  {len(tvnow_channels)} channels offered", file=sys.stderr)

    # Logos and metadata from the main index.
    logo_by_id: dict[str, str] = {}
    for entry in index_entries:
        tvg_id = get_attr(entry["extinf"], "tvg-id") or ""
        logo = get_attr(entry["extinf"], "tvg-logo")
        if tvg_id and logo:
            logo_by_id.setdefault(tvg_id, logo)

    # ---- Parse the stream files we need from the archive ---------------
    needed_files = {source[0] for source in NBA_PINNED}
    stream_files: dict[str, list[dict]] = {}
    with zipfile.ZipFile(io.BytesIO(archive)) as zf:
        archive_names = set(zf.namelist())
        for filename in needed_files:
            path = f"iptv-master/streams/{filename}"
            if path not in archive_names:
                print(f"  ! missing stream file in archive: {path}", file=sys.stderr)
                stream_files[filename] = []
                continue
            stream_files[filename] = parse_m3u(
                zf.read(path).decode("utf-8", errors="replace")
            )

    # ---- Build candidate entries (all go through the health check) ------
    pending: list[dict] = []

    # TVNow: TSN / Sportsnet / NBA TV with their required headers.
    for spec in TVNOW_CHANNELS:
        channel = tvnow_channels.get(spec["slug"])
        if channel is None:
            print(f"  skip {spec['slug']} (not in TVNow API)", file=sys.stderr)
            continue
        label = spec.get("label") or channel.get("name") or spec["slug"]
        extinf = (
            f'#EXTINF:-1 tvg-id="{spec["tvg_id"]}" tvg-logo="{spec["logo"]}" '
            f'http-referrer="{TVNOW_REFERER}" http-user-agent="{BROWSER_UA}" '
            f'http-origin="{TVNOW_ORIGIN}" group-title="{NBA_SECTION}",{label}'
        )
        opts = [
            f"#EXTVLCOPT:http-origin={TVNOW_ORIGIN}",
            f"#EXTVLCOPT:http-referrer={TVNOW_REFERER}",
            f"#EXTVLCOPT:http-user-agent={BROWSER_UA}",
        ]
        pending.append(
            {
                "name": label,
                "extinf": extinf,
                "opts": opts,
                "url": channel["playback"],
                # TVNow's TSN media segments are occasionally flaky in a
                # single probe even though the channel manifest is live and
                # plays. For these TVNow entries require a healthy manifest
                # only; dead upstreams (Sportsnet/NBA TV) return 502 here.
                "probe": {
                    "ua": BROWSER_UA,
                    "referer": TVNOW_REFERER,
                    "origin": TVNOW_ORIGIN,
                    "require_segment": False,
                },
                "pipe": {
                    "name": f"{label} (pipe headers)",
                    "extinf": replace_title(extinf, f"{label} (pipe headers)"),
                    "opts": [],
                    "url": pipe_header_url(channel["playback"]),
                },
            }
        )

    # Pinned NBA-branded entries (metadata from iptv-org, checked here).
    for filename, url, tvg_id, fallback_name, fallback_logo in NBA_PINNED:
        source = next(
            (e for e in stream_files.get(filename, []) if e["url"] == url), None
        )
        if source is None:
            print(
                f"  ! source missing from {filename}, using fallback metadata: {url}",
                file=sys.stderr,
            )
            extinf = (
                f'#EXTINF:-1 tvg-id="{tvg_id}" group-title="{NBA_SECTION}",'
                f"{fallback_name}"
            )
            opts: list[str] = []
        else:
            extinf = set_attr(source["extinf"], "group-title", NBA_SECTION)
            opts = list(source["opts"])

        if not get_attr(extinf, "tvg-logo"):
            logo = logo_by_id.get(tvg_id) or fallback_logo
            if logo:
                extinf = set_attr(extinf, "tvg-logo", logo)

        ua, referer, origin = header_values(
            {"extinf": extinf, "opts": opts}
        )
        pending.append(
            {
                "name": title_of(extinf),
                "extinf": extinf,
                "opts": opts,
                "url": url,
                "direct": True,
                "probe": {
                    "ua": ua,
                    "referer": referer,
                    "origin": origin,
                    "accept_403": url in CA_ONLY_403_URLS,
                },
            }
        )

    # Health check in parallel; keep only the entries that answer.
    print(f"Checking {len(pending)} NBA Live (Canada) streams ...", file=sys.stderr)
    with cf.ThreadPoolExecutor(max_workers=8) as pool:
        results = list(
            pool.map(
                lambda item: curl_probe(item["url"], **item["probe"]),
                pending,
            )
        )

    direct_entries: list[dict] = []
    tvnow_entries: list[tuple[dict, dict]] = []
    for item, (ok, status) in zip(pending, results):
        print(f"  {'OK  ' if ok else 'DROP'} {item['name']:32s} {status}",
              file=sys.stderr)
        if not ok:
            continue
        entry = {
            "extinf": item["extinf"],
            "opts": item["opts"],
            "url": item["url"],
            "title": title_of(item["extinf"]),
        }
        if item.get("direct"):
            direct_entries.append(entry)
        else:
            tvnow_entries.append((item, entry))

    # Header-free NBA-branded channels first: these play in the widest set of
    # players. TSN/Sportsnet need per-stream Origin headers, so they go after.
    nba_entries: list[dict] = list(direct_entries)
    for item, entry in tvnow_entries:
        nba_entries.append(entry)
        if item.get("pipe"):
            pipe = item["pipe"]
            nba_entries.append(
                {
                    "extinf": pipe["extinf"],
                    "opts": pipe["opts"],
                    "url": pipe["url"],
                    "title": title_of(pipe["extinf"]),
                }
            )

    print(f"  {NBA_SECTION}: {len(nba_entries)} entries", file=sys.stderr)

    # ---- Keep only channels that passed the Canada-side allowlist -------
    allowlist = load_allowlist()
    print(f"  CA allowlist: {len(allowlist)} channel ids", file=sys.stderr)

    # Categories are the original iptv-org group-title categories: nothing is
    # merged or renamed. A channel tagged with several original categories is
    # placed in each of them (matching iptv-org's per-category playlists).
    buckets: dict[str, list[dict]] = defaultdict(list)
    skipped_by_allowlist = 0
    for entry in index_entries:
        if not entry["url"]:
            continue
        tvg_id = get_attr(entry["extinf"], "tvg-id") or ""
        if tvg_id not in allowlist:
            skipped_by_allowlist += 1
            continue
        groups = [
            part.strip()
            for part in (get_attr(entry["extinf"], "group-title") or "Undefined").split(";")
            if part.strip()
        ] or ["Undefined"]
        seen: set[str] = set()
        for section in groups:
            if section in seen:
                continue
            seen.add(section)
            extinf = set_attr(entry["extinf"], "group-title", section)
            buckets[section].append(
                {
                    "extinf": extinf,
                    "opts": entry["opts"],
                    "url": entry["url"],
                    "title": title_of(extinf),
                }
            )

    print(
        f"  kept {len(index_entries) - skipped_by_allowlist} main-index channels; "
        f"dropped {skipped_by_allowlist} not in the CA allowlist",
        file=sys.stderr,
    )

    for section in buckets:
        buckets[section].sort(key=lambda e: e["title"].casefold())

    section_order = [NBA_SECTION]
    section_order.extend(c for c in CATEGORY_ORDER if c in buckets)
    section_order.extend(
        sorted(c for c in buckets if c not in CATEGORY_ORDER)
    )

    # ---- Write playlists ------------------------------------------------
    header = ['#EXTM3U x-tvg-url="https://epg.kanya.io/us/guide.xml.gz"']

    all_lines = list(header)
    counts: OrderedDict[str, int] = OrderedDict()
    counts[NBA_SECTION] = len(nba_entries)
    all_lines.extend(line for e in nba_entries for line in render_entry(e))
    for section in section_order[1:]:
        entries = buckets.get(section, [])
        counts[section] = len(entries)
        all_lines.extend(line for e in entries for line in render_entry(e))

    write_playlist(OUT_ALL, all_lines)

    nba_lines = list(header)
    nba_lines.extend(line for e in nba_entries for line in render_entry(e))
    write_playlist(OUT_NBA, nba_lines)

    direct_lines = ["#EXTM3U"]
    direct_lines.extend(line for e in direct_entries for line in render_entry(e))
    write_playlist(OUT_NBA_DIRECT, direct_lines)
    print(f"  {OUT_NBA_DIRECT}: {len(direct_entries)} header-free NBA entries",
          file=sys.stderr)

    # APTV has no per-channel pipe-header syntax. Keep only the normal entries
    # (the NBA group's Origin/Referer headers are supplied in APTV's own
    # "Custom Header" field for that source).
    aptv_nba_entries = [
        e for e in nba_entries if not e["title"].endswith(" (pipe headers)")
    ]

    aptv_nba_lines = list(header)
    aptv_nba_lines.extend(
        line for e in aptv_nba_entries for line in render_entry(e)
    )
    write_playlist(OUT_APTV_NBA, aptv_nba_lines)

    aptv_all_lines = list(header)
    aptv_all_lines.extend(
        line for e in aptv_nba_entries for line in render_entry(e)
    )
    for section in section_order[1:]:
        aptv_all_lines.extend(
            line for e in buckets.get(section, []) for line in render_entry(e)
        )
    write_playlist(OUT_APTV_ALL, aptv_all_lines)
    print(
        f"  {OUT_APTV_ALL} / {OUT_APTV_NBA}: APTV-safe (no pipe-header entries)",
        file=sys.stderr,
    )

    total = sum(counts.values())
    print(
        f"Wrote {OUT_ALL} ({total} entries), {OUT_NBA} "
        f"({counts[NBA_SECTION]} entries)",
        file=sys.stderr,
    )
    for section, n in counts.items():
        print(f"  {section:20s} {n:5d}", file=sys.stderr)


if __name__ == "__main__":
    build()

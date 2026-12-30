#!/usr/bin/env python3
"""Check every iptv-org channel from this machine's network and write
``ca-allowlist.txt``.

The GitHub-hosted runners are in the US, so they cannot tell whether a stream
is geo-accessible from Canada. This script is meant to be run from a Canadian
connection (for example this Mac). The hourly GitHub workflow then uses the
allowlist to keep only those channels while refreshing their metadata from
iptv-org.

Usage:
    python3 refresh_ca_allowlist.py
    python3 refresh_ca_allowlist.py --limit 200 --workers 20
"""

from __future__ import annotations

import argparse
import concurrent.futures as cf
import datetime
import subprocess
import sys
import threading
import urllib.request
from collections import Counter
from pathlib import Path
from urllib.parse import urlparse

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from build_playlist import (  # noqa: E402
    BROWSER_UA,
    curl_probe,
    get_attr,
    header_values,
    parse_m3u,
    title_of,
)

INDEX_URL = "https://iptv-org.github.io/iptv/index.m3u"
ALLOWLIST_FILE = HERE / "ca-allowlist.txt"
RESULTS_FILE = HERE / "ca-check-results.tsv"
STATUS_MARKER = "\n__CA_STATUS__"


def fetch_index() -> str:
    req = urllib.request.Request(INDEX_URL, headers={"User-Agent": BROWSER_UA})
    with urllib.request.urlopen(req, timeout=180) as resp:
        return resp.read().decode("utf-8", errors="replace")


def quick_head(
    url: str,
    ua: str,
    referer: str | None,
    origin: str | None,
    timeout: int,
) -> tuple[str, str, str, str]:
    """Fetch just the first 4 KB to classify non-.m3u8 URLs."""
    marker = STATUS_MARKER
    cmd = [
        "curl", "-sS", "-L", "--max-time", str(timeout), "-A", ua,
        "-r", "0-4096",
        "-w", marker + "%{http_code}|%{content_type}|%{size_download}",
    ]
    if referer:
        cmd += ["-e", referer]
    if origin:
        cmd += ["-H", f"Origin: {origin}"]
    cmd.append(url)
    try:
        proc = subprocess.run(
            cmd, capture_output=True, text=True, errors="replace",
            timeout=timeout + 4,
        )
    except subprocess.TimeoutExpired:
        return "000", "", "0", ""
    out = proc.stdout or ""
    body, sep, status = out.rpartition(marker)
    if not sep:
        return "000", "", "0", out
    parts = status.split("|")
    return (
        parts[0] if len(parts) > 0 else "000",
        parts[1] if len(parts) > 1 else "",
        parts[2] if len(parts) > 2 else "0",
        body,
    )


def check_entry(entry: dict, timeout: int) -> tuple[bool, str]:
    url = entry.get("url") or ""
    if not url.lower().startswith(("http://", "https://")):
        return False, "non-http scheme"
    ua, referer, origin = header_values(entry)

    if ".m3u8" in url.lower():
        ok, status = curl_probe(
            url, ua=ua, referer=referer, origin=origin,
            attempts=1, timeout=timeout,
        )
        return ok, status

    code, ctype, size, body = quick_head(url, ua, referer, origin, timeout)
    if code not in ("200", "206"):
        return False, f"http {code or '000'} {ctype or '-'}"

    low_type = ctype.lower()
    body_start = body.lstrip("\ufeff \t\r\n")

    # HLS served without a .m3u8 path/extension.
    if "mpegurl" in low_type or body_start.startswith("#EXTM3U"):
        return curl_probe(
            url, ua=ua, referer=referer, origin=origin,
            attempts=1, timeout=timeout,
        )

    # DASH manifest: reachable manifest is enough for this pass.
    if "dash+xml" in low_type or body_start.startswith("<?xml"):
        if "<MPD" in body_start:
            return True, f"http {code} dash+xml"

    # Don't treat an HTML/JSON/error page as a stream.
    if "text/html" in low_type or "html" in low_type:
        return False, f"http {code} html"
    if "application/json" in low_type or "json" in low_type:
        return False, f"http {code} json"
    if "text/plain" in low_type:
        return False, f"http {code} text/plain (not HLS)"

    if not body and (not size or size == "0"):
        return False, f"http {code} {ctype or '-'} empty"

    # MPEG-TS / FLV / raw HTTP / MP4 / audio streams etc.
    if any(
        key in low_type
        for key in (
            "video/", "audio/", "mpegts", "mp2t", "octet-stream",
            "flv", "mp4",
        )
    ):
        return True, f"http {code} {ctype or '-'}"

    if not low_type and body:
        return True, f"http {code} unknown-type non-empty"
    return False, f"http {code} {ctype or '-'}"


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--workers", type=int, default=40)
    parser.add_argument("--passes", type=int, default=3)
    args = parser.parse_args()

    print("Downloading iptv-org index ...", file=sys.stderr)
    entries = parse_m3u(fetch_index())
    if args.limit:
        entries = entries[: args.limit]
    print(f"  {len(entries)} channels", file=sys.stderr)

    # Results: index -> (ok, status, pass_number)
    results: dict[int, tuple[bool, str, int]] = {}
    host_sems: dict[str, threading.Semaphore] = {}
    host_lock = threading.Lock()
    host_limit = [4]

    def host_semaphore(url: str) -> threading.Semaphore:
        host = urlparse(url).netloc.lower()
        with host_lock:
            sem = host_sems.get(host)
            if sem is None:
                sem = threading.Semaphore(host_limit[0])
                host_sems[host] = sem
            return sem

    def run_pass(
        pass_number: int, timeout: int, workers: int, per_host: int, targets: list[int]
    ) -> bool:
        host_limit[0] = per_host
        host_sems.clear()
        done = 0
        ok_count = 0

        def worker(index: int):
            entry = entries[index]
            url = entry.get("url") or ""
            try:
                sem = host_semaphore(url)
            except Exception:
                sem = None
            try:
                if sem:
                    with sem:
                        ok, status = check_entry(entry, timeout)
                else:
                    ok, status = check_entry(entry, timeout)
            except Exception as exc:  # noqa: BLE001
                ok, status = False, f"error {exc!r}"
            return index, ok, status

        with cf.ThreadPoolExecutor(max_workers=workers) as pool:
            futures = [pool.submit(worker, index) for index in targets]
            for future in cf.as_completed(futures):
                index, ok, status = future.result()
                results[index] = (ok, status, pass_number)
                done += 1
                ok_count += int(ok)
                if done % 200 == 0 or done == len(targets):
                    print(
                        f"  pass {pass_number}: {done}/{len(targets)} "
                        f"ok={ok_count}",
                        file=sys.stderr,
                    )
        return True

    targets = list(range(len(entries)))
    for pass_number, (timeout, workers, per_host) in enumerate(
        (
            (6, args.workers, 4),
            (10, 16, 2),
            (14, 8, 1),
        )[: args.passes],
        start=1,
    ):
        if not targets:
            break
        print(
            f"Pass {pass_number}: {len(targets)} channels "
            f"({workers} workers, {timeout}s timeout)",
            file=sys.stderr,
        )
        run_pass(pass_number, timeout, workers, per_host, targets)
        targets = [
            index
            for index in targets
            if not results.get(index, (False, "", 0))[0]
        ]

    # Persist a report for debugging, then the allowlist the builder uses.
    with RESULTS_FILE.open("w", encoding="utf-8", newline="\n") as fh:
        fh.write("tvg_id\tok\tpass\tstatus\ttitle\n")
        for index, entry in enumerate(entries):
            ok, status, pass_number = results.get(
                index, (False, "not checked", 0)
            )
            # tvg-id is always present in the current iptv-org index.
            tvg_id = get_attr(entry["extinf"], "tvg-id") or ""
            fh.write(
                f"{tvg_id}\t{int(ok)}\t{pass_number}\t"
                f"{status.replace(chr(9), ' ')}\t{title_of(entry['extinf'])}\n"
            )

    passed = [index for index, (ok, _, _) in results.items() if ok]
    tvg_ids: list[str] = []

    for index in sorted(passed):
        tvg_id = get_attr(entries[index]["extinf"], "tvg-id") or ""
        if tvg_id:
            tvg_ids.append(tvg_id)

    now = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    with ALLOWLIST_FILE.open("w", encoding="utf-8", newline="\n") as fh:
        fh.write("# Canada-verified iptv-org channel allowlist\n")
        fh.write(f"# Generated {now} by refresh_ca_allowlist.py\n")
        fh.write(f"# {len(tvg_ids)} of {len(entries)} channels responded from this network\n")
        for tvg_id in tvg_ids:
            fh.write(tvg_id + "\n")

    counts = Counter(bool(results.get(i, (False,))[0]) for i in range(len(entries)))
    print(
        f"Working: {counts[True]} / {len(entries)}; wrote {ALLOWLIST_FILE.name}",
        file=sys.stderr,
    )
    for status, n in Counter(
        results.get(i, (False, "not checked", 0))[1] for i in range(len(entries))
    ).most_common(10):
        print(f"  {n:5d} {status}", file=sys.stderr)


if __name__ == "__main__":
    main()

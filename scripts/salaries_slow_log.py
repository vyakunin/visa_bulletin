#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# ///
"""Rank and classify the /salaries/ requests in vb_web's SLOW REQUEST log.

Usage
  uv run scripts/salaries_slow_log.py                        # pulls 24h from prod over ssh
  uv run scripts/salaries_slow_log.py --since-log 2026-12-14T11:30   # only lines at/after (log tz)
  ssh homeserver "docker logs vb_web --since 24h 2>&1" | uv run scripts/salaries_slow_log.py -

Classes for a request over --threshold-ms (default 10000):
  short_q      q of 1-2 characters (the whole-table aggregate path; should be zero)
  deep_page    q of 3+ characters on page >= 2 (the bounded walk can run out of budget)
  column_only  no q and no employer, only program/state/year-style filters
  employer     an employer filter (fenced path)
  other        anything else, page 1 of a q included

Reads the log only; touches no database. Exit 0 always.
"""

import argparse
import re
import subprocess
import sys
from collections import Counter
from datetime import datetime
from urllib.parse import parse_qs, urlsplit

LINE = re.compile(
    r"^(?P<ts>\d{4}-\d\d-\d\d \d\d:\d\d:\d\d),\d+ \S+ .*SLOW REQUEST: GET "
    r"(?P<url>/salaries/\S*) -> (?P<status>\d+) in (?P<ms>\d+)ms"
)
SHORT_Q_MAX = 2


def classify(url: str) -> str:
    params = parse_qs(urlsplit(url).query)
    q = (params.get("q") or [""])[0].strip()
    page = int((params.get("page") or ["1"])[0]) if (params.get("page") or ["1"])[0].isdigit() else 1
    if 0 < len(q) <= SHORT_Q_MAX:
        return "short_q"
    if params.get("employer") or params.get("employer_slug"):
        return "employer"
    if q and page >= 2:
        return "deep_page"
    if not q and params:
        return "column_only"
    return "other"


def read_lines(source: str) -> list[str]:
    if source == "-":
        return sys.stdin.read().splitlines()
    cmd = ["ssh", "homeserver", f"docker logs vb_web --since {source} 2>&1 | grep 'SLOW REQUEST' | grep /salaries"]
    return subprocess.run(cmd, capture_output=True, text=True, check=False).stdout.splitlines()


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("source", nargs="?", default="24h", help="'-' for stdin, else a docker --since window")
    ap.add_argument("--since-log", help="keep lines at/after this log-local time, YYYY-MM-DDTHH:MM")
    ap.add_argument("--threshold-ms", type=int, default=10_000)
    ap.add_argument("--top", type=int, default=15)
    args = ap.parse_args()

    cutoff = datetime.fromisoformat(args.since_log) if args.since_log else None
    rows = []
    for line in read_lines(args.source):
        m = LINE.search(line)
        if not m:
            continue
        ts = datetime.fromisoformat(m["ts"].replace(" ", "T"))
        if cutoff and ts < cutoff:
            continue
        rows.append((int(m["ms"]), ts, m["url"], m["status"]))

    over3 = [r for r in rows if r[0] > 3000]
    over = [r for r in rows if r[0] > args.threshold_ms]
    span = f"{min(r[1] for r in rows)} .. {max(r[1] for r in rows)}" if rows else "-"
    print(f"lines={len(rows)} over3s={len(over3)} over{args.threshold_ms // 1000}s={len(over)} span={span}")
    print("classes(>threshold):", dict(Counter(classify(r[2]) for r in over)))
    print("classes(>3s):", dict(Counter(classify(r[2]) for r in over3)))
    for ms, ts, url, status in sorted(rows, reverse=True)[: args.top]:
        print(f"{ms:>6}ms {ts:%m-%d %H:%M} {status} {classify(url):<11} {url}")


if __name__ == "__main__":
    main()

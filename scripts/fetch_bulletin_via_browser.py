#!/usr/bin/env python3
"""Fetch Visa Bulletin HTML through the minipc debug Chrome (bot-wall bypass).

travel.state.gov sits behind a Cloudflare managed challenge that 403s every non-browser
client. The minipc runs a headed debug Chrome on CDP :9222; this script downloads the
bulletin index + requested month pages through it into a cache dir that the prod ingest
reads via BULLETIN_HTML_CACHE_DIR (base.download / fetch_page prefer a cached file over
the network). See scripts/README.md and scripts/sync_bulletin_to_prod.sh for the
minipc->prod bridge.

The challenge never clears in a tab with automation attached, and clears by itself
within seconds in a plain one. So each run first loads the index in a plain tab, which
leaves a cf_clearance cookie in the profile, and only then attaches Playwright.

Inputs:
  --cache-dir DIR   Where to write fetched HTML (default: /tmp/bulletin_html_cache).
  --months LIST     Comma-separated YYYY-MM to fetch bulletin pages for
                    (default: current + next month, UTC). Only months whose link
                    exists on the index are fetched; missing = not published yet.
  --cdp URL         CDP endpoint (default: http://127.0.0.1:9222).
  --state-file PATH Release brackets carried across runs: per month, the last poll
                    whose index lacked it and the first that listed it. Omit to
                    record nothing.
Outputs:
  <cache-dir>/visa-bulletin.html                          (index)
  <cache-dir>/visa-bulletin-for-<month>-<year>.html       (each fetched month)
  <cache-dir>/release_observations.json                   (with --state-file: the
                    brackets, which refresh_bulletin turns into Bulletin.released_on)
  Prints a JSON summary {index_ok, months_available, months_fetched} to stdout.
Exit codes: 0 = index fetched (regardless of month availability); 2 = index fetch
failed (wall not passed / CDP down) so the caller can alert.

Runs on the MINIPC only (needs the debug Chrome). Not a prod/Bazel script.
"""

import argparse
import json
import logging
import re
import sys
import time
import urllib.request
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import quote

from dateutil.relativedelta import relativedelta

# Run as a file under `uv run`, outside Bazel: put the repo root on the path for the
# stdlib-only bracket module shared with the prod ingest.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from lib.business.bulletin.release_bracket import (  # noqa: E402
    RELEASE_OBSERVATIONS_FILENAME,
    dump_brackets,
    load_brackets,
    observe,
)

logging.basicConfig(
    level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s"
)
logger = logging.getLogger("fetch_bulletin")

INDEX_URL = "https://travel.state.gov/content/travel/en/legal/visa-law0/visa-bulletin.html"
BULLETIN_URL_TMPL = (
    "https://travel.state.gov/content/travel/en/legal/visa-law0/"
    "visa-bulletin/{fy_dir}/visa-bulletin-for-{month}-{year}.html"
)
LINK_RE = re.compile(r"visa-bulletin-for-([a-z]+)-(\d{4})\.html", re.IGNORECASE)

INDEX_TITLE = "visa bulletin"
CHALLENGE_TITLE_RE = re.compile(r"<title>\s*Just a moment", re.IGNORECASE)
CLEARANCE_TIMEOUT_S = 30


def _cdp_http(url: str, method: str = "GET") -> str:
    with urllib.request.urlopen(urllib.request.Request(url, method=method), timeout=10) as r:
        return r.read().decode("utf-8")


def _earn_clearance(cdp: str) -> bool:
    """Load the index in a plain tab until the challenge clears; True once it has.

    Must finish before anything attaches to the browser: an attached client keeps the
    challenge from clearing.
    """
    try:
        tab = json.loads(_cdp_http(f"{cdp}/json/new?{quote(INDEX_URL, safe='')}", method="PUT"))["id"]
    except OSError as e:
        logger.warning("Plain tab not opened: %s", e)
        return False
    try:
        for _ in range(CLEARANCE_TIMEOUT_S):
            titles = {t["id"]: t["title"] for t in json.loads(_cdp_http(f"{cdp}/json/list"))}
            if INDEX_TITLE in titles.get(tab, "").lower():
                return True
            time.sleep(1)
        logger.warning("Challenge did not clear in a plain tab within %ds", CLEARANCE_TIMEOUT_S)
        return False
    finally:
        _cdp_http(f"{cdp}/json/close/{tab}")


def _is_content(html: str) -> bool:
    """A page of the site, not a challenge shell (which echoes the requested URL)."""
    if CHALLENGE_TITLE_RE.search(html):
        return False
    return "visa-bulletin-for-" in html or len(html) > 50_000


def _fetch_via_browser(page, url: str, settle_ms: int = 7000) -> str:
    """Fetch one URL through the connected browser, reloading while it is not content."""
    for attempt in (1, 2):
        try:
            page.goto(url, wait_until="domcontentloaded", timeout=45000)
        except Exception as e:
            logger.info("goto churn (attempt %d) on %s: %s", attempt, url, type(e).__name__)
        page.wait_for_timeout(settle_ms)
        html = page.content()
        if _is_content(html):
            return html
        try:
            page.reload(wait_until="domcontentloaded", timeout=45000)
        except Exception as e:
            logger.info("reload churn on %s: %s", url, type(e).__name__)
        page.wait_for_timeout(settle_ms // 2)
        html = page.content()
        if _is_content(html):
            return html
    return html


def _default_months() -> list[str]:
    now = datetime.now(UTC)
    nxt = now + relativedelta(months=1)
    return [now.strftime("%Y-%m"), nxt.strftime("%Y-%m")]


def _month_link_name(year_month: str) -> str:
    """YYYY-MM -> visa-bulletin-for-<monthname>-<year>.html"""
    dt = datetime.strptime(year_month, "%Y-%m")
    return f"visa-bulletin-for-{dt.strftime('%B').lower()}-{dt.year}.html"


def _bulletin_url_for(year_month: str) -> str:
    """Construct the canonical bulletin URL. FY dir = calendar year of the bulletin's
    fiscal year; State Dept groups by FY (Oct-Sep), so Oct-Dec belong to FY = year+1."""
    dt = datetime.strptime(year_month, "%Y-%m")
    fy = dt.year + 1 if dt.month >= 10 else dt.year
    return BULLETIN_URL_TMPL.format(fy_dir=fy, month=dt.strftime("%B").lower(), year=dt.year)


def _record_brackets(state_file: Path, cache: Path, months: list[str], links: set[str]) -> None:
    """Fold this poll into the carried release brackets and hand them to the ingest."""
    brackets = load_brackets(state_file)
    now = datetime.now(UTC)
    for ym in months:
        month = datetime.strptime(ym, "%Y-%m").date()
        observe(brackets, month, _month_link_name(ym) in links, now)
    state_file.parent.mkdir(parents=True, exist_ok=True)
    dump_brackets(brackets, state_file)
    dump_brackets(brackets, cache / RELEASE_OBSERVATIONS_FILENAME)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--cache-dir", default="/tmp/bulletin_html_cache")
    ap.add_argument("--months", default=None, help="comma-separated YYYY-MM")
    ap.add_argument("--cdp", default="http://127.0.0.1:9222")
    ap.add_argument("--state-file", type=Path, default=None)
    args = ap.parse_args()

    from playwright.sync_api import sync_playwright

    cache = Path(args.cache_dir)
    cache.mkdir(parents=True, exist_ok=True)
    months = [m.strip() for m in args.months.split(",")] if args.months else _default_months()

    summary = {"index_ok": False, "months_requested": months,
               "months_available": [], "months_fetched": []}

    _earn_clearance(args.cdp)
    with sync_playwright() as p:
        browser = p.chromium.connect_over_cdp(args.cdp)
        ctx = browser.contexts[0]
        page = ctx.new_page()
        try:
            index_html = _fetch_via_browser(page, INDEX_URL)
            links = {m.group(0).lower() for m in LINK_RE.finditer(index_html)}
            if not links:
                title = re.search(r"<title>(.*?)</title>", index_html, re.DOTALL)
                logger.error(
                    "Index fetch did not yield bulletin links (wall not passed). len=%d title=%r",
                    len(index_html), title.group(1).strip() if title else None,
                )
                return 2
            (cache / "visa-bulletin.html").write_text(index_html, encoding="utf-8")
            summary["index_ok"] = True
            logger.info("Index saved: %d bulletin links", len(links))
            if args.state_file is not None:
                _record_brackets(args.state_file, cache, months, links)

            for ym in months:
                link_name = _month_link_name(ym)
                if link_name not in links:
                    logger.info("%s not on index yet (not published) — skipping", ym)
                    continue
                summary["months_available"].append(ym)
                html = _fetch_via_browser(page, _bulletin_url_for(ym))
                # A real bulletin page is large and contains the cutoff tables.
                if not _is_content(html) or len(html) < 50_000:
                    logger.warning("%s page looks like a challenge shell (len=%d) — not saving", ym, len(html))
                    continue
                (cache / link_name).write_text(html, encoding="utf-8")
                summary["months_fetched"].append(ym)
                logger.info("Saved %s (%d bytes)", link_name, len(html))
        finally:
            page.close()

    print(json.dumps(summary))
    return 0 if summary["index_ok"] else 2


if __name__ == "__main__":
    sys.exit(main())

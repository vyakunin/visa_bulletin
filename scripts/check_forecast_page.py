#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# ///
"""Check the next-month forecast page against the bulletin it forecasts from.

The pre-drop readiness check (`.claude/rules/seo_publish.md` § "Prediction pages ship
on a PRE-drop cadence") compares every cell /predictions/<month>-<year>/ renders with
the final-action cells of the newest bulletin: a "baseline" cell must equal the
bulletin, a forecast must hold or move forward from it, and no 80% range may end
years past its point forecast. It also counts the inbound links from the homepage
and the previous month's page, which are Google's discovery path to the new page.
Indexing is not checked here: ask GSC (`gsc_inspect_url`).

Usage
  check_forecast_page.py                       # month = newest bulletin + 1
  check_forecast_page.py --month january-2027
  check_forecast_page.py --print-sql           # the SQL it runs, nothing executed

Prereqs: ssh access to the `homeserver` alias, with `vb_postgres` and `vb_nginx`
running there. Page fetches go to the origin through `origin_check.py`.

Exit: 0 clean · 1 a finding (cell mismatch, forecast behind its baseline, absurd
range, missing rows, missing inbound link, non-200 page) · 2 transport failure.
"""
from __future__ import annotations

import argparse
import calendar
import datetime as dt
import re
import shlex
import subprocess
import sys
from dataclasses import dataclass
from html.parser import HTMLParser

import origin_check

SSH_HOST = "homeserver"
PSQL = ["docker", "exec", "vb_postgres", "psql", "-U", "visa_bulletin_user",
        "visa_bulletin", "-At", "-F", "|", "-c"]

# Column order of both rendered tables, and the `country` integer it maps to.
COUNTRY_BY_HEADER = {"Other Countries": 1, "China": 2, "India": 3, "Mexico": 4,
                     "Philippines": 5}
# Rendered row label -> visa_cutoff_date.visa_class (LIKE pattern for EB-5).
CLASS_BY_ROW = {"EB-1": "1st", "EB-2": "2nd", "EB-3": "3rd", "EB-4": "4th",
                "EB-5": "5th Unreserved%", "F1": "F1", "F2A": "F2A", "F2B": "F2B",
                "F3": "F3", "F4": "F4"}
# An upper bound this far past its point forecast is a calibration defect
# (EB-1 India "Jan 1, 2023 – Oct 2, 2026" on 2026-10-06); healthy runs top out near 214d.
MAX_RANGE_DAYS = 700
# Inbound links generated from upcoming_forecast_month() (tests/test_stable_prediction_url.py).
EXPECTED_LINKS = {"/": 1, "previous": 2}

_DATE_RE = re.compile(r"([A-Z][a-z]+ \d{1,2}, \d{4})")


@dataclass(frozen=True)
class Cutoff:
    """One cell's value: a date, or Current / Unavailable."""
    date: dt.date | None = None
    current: bool = False
    unavailable: bool = False

    def __str__(self) -> str:
        if self.current:
            return "Current"
        if self.unavailable:
            return "Unavailable"
        return self.date.isoformat() if self.date else "?"


@dataclass(frozen=True)
class PageCell:
    row: str
    country: int
    value: Cutoff
    is_baseline: bool


def parse_cell(text: str) -> tuple[Cutoff, bool]:
    """A rendered cell -> (value, is_baseline). The first date is the point value."""
    lowered = text.lower()
    is_baseline = "baseline" in lowered
    if lowered.startswith("current"):
        return Cutoff(current=True), is_baseline
    if lowered.startswith("unavailable"):
        return Cutoff(unavailable=True), is_baseline
    match = _DATE_RE.search(text)
    if not match:
        raise ValueError(f"unparseable cell: {text!r}")
    return Cutoff(date=dt.datetime.strptime(match.group(1), "%B %d, %Y").date()), is_baseline


class _TableParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.tables: list[list[list[str]]] = []
        self._table: list[list[str]] | None = None
        self._row: list[str] | None = None
        self._cell: list[str] | None = None

    def handle_starttag(self, tag, attrs):
        if tag == "table":
            self._table = []
        elif tag == "tr" and self._table is not None:
            self._row = []
        elif tag in ("td", "th") and self._row is not None:
            self._cell = []

    def handle_endtag(self, tag):
        if tag in ("td", "th") and self._cell is not None:
            self._row.append(" ".join(" ".join(self._cell).split()))
            self._cell = None
        elif tag == "tr" and self._row is not None:
            self._table.append(self._row)
            self._row = None
        elif tag == "table" and self._table is not None:
            self.tables.append(self._table)
            self._table = None

    def handle_data(self, data):
        if self._cell is not None:
            self._cell.append(data)


def parse_page(html: str) -> list[PageCell]:
    """Every forecast-table cell whose row and column the bulletin has."""
    parser = _TableParser()
    parser.feed(html)
    cells = []
    for table in parser.tables:
        if not table or table[0][:1] != ["Category"]:
            continue
        countries = [COUNTRY_BY_HEADER.get(h) for h in table[0][1:]]
        for row in table[1:]:
            if row[0] not in CLASS_BY_ROW:
                continue
            for country, text in zip(countries, row[1:]):
                if country is None:
                    continue
                value, is_baseline = parse_cell(text)
                cells.append(PageCell(row[0], country, value, is_baseline))
    return cells


def compare(cells: list[PageCell], bulletin: dict[tuple[str, int], Cutoff]) -> list[str]:
    """Findings: a baseline that differs, or a forecast behind its baseline."""
    findings = []
    for cell in cells:
        actual = bulletin.get((cell.row, cell.country))
        where = f"{cell.row} country={cell.country}"
        if actual is None:
            findings.append(f"{where}: no bulletin cell to compare with")
        elif cell.is_baseline:
            if cell.value != actual:
                findings.append(f"{where}: baseline {cell.value} != bulletin {actual}")
        elif actual.current and not cell.value.current:
            findings.append(f"{where}: forecast {cell.value} but bulletin is Current")
        elif actual.unavailable:
            findings.append(f"{where}: forecast {cell.value} for an Unavailable category")
        elif actual.date and cell.value.date and cell.value.date < actual.date:
            findings.append(f"{where}: forecast {cell.value} is behind bulletin {actual}")
    return findings


def month_slug(month: dt.date) -> str:
    return f"{calendar.month_name[month.month].lower()}-{month.year}"


def parse_month_slug(slug: str) -> dt.date:
    name, year = slug.rsplit("-", 1)
    return dt.date(int(year), list(calendar.month_name).index(name.capitalize()), 1)


def previous_month(month: dt.date) -> dt.date:
    return (month - dt.timedelta(days=1)).replace(day=1)


def next_month(month: dt.date) -> dt.date:
    return (month + dt.timedelta(days=32)).replace(day=1)


def bulletin_sql(publication: dt.date) -> str:
    return ("SELECT v.visa_class, v.country, v.cutoff_date, v.is_current, v.is_unavailable "
            "FROM visa_cutoff_date v JOIN bulletin b ON b.id = v.bulletin_id "
            f"WHERE b.publication_date = '{publication.isoformat()}' "
            "AND v.action_type = 'final_action'")


def predictions_sql(target: dt.date) -> str:
    """Newest run for the target month: rows, dated rows, widest range in days."""
    return ("SELECT pb.prediction_date, count(*), count(pc.predicted_date), "
            "coalesce(max(pc.confidence_high - pc.predicted_date), 0) "
            "FROM models_predictedcutoff pc "
            "JOIN models_predictedbulletin pb ON pb.id = pc.bulletin_id "
            f"WHERE pb.target_bulletin_month = '{target.isoformat()}' "
            "GROUP BY pb.prediction_date ORDER BY pb.prediction_date DESC LIMIT 1")


NEWEST_BULLETIN_SQL = "SELECT max(publication_date) FROM bulletin"


def psql(sql: str) -> list[list[str]]:
    remote = " ".join(shlex.quote(a) for a in [*PSQL, sql])
    proc = subprocess.run(["ssh", "-o", "BatchMode=yes", SSH_HOST, remote],
                          capture_output=True, text=True, timeout=120)
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr.strip() or f"psql exited {proc.returncode}")
    return [line.split("|") for line in proc.stdout.splitlines() if line]


def bulletin_cells(rows: list[list[str]]) -> dict[tuple[str, int], Cutoff]:
    """visa_cutoff_date rows -> {(rendered row label, country): value}."""
    label_by_class = {cls: label for label, cls in CLASS_BY_ROW.items() if "%" not in cls}
    cells = {}
    for visa_class, country, cutoff_date, is_current, is_unavailable in rows:
        label = "EB-5" if visa_class.startswith("5th Unreserved") else label_by_class.get(visa_class)
        if label is None:
            continue
        cells[(label, int(country))] = Cutoff(
            date=None if is_current == "t" or not cutoff_date else dt.date.fromisoformat(cutoff_date),
            current=is_current == "t", unavailable=is_unavailable == "t")
    return cells


def fetch_body(path: str) -> tuple[int | None, str]:
    status, body, _, error = origin_check.fetch(path, ssh_host=SSH_HOST, timeout=60, body=True)
    if error:
        raise RuntimeError(f"{path}: {error}")
    return status, body


def run(month: dt.date) -> list[str]:
    slug = month_slug(month)
    page_path = f"/predictions/{slug}/"
    publication = previous_month(month)
    findings = []

    status, html = fetch_body(page_path)
    if status != 200:
        return [f"{page_path} answered {status}"]
    cells = parse_page(html)
    bulletin = bulletin_cells(psql(bulletin_sql(publication)))
    if not bulletin:
        return [f"no final_action cells for the {publication} bulletin"]
    findings += compare(cells, bulletin)
    forecasts = [c for c in cells if not c.is_baseline]
    print(f"page {page_path}: {len(cells)} cells ({len(forecasts)} forecast) "
          f"vs bulletin {publication}")
    for cell in forecasts:
        print(f"  {cell.row} country={cell.country}: {cell.value} "
              f"(bulletin {bulletin.get((cell.row, cell.country))})")

    run_rows = psql(predictions_sql(month))
    if not run_rows:
        findings.append(f"no prediction rows for {month}")
    else:
        prediction_date, rows, dated, widest = run_rows[0]
        print(f"newest run {prediction_date}: {rows} rows, {dated} dated, widest range {widest}d")
        if int(widest) > MAX_RANGE_DAYS:
            findings.append(f"an 80% range ends {widest}d past its forecast (> {MAX_RANGE_DAYS}d)")

    href = f'href="{page_path}"'
    for label, path in (("/", "/"), ("previous", f"/predictions/{month_slug(publication)}/")):
        _, body = fetch_body(path)
        count = body.count(href)
        print(f"links to the page from {path}: {count}")
        if count != EXPECTED_LINKS[label]:
            findings.append(f"{path} links to {page_path} {count}x, expected {EXPECTED_LINKS[label]}")
    return findings


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--month", help="word-month slug, e.g. january-2027")
    ap.add_argument("--print-sql", action="store_true")
    args = ap.parse_args(argv)
    try:
        if args.month:
            month = parse_month_slug(args.month)
        else:
            month = next_month(dt.date.fromisoformat(psql(NEWEST_BULLETIN_SQL)[0][0]))
        if args.print_sql:
            print(bulletin_sql(previous_month(month)))
            print(predictions_sql(month))
            return 0
        findings = run(month)
    except (RuntimeError, subprocess.TimeoutExpired, OSError) as exc:
        print(f"transport failure: {exc}", file=sys.stderr)
        return 2
    for finding in findings:
        print(f"FINDING: {finding}")
    print("clean" if not findings else f"{len(findings)} finding(s)")
    return 1 if findings else 0


if __name__ == "__main__":
    sys.exit(main())

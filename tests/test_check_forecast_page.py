"""The forecast-page check catches a wrong cell and passes a right one.

`scripts/check_forecast_page.py` is the monthly pre-drop correctness check. Each
predicate is pinned twice: once where it must fire (the defect) and once where it
must stay quiet (the nearest correct page), so neither a dead check nor an
over-eager one passes.
"""

import datetime as dt
import importlib.util
import sys
from pathlib import Path

import pytest

_SCRIPTS = Path(__file__).resolve().parent.parent / "scripts"
sys.path.insert(0, str(_SCRIPTS))
_spec = importlib.util.spec_from_file_location("check_forecast_page",
                                               _SCRIPTS / "check_forecast_page.py")
cfp = importlib.util.module_from_spec(_spec)
sys.modules["check_forecast_page"] = cfp  # @dataclass resolves its module by name
_spec.loader.exec_module(cfp)

D = dt.date
PAGE = """
<table>
<tr><th>Category</th><th>Other Countries</th><th>China</th><th>India</th>
<th>Mexico</th><th>Philippines</th></tr>
<tr><td>EB-2</td><td>April 1, 2025 <span>baseline</span></td>
<td>October 11, 2021 <span>+10d</span> 80% range: Sep 10, 2021 – Nov 19, 2021</td>
<td>January 1, 2014 +2m</td><td>Current</td><td>Unavailable baseline</td></tr>
</table>
"""


def _bulletin(**overrides):
    cells = {("EB-2", 1): cfp.Cutoff(date=D(2025, 4, 1)),
             ("EB-2", 2): cfp.Cutoff(date=D(2021, 10, 1)),
             ("EB-2", 3): cfp.Cutoff(date=D(2013, 11, 1)),
             ("EB-2", 4): cfp.Cutoff(current=True),
             ("EB-2", 5): cfp.Cutoff(unavailable=True)}
    cells.update(overrides)
    return cells


def test_parse_page_reads_value_and_marker_per_country():
    cells = {(c.row, c.country): c for c in cfp.parse_page(PAGE)}
    assert cells[("EB-2", 1)] == cfp.PageCell("EB-2", 1, cfp.Cutoff(date=D(2025, 4, 1)), True)
    assert cells[("EB-2", 2)].value == cfp.Cutoff(date=D(2021, 10, 11))
    assert not cells[("EB-2", 2)].is_baseline
    assert cells[("EB-2", 4)].value.current
    assert cells[("EB-2", 5)].value.unavailable


def test_a_page_matching_its_bulletin_has_no_findings():
    assert cfp.compare(cfp.parse_page(PAGE), _bulletin()) == []


def test_a_baseline_cell_differing_from_the_bulletin_is_a_finding():
    findings = cfp.compare(cfp.parse_page(PAGE), _bulletin(**{}) | {
        ("EB-2", 1): cfp.Cutoff(date=D(2025, 5, 1))})
    assert findings == ["EB-2 country=1: baseline 2025-04-01 != bulletin 2025-05-01"]


def test_a_forecast_behind_its_bulletin_is_a_finding():
    findings = cfp.compare(cfp.parse_page(PAGE), _bulletin() | {
        ("EB-2", 2): cfp.Cutoff(date=D(2021, 11, 1))})
    assert findings == ["EB-2 country=2: forecast 2021-10-11 is behind bulletin 2021-11-01"]


def test_a_forecast_equal_to_its_bulletin_holds_and_is_not_a_finding():
    assert cfp.compare(cfp.parse_page(PAGE), _bulletin() | {
        ("EB-2", 2): cfp.Cutoff(date=D(2021, 10, 11))}) == []


def test_a_dated_forecast_where_the_bulletin_is_current_is_a_finding():
    findings = cfp.compare(cfp.parse_page(PAGE), _bulletin() | {
        ("EB-2", 3): cfp.Cutoff(current=True)})
    assert findings == ["EB-2 country=3: forecast 2014-01-01 but bulletin is Current"]


def test_bulletin_rows_map_eb5_unreserved_and_skip_set_asides():
    cells = cfp.bulletin_cells([
        ["5th Unreserved (including C5, T5, I5, R5, NU, RU)", "2", "2017-01-01", "f", "f"],
        ["5th Set Aside: Rural (20%, including NR, RR)", "2", "2026-12-01", "t", "f"],
        ["1st", "1", "2026-12-01", "t", "f"],
    ])
    assert cells == {("EB-5", 2): cfp.Cutoff(date=D(2017, 1, 1)),
                     ("EB-1", 1): cfp.Cutoff(current=True)}


@pytest.mark.parametrize("slug,month", [("january-2027", D(2027, 1, 1)),
                                         ("december-2026", D(2026, 12, 1))])
def test_month_slug_round_trips(slug, month):
    assert cfp.parse_month_slug(slug) == month
    assert cfp.month_slug(month) == slug


def test_previous_month_crosses_the_year():
    assert cfp.previous_month(D(2027, 1, 1)) == D(2026, 12, 1)
    assert cfp.next_month(D(2026, 12, 1)) == D(2027, 1, 1)

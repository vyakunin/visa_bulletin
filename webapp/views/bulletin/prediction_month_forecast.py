"""Per-month evergreen forecast landing pages.

SEO landing pages targeting the recurring high-intent query
"visa bulletin {month} {year} predictions" (the predictions cluster we already
rank top-3 for). Each page is a forward-looking FORECAST for ONE upcoming
Visa Bulletin month — the model's predicted Final Action / Filing cutoffs across
every employment-based and family-sponsored category and country, the predicted
month-over-month movement, an FAQ (FAQPage schema), and links into the live
dashboards + methodology.

This is distinct from /predictions/<category>/<year>-<month>/, which is the
backtest ACCURACY ARCHIVE (predicted vs actual) and 404s for any month without a
published bulletin. The forecast page covers exactly the gap that archive can't:
the *upcoming*, not-yet-published month people search for before the drop.

Deliberately CHEAP to render — NEVER calls the live VQS solver (the 23s path that
was explicitly removed from the FS pages, commit 4524f04). It reads only STORED
PredictedCutoff rows, which the hourly refresh publishes for the upcoming month
(latest bulletin month + 1) for every series. Once a target month's actual
bulletin lands, the URL 301-redirects to the accuracy archive (no duplicate page
for the same month).
"""

import json
import re
from dataclasses import dataclass
from datetime import date

from django.conf import settings
from django.http import Http404, HttpResponse
from django.shortcuts import render
from django.utils.html import escape
from django.utils.safestring import mark_safe

from django_config.cache_utils import cache_page_skip_bots
from lib.business.bulletin.eb_series import EB_SHORT_LABELS, series_key_for_label
from lib.business.bulletin.prediction_urls import MONTH_SLUGS
from lib.business.bulletin.release_schedule import (
    get_release_schedule,
    release_days_phrase,
)
from lib.business.vqs.october_reset import floor_for_target
from models.bulletin import Bulletin
from models.enums.country import Country
from models.enums.family_preference import FamilyPreference
from models.visa_cutoff_date import VisaCutoffDate
from models.vqs import PredictedCutoff
from webapp.views.bulletin.retention import (
    STATUS_CURRENT,
    STATUS_DATE,
    STATUS_UNAVAILABLE,
    make_record,
    retention_key,
)

# EB series key -> short display label. Grid rows and PredictedCutoff rows are
# keyed by the series key; the bulletin's own heading for that series is a
# separate string resolved per bulletin (EB-5 is renamed every few years) —
# see lib/business/bulletin/eb_series.py.
_EB_CLASSES = EB_SHORT_LABELS

# Countries shown in the forecast grid (the per-country-limited + "All" buckets).
_COUNTRIES = [
    Country.ALL,
    Country.CHINA,
    Country.INDIA,
    Country.MEXICO,
    Country.PHILIPPINES,
]

# The oversubscribed series that drive search demand — surfaced as headline cards.
_HEADLINE_SERIES = (
    ("2nd", Country.INDIA),
    ("3rd", Country.INDIA),
    ("2nd", Country.CHINA),
    ("3rd", Country.CHINA),
)

_FINAL = "final_action"
_FILING = "filing"

_MONTH_SLUG_TO_NUM = {name: i + 1 for i, name in enumerate(MONTH_SLUGS)}


# The six modeled series: EB-1/2/3 for China + India. Everything else falls back
# to a no-change "baseline" (methodology term) and is flagged so the UI can say so.
_MODELED_CLASSES = {"1st", "2nd", "3rd"}
_MODELED_COUNTRIES = {Country.CHINA.value, Country.INDIA.value}


def _is_baseline(visa_class: str, country: int) -> bool:
    """True for any series without a dedicated model (shown as a no-change baseline)."""
    return not (visa_class in _MODELED_CLASSES and country in _MODELED_COUNTRIES)


@dataclass
class _Forecast:
    """Predicted cutoff for one (visa_class, country, action_type) series."""

    display: str            # "October 1, 2020" | "Current" | "Unavailable" | "—"
    predicted_date: date | None
    movement: str | None    # "+45d", "-2m", "0", or None when not comparable
    movement_type: str      # "positive" | "negative" | "neutral" | "na"
    movement_prob: int | None = None   # 0-100, oversubscribed 1m series only
    movement_prob_label: str | None = None
    movement_prob_color: str | None = None
    is_unavailable: bool = False       # category hit its FY annual limit
    is_baseline: bool = False          # no dedicated model — no-change fallback
    ci_low: date | None = None         # calibrated 80% CI lower bound
    ci_high: date | None = None        # calibrated 80% CI upper bound
    # October-reset framing (Unavailable series only). reset_year is a STRUCTURAL
    # fact (Oct 1 of which year opens the new FY) and stays a field. The PROSE is
    # the stored explainer, rendered as safe HTML: describe_reset owns it, and
    # restating it here cost the page its floor awareness and let one series'
    # precedent render as every series' history.
    reset_year: int | None = None
    reset_explainer_html: str | None = None
    # A lower bound the State Department published for the reset, on a page whose
    # month it describes (october_reset.floor_for_target maps the reset-scoped
    # floor onto this target). It is NOT predicted_date: the row carries no point
    # estimate, so the bound never reaches accuracy scoring, and the cell reads
    # "At least <date>" rather than asserting a cutoff.
    lower_bound: date | None = None


def _fmt(d: date | None) -> str:
    return d.strftime("%B %-d, %Y") if d else "—"


def _sentence_case(text: str) -> str:
    """Upper-case the first character and leave the rest alone.

    ``str.capitalize`` lower-cases everything after it, which turned "the EB-2
    India Final Action Date" into "The eb-2 india final action date" — in the
    visible FAQ answer and in the FAQPage JSON-LD.
    """
    return text[:1].upper() + text[1:]


def _parse_iso(value: str | None) -> date | None:
    """An ISO date out of stored JSON, or None for anything unparseable."""
    try:
        return date.fromisoformat(value)
    except (TypeError, ValueError):
        return None


_BOLD = re.compile(r"\*\*([^*]+)\*\*")


def _explainer_html(markdown: str | None) -> str | None:
    """The stored reset explainer as safe HTML — escaped, then `**bold**` honoured.

    describe_reset (lib/business/vqs/october_reset.py) is the single owner of this
    prose, and publish_predictions stores its output on the row. Rendering it here
    is what keeps a published floor, and the pool-derived precedent, on the page:
    the template used to restate the narrative in markup, which could not see a
    floor and named one series' 2012 reset as every series' own history.

    Escaped before the bold pass, so a future explainer carrying a stray angle
    bracket cannot inject markup.
    """
    text = (markdown or "").strip()
    if not text:
        return None
    return mark_safe(_BOLD.sub(r"<strong>\1</strong>", escape(text)))


def _parse_slug(slug: str) -> date | None:
    """`october-2026` -> date(2026, 10, 1). None if not a valid month-year slug."""
    try:
        month_name, year_str = slug.rsplit("-", 1)
        month = _MONTH_SLUG_TO_NUM.get(month_name.lower())
        year = int(year_str)
    except (ValueError, AttributeError):
        return None
    if month is None or not (2000 <= year <= 2100):
        return None
    return date(year, month, 1)


def _movement(predicted: date | None, current: date | None) -> tuple[str | None, str]:
    """Predicted month-over-month movement vs the current (latest) actual cutoff."""
    if predicted is None or current is None:
        return None, "na"
    delta = (predicted - current).days
    if delta == 0:
        return "no change", "neutral"
    sign = "+" if delta > 0 else "−"
    mag = abs(delta)
    label = f"{sign}{mag // 30}m" if mag >= 30 else f"{sign}{mag}d"
    return label, ("positive" if delta > 0 else "negative")


def _prob_badge(p: float | None) -> tuple[int | None, str | None, str | None]:
    if p is None:
        return None, None, None
    pct = round(p * 100)
    if p < 0.40:
        return pct, "Stable", "success"
    if p < 0.68:
        return pct, "Watch", "warning"
    return pct, "Movement likely", "danger"


def _forecast_from_row(
    row: PredictedCutoff | None,
    current: VisaCutoffDate | None,
    visa_class: str = "",
    country: int = 0,
    *,
    target: date,
) -> _Forecast:
    # target is the month this page forecasts; it decides whether a reset-scoped
    # published floor is this row's forecast (october_reset.floor_for_target).
    """Build a display forecast from a stored prediction + the current actual baseline."""
    baseline = _is_baseline(visa_class, country)
    if row is None:
        return _Forecast(display="—", predicted_date=None, movement=None, movement_type="na", is_baseline=baseline)
    if row.predicted_date is not None:
        cur_date = current.cutoff_date if current and not current.is_unavailable else None
        move, mtype = _movement(row.predicted_date, cur_date)
        pct, plabel, pcolor = _prob_badge(row.movement_probability)
        return _Forecast(
            display=_fmt(row.predicted_date),
            predicted_date=row.predicted_date,
            movement=move,
            movement_type=mtype,
            movement_prob=pct,
            movement_prob_label=plabel,
            movement_prob_color=pcolor,
            is_baseline=baseline,
            # A calibrated 80% interval implies a dedicated model. Baseline
            # (no-model, forced-persistence) cells must not show one — otherwise
            # the "no dedicated model" footnote contradicts a range on the same
            # cell. Only real modeled series (EB-1/2/3 x China/India) carry a CI.
            ci_low=None if baseline else row.confidence_low,
            ci_high=None if baseline else row.confidence_high,
        )
    # Null prediction: model_name distinguishes Unavailable from Current/no-backlog.
    if (row.model_name or "") == "unavailable":
        reset = (row.expert_predictions or {}).get("october_reset") or {}
        bound = floor_for_target(
            _parse_iso(reset.get("floor")), reset.get("reset_year"), target
        )
        if bound is not None:
            # State published a floor for the reset and this page's month is at
            # or after it, so the forecast is that bound rather than
            # "Unavailable" — the cell used to say Unavailable while the same
            # page's explainer said a date returns on October 1, a contradiction
            # in two places a reader sees together.
            return _Forecast(
                display=f"At least {_fmt(bound)}",
                predicted_date=None,
                lower_bound=bound,
                movement=None,
                movement_type="na",
                is_baseline=baseline,
                reset_year=reset.get("reset_year"),
                reset_explainer_html=_explainer_html(row.explanation_markdown),
            )
        return _Forecast(
            display="Unavailable", predicted_date=None, movement=None, movement_type="na",
            is_unavailable=True, is_baseline=baseline,
            reset_year=reset.get("reset_year"),
            reset_explainer_html=_explainer_html(row.explanation_markdown),
        )
    return _Forecast(display="Current", predicted_date=None, movement=None, movement_type="na", is_baseline=baseline)


def _load_current_actuals(bulletin: Bulletin) -> dict[tuple[str, int, str], VisaCutoffDate]:
    """Latest actual cutoffs, keyed by SERIES KEY so the grid can look them up.

    Most rows are already stored under their series key. EB-5 is not: the
    bulletin prints the sub-category in the heading, so that row is stored under
    both the heading it carries and the series key that heading belongs to.
    Without this the lookup missed and every EB-5 cell rendered with no baseline
    to compare against.
    """
    # Ascending label order so that in May 2022 — the one month DOS split
    # Unreserved across two headings — the higher heading wins the series key,
    # matching resolve_cutoff_label's own `-visa_class` tiebreak.
    rows = sorted(
        VisaCutoffDate.objects.filter(bulletin=bulletin), key=lambda r: r.visa_class
    )
    actuals = {}
    for r in rows:
        for name in (r.visa_class, series_key_for_label(r.visa_class)):
            if name is not None:
                actuals[(name, r.country, r.action_type)] = r
    return actuals


def _load_stored_forecast(target: date) -> tuple[dict[tuple[str, int, str], PredictedCutoff], date | None]:
    """Stored predictions for target month, keyed by series. Latest prediction wins.

    Returns (by_key, knowledge_date). Ascending prediction_date so the newest
    overwrites earlier/longer-horizon rows (mirrors get_all_predictions_for_month).
    """
    rows = (
        PredictedCutoff.objects.filter(bulletin__target_bulletin_month=target)
        .select_related("bulletin")
        .order_by("bulletin__prediction_date")
    )
    by_key: dict[tuple[str, int, str], PredictedCutoff] = {}
    knowledge_date: date | None = None
    for r in rows:
        by_key[(r.visa_class, r.country, r.action_type)] = r
        knowledge_date = r.bulletin.prediction_date
    return by_key, knowledge_date


def _build_grid(
    class_map: dict[str, str],
    stored: dict[tuple[str, int, str], PredictedCutoff],
    actuals: dict[tuple[str, int, str], VisaCutoffDate],
    target: date,
) -> list[dict]:
    """One row per visa class; Final Action forecast cells in _COUNTRIES order."""
    rows = []
    for vc, short in class_map.items():
        cells = [
            _forecast_from_row(
                stored.get((vc, c.value, _FINAL)), actuals.get((vc, c.value, _FINAL)), vc, c.value,
                target=target,
            )
            for c in _COUNTRIES
        ]
        rows.append({"label": short, "cells": cells})
    return rows


def _headline_cards(
    stored: dict[tuple[str, int, str], PredictedCutoff],
    actuals: dict[tuple[str, int, str], VisaCutoffDate],
    target: date,
) -> list[dict]:
    cards = []
    for vc, country in _HEADLINE_SERIES:
        fa = _forecast_from_row(
            stored.get((vc, country.value, _FINAL)), actuals.get((vc, country.value, _FINAL)), vc, country.value,
            target=target,
        )
        filing = _forecast_from_row(
            stored.get((vc, country.value, _FILING)), actuals.get((vc, country.value, _FILING)), vc, country.value,
            target=target,
        )
        cards.append(
            {
                "label": f"{_EB_CLASSES[vc]} {Country(country.value).label.split(' (')[0]}",
                "final": fa,
                "filing": filing,
                # Where these two series are rendered, for the return banner: it
                # announces only a change the reader cannot see, and this card is
                # what it would otherwise be announcing on top of.
                "retention_keys": " ".join(
                    retention_key("employment_based", country.value, vc, action)
                    for action in (_FINAL, _FILING)
                ),
            }
        )
    return cards


def _reset_notes(
    eb_grid: list[dict], cards: list[dict]
) -> list:
    """The stored reset explainer for every EB series carrying one, deduped.

    Gated on the four headline cards, this reached EB-2/EB-3 China and India and
    nothing else — so a series like EB-5 India went Unavailable with its honest
    paragraph ("where it resets to is uncertain … treat any specific October date
    as a rough guess") written, stored, and rendered nowhere. The grid cell it did
    reach says only "Unavailable", which is the state, not the caveat.

    Each explainer names its own series in its first words, so the prose is its own
    label and identical text from the card and the grid is one note.
    """
    notes = []
    for fc in [c["final"] for c in cards] + [
        cell for row in eb_grid for cell in row["cells"]
    ]:
        if fc.reset_explainer_html and fc.reset_year and fc.reset_explainer_html not in notes:
            notes.append(fc.reset_explainer_html)
    return notes


def _retention_status(fc: _Forecast) -> str:
    if fc.is_unavailable:
        return STATUS_UNAVAILABLE
    # A bound is a date as far as a returning visitor is concerned: the banner
    # they want is "it no longer says Unavailable", and the value they compare
    # on next visit is the bound itself.
    if fc.predicted_date is not None or fc.lower_bound is not None:
        return STATUS_DATE
    return STATUS_CURRENT


def _retention_records(
    stored: dict[tuple[str, int, str], PredictedCutoff],
    actuals: dict[tuple[str, int, str], VisaCutoffDate],
    target: date,
) -> list[dict]:
    """localStorage-comparable records for the headline oversubscribed series
    (Final Action + Filing) — the dates visitors return to check."""
    records = []
    for vc, country in _HEADLINE_SERIES:
        for action in (_FINAL, _FILING):
            fc = _forecast_from_row(
                stored.get((vc, country.value, action)),
                actuals.get((vc, country.value, action)),
                vc,
                country.value,
                target=target,
            )
            if fc.display == "—":
                continue  # no forecast for this series — nothing to remember
            records.append(
                make_record(
                    "employment_based",
                    country.value,
                    vc,
                    action,
                    status=_retention_status(fc),
                    predicted_date=fc.predicted_date or fc.lower_bound,
                )
            )
    return records


_METHODOLOGY_URL = "/analysis/how-my-prediction-model-works/"
_ARCHIVE_URL = "/predictions/"
_FILING_EXPLAINER_URL = "/analysis/uscis-visa-bulletin-filing-dates-explained/"
_NEXT_BULLETIN_URL = "/when-is-the-next-visa-bulletin/"
_EB2_INDIA_URL = "/priority-date/eb2/india/"
# The phrase both EB-2 India answers open on and both link — one string, so the
# plain FAQPage text and the linked visible answer cannot drift apart.
_EB2_SUBJECT = "the EB-2 India Final Action Date"


def _faq(month_label: str, cards: list[dict], release_days: str | None) -> list[dict]:
    """FAQ items. `a` is plain text (FAQPage JSON-LD); `a_html` adds inline links
    for the visible page."""
    india_eb2 = next((c for c in cards if c["label"] == "EB-2 India"), None)
    release_a = (
        f"The U.S. Department of State publishes the {month_label} Visa Bulletin "
        f"during the preceding month and does not announce the day in advance. "
        + (
            f"Recent bulletins came out {release_days} of the preceding month. "
            if release_days
            else ""
        )
        + "This page shows our model's forecast until the official numbers are published."
    )
    faq = [
        {
            "q": f"When does the {month_label} Visa Bulletin come out?",
            "a": release_a,
            "a_html": release_a.replace(
                release_days or "does not announce the day in advance",
                f'<a href="{_NEXT_BULLETIN_URL}">'
                f'{release_days or "does not announce the day in advance"}</a>',
            ),
        },
    ]
    eb2_fa = india_eb2["final"] if india_eb2 else None
    if eb2_fa is not None and eb2_fa.lower_bound is not None and eb2_fa.reset_year:
        # The category is Unavailable, so there is no model point to quote — but
        # there IS a number, and it is State's own. Answering with the bound is
        # the difference between this page saying "Unavailable" to the largest
        # organic audience it gets all year and saying what State said.
        bound_a = (
            f"{_sentence_case(_EB2_SUBJECT)} is Unavailable — the category reached "
            f"its fiscal-year annual limit — and a cutoff returns on October 1, "
            f"{eb2_fa.reset_year}, when the new fiscal year's visa numbers become "
            f"available. The State Department has said it expects the date to "
            f"advance to at least {_fmt(eb2_fa.lower_bound)}, which is the figure "
            f"shown above: a floor State published, not a model forecast. State "
            f"ties it to demand and to the new year's limits, so the date can "
            f"land below it."
        )
        faq.append(
            {
                "q": f"Will EB-2 India advance in the {month_label} Visa Bulletin?",
                "a": bound_a,
                "a_html": bound_a.replace(
                    _sentence_case(_EB2_SUBJECT),
                    f'<a href="{_EB2_INDIA_URL}">{_sentence_case(_EB2_SUBJECT)}</a>',
                ),
            }
        )
    elif eb2_fa is not None and eb2_fa.predicted_date is not None:
        eb2_a = (
            f"Our model forecasts {_EB2_SUBJECT} for the "
            f"{month_label} bulletin at {india_eb2['final'].display}"
            + (
                f" ({india_eb2['final'].movement} vs the current bulletin)."
                if india_eb2["final"].movement
                else "."
            )
            + " Oversubscribed categories move slowly and can retrogress; treat "
            "this as a data-driven projection, not a guarantee."
        )
        faq.append(
            {
                "q": f"Will EB-2 India advance in the {month_label} Visa Bulletin?",
                "a": eb2_a,
                "a_html": eb2_a.replace(
                    _EB2_SUBJECT,
                    f'the <a href="{_EB2_INDIA_URL}">'
                    f'{_EB2_SUBJECT.removeprefix("the ")}</a>',
                ),
            }
        )
    accuracy_a = (
        "The model is backtested against every published bulletin since 2016. "
        "Accuracy varies by category — stable, advancing series are the most "
        "predictable, while demand- and policy-driven movements (and "
        "retrogressions) are inherently hard to call. See the methodology and "
        "the historical accuracy archive for the track record."
    )
    filing_a = (
        "Final Action Dates govern when USCIS or the consulate can approve the "
        "green card. Dates for Filing govern when you may submit the application "
        "(Form I-485 / DS-260), and are usually ahead of Final Action Dates."
    )
    faq.extend(
        [
            {
                "q": "How accurate are these Visa Bulletin predictions?",
                "a": accuracy_a,
                "a_html": accuracy_a.replace(
                    "the methodology", f'the <a href="{_METHODOLOGY_URL}">methodology</a>'
                ).replace(
                    "the historical accuracy archive",
                    f'the <a href="{_ARCHIVE_URL}">historical accuracy archive</a>',
                ),
            },
            {
                "q": "What is the difference between Final Action Dates and Dates for Filing?",
                "a": filing_a,
                "a_html": filing_a.replace(
                    "Dates for Filing govern",
                    f'<a href="{_FILING_EXPLAINER_URL}">Dates for Filing</a> govern',
                ),
            },
        ]
    )
    return faq


def upcoming_forecast_month() -> date | None:
    """The month the forecast page targets: latest published bulletin month + 1.

    Single source of truth for both the sitemap emitter and inbound links so the
    URL rolls forward automatically when a new bulletin lands.
    """
    from dateutil.relativedelta import relativedelta

    latest = (
        Bulletin.objects.order_by("-publication_date")
        .values_list("publication_date", flat=True)
        .first()
    )
    if latest is None:
        return None
    return latest.replace(day=1) + relativedelta(months=1)


def prediction_month_forecast_view(request, slug: str) -> HttpResponse:
    """Dispatch the monthname slug across its whole lifecycle at ONE stable URL.

    Before the bulletin drops the slug renders the evergreen forecast; once the
    actual bulletin publishes the SAME slug renders the accuracy archive in
    place. The keyword-rich slug is canonical in both phases and NEVER 301s — so
    the Reddit-seeded, ranking-established forecast URL keeps its equity exactly
    when "visa bulletin <month> <year>" intent spikes at the drop.

    The published-archive branch delegates to ``prediction_detail`` so its
    historical-only caching applies (the latest, still-mutating month is served
    fresh; older months are cached) and its canonical resolves to this slug. The
    forecast branch keeps its own page cache (``_forecast_page``).
    """
    target = _parse_slug(slug)
    if target is None:
        raise Http404("Unknown forecast month")

    if Bulletin.objects.filter(publication_date=target).exists():
        from webapp.views.prediction_views import prediction_detail

        return prediction_detail(
            request,
            year=target.year,
            month=target.month,
            category="employment_based",
            _render_at_slug=True,
        )
    return _forecast_page(request, slug, target)


@cache_page_skip_bots(settings.CACHE_TIMEOUT)
def _forecast_page(request, slug: str, target: date) -> HttpResponse:
    """Render the evergreen forecast landing page for one upcoming bulletin month."""
    latest = Bulletin.objects.order_by("-publication_date").first()
    if latest is None:
        raise Http404("No bulletins available")

    stored, knowledge_date = _load_stored_forecast(target)
    if not stored:
        # No stored forecast for this future month — never invoke the live solver
        # here, and never ship a thin page. Only the upcoming month is published.
        raise Http404(f"No forecast available for {target.strftime('%B %Y')}")

    actuals = _load_current_actuals(latest)
    month_label = target.strftime("%B %Y")
    current_label = latest.publication_date.strftime("%B %Y")

    fs_class_map = {f.value: f.label.split(":")[0] for f in FamilyPreference}
    country_headers = [Country(c.value).label.split(" (")[0] for c in _COUNTRIES]
    cards = _headline_cards(stored, actuals, target)
    eb_grid = _build_grid(_EB_CLASSES, stored, actuals, target)
    fs_grid = _build_grid(fs_class_map, stored, actuals, target)
    faq = _faq(month_label, cards, release_days_phrase(get_release_schedule()))

    canonical_url = request.build_absolute_uri(request.path)
    page_title = f"{month_label} Visa Bulletin Predictions — Forecast"
    page_heading = f"{month_label} Visa Bulletin Predictions"
    page_description = (
        f"Our model's forecast for the {month_label} U.S. Visa Bulletin: predicted "
        f"EB-1/2/3 and family-sponsored Final Action & Filing dates for India, China, "
        f"Mexico, the Philippines, and all other countries."
    )

    structured_data = json.dumps(
        {
            "@context": "https://schema.org",
            "@type": "FAQPage",
            "mainEntity": [
                {"@type": "Question", "name": i["q"], "acceptedAnswer": {"@type": "Answer", "text": i["a"]}}
                for i in faq
            ],
        }
    )

    context = {
        "page_title": page_title,
        "page_heading": page_heading,
        "page_description": page_description,
        "canonical_url": canonical_url,
        "og_url": canonical_url,
        "structured_data": structured_data,
        "month_label": month_label,
        "current_label": current_label,
        "knowledge_date": knowledge_date,
        "cards": cards,
        "eb_grid": eb_grid,
        "fs_grid": fs_grid,
        "country_headers": country_headers,
        "faq": faq,
        "reset_notes": _reset_notes(eb_grid, cards),
        "retention_records": _retention_records(stored, actuals, target),
    }
    return render(request, "webapp/prediction_month_forecast.html", context)

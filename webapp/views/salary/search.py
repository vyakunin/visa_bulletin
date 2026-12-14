"""Salary and worksite search views."""

import hashlib
from datetime import date as _date
from typing import NamedTuple

from django.conf import settings
from django.core.cache import cache
from django.http import HttpResponse
from django.shortcuts import render
from django.urls import reverse

from django_config.cache_utils import cache_page_skip_bots
from lib.business.salary.common_chart_builder import (
    build_filing_volume_chart,
    build_geographic_chart,
    build_geographic_median_chart,
    build_salary_trend_chart,
)
from lib.business.salary.common_stats import (
    distinct_filing_years,
    distinct_fiscal_years,
)
from lib.business.salary.employer_stats import is_indexable_employer_profile
from lib.business.salary.market_overview import (
    get_market_overview_stats,
    get_salary_database_summary,
    get_salary_explore_links,
    get_salary_landing_employer_pages,
)
from lib.utils.filter_utils import (
    apply_filing_year_filter,
    apply_fiscal_year_filter,
    apply_text_search_filter,
    apply_visa_program_filter,
    estimated_table_rows,
    fenced_aggregate,
    fenced_page_ids,
    is_trigram_search,
    parallel_aggregate,
    parallel_page_ids,
    walked_page_ids,
)
from lib.utils.location_utils import US_STATES
from lib.utils.pagination import (
    MAX_PAGE,
    build_pagination_query_string,
    calculate_pagination_info,
)
from models.salary import Employer, EmployerCluster, SalaryRecord, WorksiteRecord
from webapp.forms import SalarySearchForm, WorksiteSearchForm
from webapp.views.ads_test import SALARY_SEARCH_ARM
from webapp.views.seo.jsonld import build_dataset_jsonld, embed_jsonld

_NO_STATS = {"avg_salary": None, "min_salary": None, "max_salary": None}
_SALARY_ORDER = ("-wage_annual", "-fiscal_year")

# A free-text keyword search (?q=<text>) is an unbounded URL space — every
# distinct query is a new page. We noindex those so Google doesn't burn crawl
# budget on infinite low-value permutations, but keep `follow` so link equity
# still flows to the canonical employer/job-title/state slug pages linked in
# the results. Bare /salaries/, slug pages, and curated filter combos (employer
# / state / program, no q) stay indexable.
_NOINDEX_FOLLOW = "noindex, follow"

_PAGE_CAP_GONE_BODY = (
    "This page is beyond the listing depth cap (page=100). "
    "Use the filters at /salaries/ or /worksites/ to narrow your search."
)

# Kept ≤60 chars so it doesn't truncate in SERP; "Salary Database" is
# front-loaded — it's the dominant query ("h1b salary database", etc.).
_STATIC_PAGE_TITLE = "H-1B & PERM Salary Database — 10M+ Real DOL Filings"
_STATIC_PAGE_DESCRIPTION = (
    "Look up real H-1B and PERM wages from official DOL filings — by company, "
    "job title, and city. Compare offers, negotiate, or research filing "
    "trends. Free."
)
_STATIC_PAGE_HEADING = "H-1B & Green Card Salary Database"
# SERP meta-description cap — Google currently truncates at ~155–160 chars.
_DESCRIPTION_MAX_CHARS = 165


class _SalarySEO(NamedTuple):
    """SEO/SERP fields for the salary search page, dynamic on active filters.

    page_intro is None when the page should render no intro paragraph
    (currently only on the bare /salaries/ landing). structured_data is a
    JSON-LD string (pre-escaped for <script> context) or None.
    """

    page_title: str
    page_description: str
    page_heading: str
    page_intro: str | None
    structured_data: str | None


def _program_label(program_filter: str) -> str:
    """Human-readable program label for SEO copy ('h1b' → 'H-1B')."""
    return {
        "h1b": "H-1B",
        "perm": "Green Card (PERM)",
    }.get(program_filter, "H-1B & PERM")


def _format_money(amount) -> str | None:
    """Format a numeric salary as $123,456, or None if unset/non-numeric."""
    if amount is None:
        return None
    try:
        return f"${float(amount):,.0f}"
    except (TypeError, ValueError):
        return None


def _build_dataset_jsonld(
    *,
    employer_name: str,
    canonical_url: str,
    total_results: int,
    avg_salary,
    min_salary,
    max_salary,
) -> str:
    """schema.org Dataset payload for an employer-scoped salary page."""
    avg_str = _format_money(avg_salary)
    min_str = _format_money(min_salary)
    max_str = _format_money(max_salary)
    avg_clause = f" Average {avg_str}." if avg_str else ""
    range_clause = (
        f" Range {min_str}–{max_str}." if (min_str and max_str) else ""
    )
    payload = {
        "@context": "https://schema.org",
        "@type": "Dataset",
        "name": f"{employer_name} H-1B & PERM Salary Records",
        "description": (
            f"{total_results:,} H-1B and PERM salary records at "
            f"{employer_name}, filed with the U.S. Department of Labor."
            f"{avg_clause}{range_clause}"
        ),
        "url": canonical_url,
        "keywords": (
            f"H-1B salary, PERM salary, green card salary, "
            f"{employer_name}, visa sponsorship"
        ),
        "creator": {
            "@type": "Organization",
            "name": "U.S. Department of Labor",
            "url": "https://www.dol.gov",
        },
        "publisher": {
            "@type": "Organization",
            "name": "U.S. Immigration Data",
            "url": "https://visa-bulletin.us",
        },
        "isAccessibleForFree": True,
        "license": "https://www.usa.gov/government-works",
        "dateModified": _date.today().isoformat(),
    }
    return embed_jsonld(payload)


def _scope_clause(
    *,
    employer_label: str,
    query_label: str,
    state_label: str,
    fiscal_year_filter,
    filing_year_filter,
) -> str:
    """Compose the scope half of the meta description ('at X for "y" in CA')."""
    bits: list[str] = []
    if employer_label:
        bits.append(f"at {employer_label}")
    if query_label:
        bits.append(f'for "{query_label}"')
    if state_label:
        bits.append(f"in {state_label}")
    if fiscal_year_filter:
        bits.append(f"in fiscal year {fiscal_year_filter}")
    elif filing_year_filter:
        bits.append(f"filed in {filing_year_filter}")
    return " ".join(bits)


def _build_dynamic_title(
    *,
    employer_label: str,
    query_label: str,
    state_label: str,
    program_filter: str,
    fiscal_year_filter,
    filing_year_filter,
) -> str:
    """Pick a SERP-friendly title shape from the active filter combination."""
    if employer_label and query_label:
        return f"{query_label} at {employer_label} — H-1B & PERM Salaries"
    if employer_label:
        return f"{employer_label} — H-1B & PERM Salary Records"
    if query_label and state_label:
        return f"{query_label} Salaries in {state_label} — H-1B & PERM"
    if state_label:
        return f"{state_label} H-1B & PERM Salary Data"
    if query_label:
        return f"{query_label} Salaries — H-1B & PERM Database"
    if fiscal_year_filter:
        return f"FY{fiscal_year_filter} H-1B & PERM Salary Data"
    if filing_year_filter:
        return f"{filing_year_filter} H-1B & PERM Salary Filings"
    if program_filter:
        return f"{_program_label(program_filter)} Salary Data | U.S. Immigration Data"
    return _STATIC_PAGE_TITLE


def _build_dynamic_heading(
    *,
    employer_label: str,
    query_label: str,
    state_label: str,
) -> str:
    """Pick an H1 heading that mirrors the title but reads as a page header."""
    if employer_label and query_label:
        return f"{query_label} salaries at {employer_label}"
    if employer_label:
        return f"{employer_label} salary records"
    if query_label and state_label:
        return f"{query_label} salaries in {state_label}"
    if state_label:
        return f"{state_label} H-1B & PERM salaries"
    if query_label:
        return f"{query_label} salaries"
    return "Search results"


def _build_salary_seo(
    *,
    has_filters: bool,
    query: str,
    employer_filter: str,
    matched_cluster,
    state_filter: str,
    program_filter: str,
    fiscal_year_filter,
    filing_year_filter,
    total_results: int,
    avg_salary,
    min_salary,
    max_salary,
    canonical_url: str,
    page_url: str,
    state_name_map: dict[str, str],
) -> _SalarySEO:
    """Compute dynamic SEO fields so the SERP snippet and landed page both
    echo the searcher's exact query when filters are active. Bare /salaries/
    keeps the static copy so the high-impression landing page is unchanged.
    """
    if not has_filters:
        # Corpus-level Dataset on the bare landing — this is the page that
        # ranks for "h1b salary database" / "perm salary database" / "green
        # card salary database", so it carries a Dataset describing the whole
        # 10M+ DOL salary corpus (eligible for a Dataset rich result).
        return _SalarySEO(
            page_title=_STATIC_PAGE_TITLE,
            page_description=_STATIC_PAGE_DESCRIPTION,
            page_heading=_STATIC_PAGE_HEADING,
            page_intro=None,
            structured_data=build_dataset_jsonld(
                name="H-1B & PERM (Green Card) Salary Database — U.S. DOL Filings",
                description=(
                    "10M+ H-1B and PERM (green card) salary records from "
                    "official U.S. Department of Labor disclosure data, "
                    "searchable by employer, job title, and state. Includes "
                    "prevailing wages and offered wages."
                ),
                url=canonical_url,
                keywords=(
                    "H-1B salary database, PERM salary database, green card "
                    "salary, prevailing wage, DOL disclosure data, "
                    "H-1B visa salary"
                ),
            ),
        )

    employer_label = (
        matched_cluster.canonical_name
        if matched_cluster is not None
        else employer_filter.strip()
    )
    query_label = query.strip()
    state_label = state_name_map.get(state_filter.upper(), "") if state_filter else ""
    program_label = _program_label(program_filter)

    page_title = _build_dynamic_title(
        employer_label=employer_label,
        query_label=query_label,
        state_label=state_label,
        program_filter=program_filter,
        fiscal_year_filter=fiscal_year_filter,
        filing_year_filter=filing_year_filter,
    )
    page_heading = _build_dynamic_heading(
        employer_label=employer_label,
        query_label=query_label,
        state_label=state_label,
    )
    scope = _scope_clause(
        employer_label=employer_label,
        query_label=query_label,
        state_label=state_label,
        fiscal_year_filter=fiscal_year_filter,
        filing_year_filter=filing_year_filter,
    )
    count_label = f"{total_results:,}" if total_results else "No"
    avg_str = _format_money(avg_salary)
    min_str = _format_money(min_salary)
    max_str = _format_money(max_salary)

    base_clause = (
        f"{count_label} {program_label} salary records {scope}".rstrip()
    )
    avg_clause = f" Average {avg_str}." if avg_str else ""
    range_clause = (
        f" Range {min_str}–{max_str}." if (min_str and max_str) else ""
    )
    source_clause = " From official U.S. Department of Labor disclosure data."

    page_description = (
        f"{base_clause}.{avg_clause}{range_clause}{source_clause}"
    )
    if len(page_description) > _DESCRIPTION_MAX_CHARS:
        # Drop the source clause first; keep the data-bearing parts.
        page_description = (
            f"{base_clause}.{avg_clause}{range_clause}".strip()
        )

    page_intro = (
        f"{count_label} {program_label} records {scope}, sourced from "
        f"U.S. Department of Labor disclosures."
    ).strip()

    # Dataset JSON-LD only fires when an employer scope is present — that's
    # the page Google may surface as a structured "Dataset" rich result.
    structured_data = None
    if employer_label:
        structured_data = _build_dataset_jsonld(
            employer_name=employer_label,
            canonical_url=page_url,
            total_results=total_results,
            avg_salary=avg_salary,
            min_salary=min_salary,
            max_salary=max_salary,
        )

    return _SalarySEO(
        page_title=page_title,
        page_description=page_description,
        page_heading=page_heading,
        page_intro=page_intro,
        structured_data=structured_data,
    )


def _long_date(day) -> str:
    """'June 30, 2026' for a date."""
    return f"{day:%B} {day.day}, {day.year}"


def _landing_faq(summary: dict, market_stats: dict, employer_pages: list[dict]) -> list[dict]:
    """Question/answer pairs for the bare landing, every figure read from the data.

    Rendered on the page and as FAQPage JSON-LD, so the two never disagree.
    """
    span = f"fiscal years {summary['first_fiscal_year']}–{summary['last_fiscal_year']}"
    faq = [
        {
            "q": "What is in this H-1B salary database?",
            "a": (
                f"{summary['total_records']:,} salary records from U.S. Department of "
                f"Labor disclosure files, {span}: {summary['lca_records']:,} H-1B labor "
                f"condition applications (including H-1B1 and E-3) and "
                f"{summary['perm_records']:,} PERM green card labor certifications, "
                f"filed by {summary['employer_count']:,} employers. Each record lists "
                "the employer, job title, worksite city and state, and the annual wage "
                "offered."
            ),
        },
    ]
    example = employer_pages[0]["canonical_name"] if employer_pages else None
    faq.append({
        "q": "How do I look up a company's H-1B salaries?",
        "a": (
            "Type the company into the Employer box above and pick it from the "
            "suggestions to list every filing it made, highest wage first. Add a job "
            "title or state to narrow the list. Each employer also has its own page "
            "with its median salary, top job titles and filing history"
            + (f" — for example {example}." if example else ".")
        ),
    })
    pct = market_stats.get("salary_percentiles") or {}
    filings = (market_stats.get("basic") or {}).get("total_filings") or 0
    if pct.get("p50") and filings:
        spread = (
            f" One in ten filings offered under ${pct['p10']:,.0f} and one in ten over "
            f"${pct['p90']:,.0f}."
            if pct.get("p10") and pct.get("p90")
            else ""
        )
        faq.append({
            "q": "What is the median H-1B and green card salary?",
            "a": (
                f"${pct['p50']:,.0f} across {filings:,} H-1B and PERM filings since "
                f"fiscal year {market_stats['start_year']}.{spread}"
            ),
        })
    if summary.get("decided_through"):
        faq.append({
            "q": "Where does the data come from, and how current is it?",
            "a": (
                "The Department of Labor's Office of Foreign Labor Certification "
                "publishes every H-1B labor condition application and PERM labor "
                "certification it decides, in quarterly disclosure files. The newest "
                f"decision in this database is dated {_long_date(summary['decided_through'])}."
            ),
        })
    faq.append({
        "q": "Do these salaries include bonuses or stock?",
        "a": (
            "No. The wage is the base salary the employer stated on the filing. Stock "
            "grants, signing bonuses and variable pay are not part of it."
        ),
    })
    return faq


def _faq_jsonld(faq: list[dict]) -> str:
    """FAQPage JSON-LD for question/answer pairs, safe for a <script> tag."""
    return embed_jsonld({
        "@context": "https://schema.org",
        "@type": "FAQPage",
        "mainEntity": [
            {
                "@type": "Question",
                "name": item["q"],
                "acceptedAnswer": {"@type": "Answer", "text": item["a"]},
            }
            for item in faq
        ],
    })


_CLUSTER_GATE_FIELDS = (
    "id",
    "slug",
    "canonical_name",
    "total_lca_count",
    "total_perm_count",
)


def _cluster_named(employer_name: str):
    """The one cluster an `?employer=` value names exactly, or None.

    The two link producers pass a cluster's canonical_name (employer profile)
    or a filing's raw employer_name (result rows), so both are tried, by
    indexed equality. A name shared by several clusters names none of them.
    """
    name = employer_name.strip()
    if not name:
        return None
    by_canonical = list(
        EmployerCluster.objects.filter(canonical_name=name).only(*_CLUSTER_GATE_FIELDS)[:2]
    )
    if len(by_canonical) == 1:
        return by_canonical[0]
    cluster_ids = list(
        Employer.objects.filter(name=name, canonical_cluster__isnull=False)
        .values_list("canonical_cluster_id", flat=True)
        .distinct()[:2]
    )
    if len(cluster_ids) != 1:
        return None
    return EmployerCluster.objects.filter(id=cluster_ids[0]).only(*_CLUSTER_GATE_FIELDS).first()


def _employer_profile_canonical(request, *, matched_cluster, employer_filter: str) -> str | None:
    """Absolute `/employer/<slug>/` URL for an employer-only facet, or None.

    None unless the employer resolves to exactly one cluster whose profile
    is indexable: a canonical pointing at a noindexed page can carry the
    noindex back onto this one.
    """
    cluster = matched_cluster if matched_cluster is not None else _cluster_named(employer_filter)
    if cluster is None or not is_indexable_employer_profile(cluster):
        return None
    return request.build_absolute_uri(
        reverse("employer_profile", kwargs={"slug": cluster.slug})
    )


# Cap on how many cluster ids we resolve from a free-text employer search
# before handing them to the salary_record filter. With the trigram GIN, a
# typical multi-character substring matches 100–500 clusters; bots typing
# very short strings (`%A%`, `%I%`) can trigger tens of thousands of matches
# and the resulting `IN (...)` clause becomes the bottleneck instead of the
# downstream join. 2000 is well above any meaningful real search but keeps
# the planner's job bounded.
_MAX_CLUSTER_IDS = 2000


def _count_stats_cache_key(cache_scope: str, filter_parts: list[str]) -> str:
    """Cache key for a filter combination's (count, stats) aggregate."""
    fingerprint = hashlib.md5("|".join(filter_parts).encode()).hexdigest()
    return f"{cache_scope}.{fingerprint}"


def _cached_count_and_stats(records, cache_scope: str, filter_parts: list[str]):
    """Cache (count, stats) for a filtered queryset.

    Combined into a single .aggregate() so it's one DB roundtrip instead of
    two (count + avg/min/max with the same WHERE clause). Cached under a
    fingerprint of the filter parts so identical searches don't re-aggregate.
    """
    key = _count_stats_cache_key(cache_scope, filter_parts)
    cached = cache.get(key)
    if cached is not None:
        return cached["count"], cached["stats"]
    # Aggregate behind an OFFSET-0 fence (see fenced_aggregate). A plain
    # .aggregate() over a trigram + employer-FK + state filter compiles to a
    # Nested Loop Semi Join that re-scans the whole trigram match set and times
    # out (>120s → 504) for combos like q=Financial Analyst + Goldman + NY.
    agg = fenced_aggregate(records, "wage_annual")
    count = agg.count
    stats = {
        "avg_salary": agg.avg,
        "min_salary": agg.min,
        "max_salary": agg.max,
    }
    cache.set(key, {"count": count, "stats": stats})
    return count, stats


def _get_cached_fiscal_years() -> list[int]:
    """
    Get available fiscal years with caching.

    Fiscal years change infrequently (monthly), so we cache for 24 hours.
    Cache key invalidates when new data is imported.
    """
    cache_key = "salary_fiscal_years"
    fiscal_years = cache.get(cache_key)

    if fiscal_years is None:
        fiscal_years = distinct_fiscal_years()
        cache.set(cache_key, fiscal_years)

    return fiscal_years


def _get_cached_filing_years() -> list[int]:
    """
    Get available filing years (from case_submitted) with caching.
    """
    cache_key = "salary_filing_years"
    filing_years = cache.get(cache_key)

    if filing_years is None:
        filing_years = distinct_filing_years()
        cache.set(cache_key, filing_years)

    return filing_years


# Note: @cache_page automatically varies by query parameters, so different searches have different cache keys
# Cache is cleared when server restarts or via: bazel run //scripts:clear_cache
@cache_page_skip_bots(settings.CACHE_TIMEOUT)
def salary_search_view(request):
    """
    Search H-1B and PERM salary data from DOL disclosure files.

    Query params:
        q: Job title / keyword search
        employer: Employer name filter
        state: Worksite state filter (2-letter code)
        program: Visa program filter (h1b, perm)
        year: Fiscal year filter
        page: Page number for pagination
    """
    # Get available fiscal years (cached) - needed for form choices
    fiscal_years = _get_cached_fiscal_years()
    filing_years = _get_cached_filing_years()

    # Initialize form with dynamic fiscal year choices
    form = SalarySearchForm(request.GET)
    form.fields["year"].choices = [("", "All Years")] + [
        (str(y), str(y)) for y in fiscal_years
    ]
    form.fields["filing_year"].choices = [("", "All Years")] + [
        (str(y), str(y)) for y in filing_years
    ]

    per_page = 50

    # Extract cleaned form data, with fallback to request.GET for robustness
    # This ensures filters work even if form validation fails
    cleaned_data = form.cleaned_data if form.is_valid() else {}
    query = cleaned_data.get("q") or request.GET.get("q", "") or ""
    employer_filter = (
        cleaned_data.get("employer") or request.GET.get("employer", "") or ""
    )
    employer_slug_filter = (
        cleaned_data.get("employer_slug")
        or request.GET.get("employer_slug", "")
        or ""
    ).strip()
    state_filter = cleaned_data.get("state") or request.GET.get("state", "") or ""
    program_filter = cleaned_data.get("program") or request.GET.get("program", "") or ""
    # 'year' parameter now refers to fiscal year (unchanged)
    fiscal_year_filter = cleaned_data.get("year") or request.GET.get("year") or None
    filing_year_filter = (
        cleaned_data.get("filing_year") or request.GET.get("filing_year") or None
    )
    try:
        page = cleaned_data.get("page") or int(request.GET.get("page", 1))
    except (ValueError, TypeError):
        page = 1

    if page > MAX_PAGE:
        return HttpResponse(_PAGE_CAP_GONE_BODY, status=410, content_type="text/plain")

    # Resolve the employer slug to a real cluster up front. If the slug doesn't
    # match anything (stale link, edited URL), drop it and fall back to the
    # text path so the user still gets results.
    matched_cluster = None
    if employer_slug_filter:
        matched_cluster = (
            EmployerCluster.objects.filter(slug=employer_slug_filter)
            .only(
                "id",
                "slug",
                "canonical_name",
                "search_record_count",
                "search_avg_salary",
                "search_min_salary",
                "search_max_salary",
            )
            .first()
        )
        if matched_cluster is None:
            employer_slug_filter = ""

    # Build params dict for compatibility with existing code
    params = {
        "query": query,
        "employer_filter": employer_filter,
        "employer_slug_filter": employer_slug_filter,
        "state_filter": state_filter,
        "program_filter": program_filter,
        "year_filter": str(fiscal_year_filter) if fiscal_year_filter else "",
        "filing_year_filter": str(filing_year_filter) if filing_year_filter else "",
        "page": page,
    }

    # Check if any data exists (cache this check)
    cache_key_no_data = "salary_has_data"
    no_data_yet = cache.get(cache_key_no_data)
    if no_data_yet is None:
        no_data_yet = SalaryRecord.objects.count() == 0
        cache.set(cache_key_no_data, no_data_yet)

    # Build and apply filters FIRST (before expensive exclude)
    # This reduces the dataset size before the expensive exclude operation
    # A query too short for the trigram index filters nothing (apply_text_search_filter),
    # so it must not turn the request into a match-set aggregate over the whole table.
    has_filters = any(
        [
            is_trigram_search(query),
            employer_filter,
            employer_slug_filter,
            state_filter,
            program_filter,
            fiscal_year_filter,
            filing_year_filter,
        ]
    )
    records = SalaryRecord.objects.all()

    # Apply filters using generic utilities
    records = apply_text_search_filter(records, query, ["job_title", "soc_title"])
    if matched_cluster is not None:
        # Fast path: user picked a company from autocomplete, so we know the
        # exact cluster id. Filter on the indexed FK + slug (B-tree, ms) rather
        # than dragging every record through the trigram heap-scan that
        # __icontains on canonical_name compiles to.
        records = records.filter(
            employer_id__in=Employer.ids_in_cluster(matched_cluster.id)
        )
    elif employer_filter:
        # Free-text path: user typed a name and submitted without picking a
        # suggestion. Done in two queries so the planner can't trick itself
        # into a "scan wage_annual DESC, filter join" plan that ends up
        # touching half the table for common substrings like "STANDARD" —
        # see docs/PERFORMANCE_IMPROVEMENTS.md §A. The first query hits the
        # trigram index on canonical_name, the second is a plain FK lookup.
        cluster_ids = list(
            EmployerCluster.objects.filter(
                canonical_name__icontains=employer_filter
            ).values_list("id", flat=True)[:_MAX_CLUSTER_IDS]
        )
        if cluster_ids:
            records = records.filter(
                employer_id__in=list(
                    Employer.objects.filter(
                        canonical_cluster_id__in=cluster_ids
                    ).values_list("id", flat=True)
                )
            )
        else:
            records = records.none()
    if state_filter:
        records = records.filter(worksite_state=state_filter)
    records = apply_visa_program_filter(records, program_filter)
    records = apply_fiscal_year_filter(records, fiscal_year_filter)
    records = apply_filing_year_filter(records, filing_year_filter)

    # Exclude worksite records AFTER applying filters (reduces dataset size)
    # Use indexed is_worksite field for fast filtering (much faster than source_file pattern matching)
    records = records.exclude(is_worksite=True)

    # Also exclude records with 'Unknown' employer (safety measure - worksite records should be filtered above,
    # but this catches any edge cases where is_worksite flag isn't set correctly)
    records = records.exclude(employer_name="Unknown")

    # Exclude records without a usable annual salary to avoid null/zero bands in the UI
    records = records.filter(wage_annual__isnull=False, wage_annual__gt=0)

    market_stats = None
    market_chart_data = {}
    state_links = []
    database_summary = None
    employer_pages = []
    landing_faq = []
    if not has_filters and not no_data_yet:
        market_stats = get_market_overview_stats()
        overview = market_stats or {}
        database_summary = get_salary_database_summary()
        employer_pages = get_salary_landing_employer_pages()
        landing_faq = _landing_faq(database_summary, overview, employer_pages)
        geographic_dist = overview.get("geographic_dist", [])
        geographic_dist_by_median = overview.get("geographic_dist_by_median", [])
        yoy_trends = overview.get("yoy_trends", [])

        # Build a name + slug-augmented list of per-state entries so the
        # template can render crawler-readable links (charts above are pixels;
        # crawlers need <a href> text).
        state_name_map = {code: name for code, name in US_STATES}
        for entry in geographic_dist:
            code = (entry.get("worksite_state") or "").upper()
            name = state_name_map.get(code)
            if not name:
                continue
            state_links.append({
                "code": code,
                "slug": code.lower(),
                "name": name,
                "median_salary": entry.get("median_salary"),
                "count": entry.get("count") or 0,
            })

        if geographic_dist:
            market_chart_data["state_filings"] = build_geographic_chart(
                geographic_dist,
                "Filings by State",
            )
        if geographic_dist_by_median:
            market_chart_data["state_median_salary"] = build_geographic_median_chart(
                geographic_dist_by_median,
                "Median Salary by State",
            )
        if yoy_trends:
            filing_volume_chart = build_filing_volume_chart(
                yoy_trends,
                "Filing Volume Over Time",
            )
            if filing_volume_chart:
                market_chart_data["filing_volume"] = filing_volume_chart

            salary_trend_chart = build_salary_trend_chart(
                yoy_trends,
                "Median Salary Trend",
            )
            if salary_trend_chart:
                market_chart_data["salary_trend"] = salary_trend_chart

    # Fast path: when the only filter is a resolved cluster slug, the count and
    # avg/min/max are exactly the precomputed aggregates on the cluster row
    # (refreshed nightly by cluster_existing_employers --stats-only). Skip the
    # 24s aggregate query entirely.
    only_slug_filter = (
        matched_cluster is not None
        and not query
        and not state_filter
        and not program_filter
        and not fiscal_year_filter
        and not filing_year_filter
    )
    if only_slug_filter:
        total_results = matched_cluster.search_record_count
        stats = {
            "avg_salary": matched_cluster.search_avg_salary,
            "min_salary": matched_cluster.search_min_salary,
            "max_salary": matched_cluster.search_max_salary,
        }
    elif has_filters:
        cache_key = _count_stats_cache_key(
            "salary_search",
            [
                query if is_trigram_search(query) else "",
                # Use slug when present so a slug-based search and a free-text
                # search that resolves to the same name don't share a cache
                # entry (different SQL paths, different perf profile).
                f"slug:{employer_slug_filter}" if employer_slug_filter else employer_filter,
                state_filter,
                program_filter,
                str(fiscal_year_filter or ""),
                str(filing_year_filter or ""),
            ],
        )
        cached = cache.get(cache_key)
        if cached is not None:
            total_results, stats = cached["count"], cached["stats"]
        else:
            # An employer filter keeps the fence (see fenced_aggregate); every other
            # filter is a column predicate the planner can scan in parallel.
            if matched_cluster is not None or employer_filter:
                agg = fenced_aggregate(records, "wage_annual")
            else:
                agg = parallel_aggregate(
                    records, "wage_annual", trigram_search=is_trigram_search(query)
                )
            total_results = agg.count
            stats = {
                "avg_salary": agg.avg,
                "min_salary": agg.min,
                "max_salary": agg.max,
            }
            cache.set(cache_key, {"count": total_results, "stats": stats})
    else:
        stats = _NO_STATS
        # The same rows the summary counts (searchable, named employer, positive wage).
        total_results = get_salary_database_summary()["total_records"]

    # Pagination
    pagination = calculate_pagination_info(total_results, page, per_page)

    # Dynamic SEO — title / description / H1 echo the active filter set so the
    # SERP snippet and landed page both reflect the searcher's exact query.
    # See _build_salary_seo for the per-filter copy shapes.
    canonical_url = request.build_absolute_uri(reverse("salary_search"))
    # An employer-only facet (?employer= or ?employer_slug=, any page) is that
    # employer's salary listing, not a duplicate of the landing: point it at
    # the employer profile, which ranks for "<employer> h1b salary".
    employer_only = (matched_cluster is not None or employer_filter.strip()) and not any(
        [query, state_filter, program_filter, fiscal_year_filter, filing_year_filter]
    )
    employer_canonical = (
        _employer_profile_canonical(
            request, matched_cluster=matched_cluster, employer_filter=employer_filter
        )
        if employer_only
        else None
    )
    seo = _build_salary_seo(
        has_filters=has_filters,
        query=query,
        employer_filter=employer_filter,
        matched_cluster=matched_cluster,
        state_filter=state_filter,
        program_filter=program_filter,
        fiscal_year_filter=fiscal_year_filter,
        filing_year_filter=filing_year_filter,
        total_results=total_results or 0,
        avg_salary=stats["avg_salary"],
        min_salary=stats["min_salary"],
        max_salary=stats["max_salary"],
        canonical_url=canonical_url,
        page_url=request.build_absolute_uri(),
        state_name_map={code: name for code, name in US_STATES},
    )

    # Resolve the ordered page of ids, then fetch only those rows with the
    # profile-link joins (nested-loop by pkey, sub-ms).
    if not has_filters:
        # Unfiltered, the filters match nearly every row, so walking the wage index is
        # the fast plan the fence exists to prevent: 3ms against 10s fenced on the prod box.
        page_ids = list(
            records.order_by("-wage_annual", "-fiscal_year").values_list("id", flat=True)[
                pagination["offset"] : pagination["offset"] + per_page
            ]
        )
    else:
        # A broad term's page sits in the first few hundred rows of the wage ordering.
        # Otherwise an employer filter keeps the fence (see fenced_aggregate) and every
        # other filter set is planned to run in parallel.
        page_ids = walked_page_ids(
            records,
            _SALARY_ORDER,
            pagination["offset"],
            per_page,
            match_count=total_results or 0,
            table_rows=estimated_table_rows(SalaryRecord),
        )
        if page_ids is None and (matched_cluster is not None or employer_filter):
            page_ids = fenced_page_ids(
                records, _SALARY_ORDER, pagination["offset"], per_page
            )
        elif page_ids is None:
            page_ids = parallel_page_ids(
                records,
                _SALARY_ORDER,
                pagination["offset"],
                per_page,
                trigram_search=is_trigram_search(query),
            )
    row_by_id = {
        row.id: row
        for row in SalaryRecord.objects.filter(pk__in=page_ids)
        .select_related(
            "employer__canonical_cluster",
            "job_title_entity__canonical_cluster",
        )
        .only(
            "id",
            "employer_name",
            "job_title",
            "job_title_entity_id",
            "worksite_city",
            "worksite_state",
            "wage_annual",
            "wage_to",
            "visa_program",
            "fiscal_year",
            "case_submitted",
            "employer__canonical_cluster__slug",
        )
    }
    records = [row_by_id[pk] for pk in page_ids if pk in row_by_id]

    context = {
        # Form for rendering
        "form": form,
        # Search parameters (for backward compatibility with templates)
        "query": query,
        "employer_filter": employer_filter,
        "employer_slug_filter": employer_slug_filter,
        "state_filter": state_filter,
        "program_filter": program_filter,
        "year_filter": str(fiscal_year_filter) if fiscal_year_filter else "",
        "filing_year_filter": str(filing_year_filter) if filing_year_filter else "",
        # Filter options
        "states": US_STATES,
        "fiscal_years": fiscal_years,
        "filing_years": filing_years,
        # Results
        "records": records,
        "has_data": has_filters or not no_data_yet,
        "has_filters": has_filters,
        "no_data_yet": no_data_yet,
        # Statistics
        "total_results": total_results,
        "avg_salary": stats["avg_salary"],
        "min_salary": stats["min_salary"],
        "max_salary": stats["max_salary"],
        "market_stats": market_stats,
        "market_chart_data": market_chart_data,
        "state_links": state_links,
        "database_summary": database_summary,
        "employer_pages": employer_pages,
        "landing_faq": landing_faq,
        "landing_faq_jsonld": _faq_jsonld(landing_faq) if landing_faq else None,
        # Onward-navigation rail (breaks the dead-end on result pages, which
        # otherwise end at pagination). Cheap + cached; rendered on every view.
        "explore_links": get_salary_explore_links(),
        # Pagination
        "page": pagination["page"],
        "total_pages": pagination["total_pages"],
        "per_page": per_page,
        "page_start": pagination["offset"] + 1
        if total_results and total_results > 0
        else 0,
        "page_end": min(pagination["offset"] + per_page, total_results)
        if total_results
        else 0,
        "has_pagination": pagination["total_pages"] > 1,
        "pagination_query": build_pagination_query_string(params),
        "page_range": pagination["page_range"],
        # SEO (dynamic — see _build_salary_seo)
        "page_title": seo.page_title,
        "page_description": seo.page_description,
        "page_heading": seo.page_heading,
        "page_intro": seo.page_intro,
        "structured_data": seo.structured_data,
        "canonical_url": employer_canonical or canonical_url,
        # Crawl-budget hygiene: noindex the free-text ?q= keyword space (see
        # _NOINDEX_FOLLOW). Filtered-but-no-q pages stay indexable.
        "meta_robots": _NOINDEX_FOLLOW if query.strip() else None,
        # Every facet shares the one canonical /salaries/ page, so all of them share its arm.
        "ads_test_arm": SALARY_SEARCH_ARM,
        # Autocomplete URLs (shared component used for both Job Title and Employer)
        "company_autocomplete_url": request.build_absolute_uri(
            reverse("company_autocomplete")
        ),
        "job_title_autocomplete_url": request.build_absolute_uri(
            reverse("job_title_autocomplete")
        ),
    }

    return render(request, "webapp/salary_search.html", context)


def _get_cached_worksite_fiscal_years() -> list[int]:
    """Get available fiscal years for worksite records with caching."""
    cache_key = "worksite_fiscal_years"
    fiscal_years = cache.get(cache_key)

    if fiscal_years is None:
        fiscal_years = list(
            WorksiteRecord.objects.exclude(fiscal_year__isnull=True)
            .values_list("fiscal_year", flat=True)
            .distinct()
            .order_by("-fiscal_year")
        )
        cache.set(cache_key, fiscal_years)

    return fiscal_years


@cache_page_skip_bots(settings.CACHE_TIMEOUT)
def worksite_search_view(request):
    """
    Search worksite location data from DOL Worksites disclosure files.

    Query params:
        q: Job title / keyword search
        state: Worksite state filter (2-letter code)
        city: Worksite city filter
        program: Visa program filter (h1b, perm)
        year: Fiscal year filter
        page: Page number for pagination
    """
    # Get available fiscal years (cached) - needed for form choices
    fiscal_years = _get_cached_worksite_fiscal_years()

    # Initialize form with dynamic fiscal year choices
    form = WorksiteSearchForm(request.GET)
    form.fields["year"].choices = [("", "All Years")] + [
        (str(y), str(y)) for y in fiscal_years
    ]

    per_page = 50

    # Extract cleaned form data
    cleaned_data = form.cleaned_data if form.is_valid() else {}
    query = cleaned_data.get("q", "") or ""
    state_filter = cleaned_data.get("state", "") or ""
    city_filter = cleaned_data.get("city", "") or ""
    program_filter = cleaned_data.get("program", "") or ""
    year_filter = cleaned_data.get("year")
    try:
        page = cleaned_data.get("page") or int(request.GET.get("page", 1))
    except (ValueError, TypeError):
        page = 1

    if page > MAX_PAGE:
        return HttpResponse(_PAGE_CAP_GONE_BODY, status=410, content_type="text/plain")

    # Build params dict for compatibility with existing code
    params = {
        "query": query,
        "state_filter": state_filter,
        "city_filter": city_filter,
        "program_filter": program_filter,
        "year_filter": str(year_filter) if year_filter else "",
        "page": page,
    }

    # Check if any data exists (cache this check)
    cache_key_no_data = "worksite_has_data"
    no_data_yet = cache.get(cache_key_no_data)
    if no_data_yet is None:
        no_data_yet = WorksiteRecord.objects.count() == 0
        cache.set(cache_key_no_data, no_data_yet)

    # Build and apply filters
    records = WorksiteRecord.objects.all()
    has_filters = any([query, state_filter, city_filter, program_filter, year_filter])

    # Apply filters using generic utilities
    records = apply_text_search_filter(
        records, query, ["job_title", "soc_title", "worksite_city"]
    )
    if state_filter:
        records = records.filter(worksite_state=state_filter)
    if city_filter:
        records = records.filter(worksite_city__icontains=city_filter)
    records = apply_visa_program_filter(records, program_filter)
    records = apply_fiscal_year_filter(records, year_filter)

    if has_filters:
        filter_parts = [
            query,
            state_filter,
            city_filter,
            program_filter,
            str(year_filter or ""),
        ]
        _, stats = _cached_count_and_stats(
            records.filter(wage_annual__isnull=False, wage_annual__gt=0),
            "worksite_search_stats",
            filter_parts,
        )
        count_fingerprint = hashlib.md5("|".join(filter_parts).encode()).hexdigest()
        count_key = f"worksite_search_count.{count_fingerprint}"
        total_results = cache.get(count_key)
        if total_results is None:
            total_results = records.count()
            cache.set(count_key, total_results)
    else:
        stats = _NO_STATS
        total_results = cache.get("worksite_total_count")
        if total_results is None:
            total_results = records.count()
            cache.set("worksite_total_count", total_results)

    # Pagination
    pagination = calculate_pagination_info(total_results, page, per_page)
    # OFFSET-0 fenced page resolution (see fenced_page_ids), then fetch the rows.
    page_ids = fenced_page_ids(
        records, ("-wage_annual", "-fiscal_year"), pagination["offset"], per_page
    )
    row_by_id = {
        row.id: row for row in WorksiteRecord.objects.filter(pk__in=page_ids)
    }
    records = [row_by_id[pk] for pk in page_ids if pk in row_by_id]

    context = {
        # Form for rendering
        "form": form,
        # Search parameters (for backward compatibility with templates)
        "query": query,
        "state_filter": state_filter,
        "city_filter": city_filter,
        "program_filter": program_filter,
        "year_filter": year_filter,
        # Filter options
        "states": US_STATES,
        "fiscal_years": fiscal_years,
        # Results
        "records": records,
        "has_data": has_filters or not no_data_yet,
        "no_data_yet": no_data_yet,
        # Statistics
        "total_results": total_results,
        "avg_salary": stats["avg_salary"],
        "min_salary": stats["min_salary"],
        "max_salary": stats["max_salary"],
        # Pagination
        "page": pagination["page"],
        "total_pages": pagination["total_pages"],
        "per_page": per_page,
        "page_start": pagination["offset"] + 1
        if total_results and total_results > 0
        else 0,
        "page_end": min(pagination["offset"] + per_page, total_results)
        if total_results
        else 0,
        "has_pagination": pagination["total_pages"] > 1,
        "pagination_query": build_pagination_query_string(params),
        "page_range": pagination["page_range"],
        # SEO
        "page_title": "Worksite Location Data | U.S. Immigration Data",
        "page_description": "Search worksite location data from DOL Worksites disclosure files. Find job locations by city, state, and role.",
        "canonical_url": request.build_absolute_uri(reverse("worksite_search")),
        # Crawl-budget hygiene: noindex the free-text ?q= keyword space (the
        # same unbounded-URL problem as /salaries/?q=).
        "meta_robots": _NOINDEX_FOLLOW if query.strip() else None,
    }

    return render(request, "webapp/worksite_search.html", context)

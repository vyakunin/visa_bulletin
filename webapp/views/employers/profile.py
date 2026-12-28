"""Employer profile views and chart helpers."""

import logging
import time

from django.conf import settings
from django.core.cache import cache, caches
from django.db.models import Count, Max, Min, Q
from django.http import Http404
from django.shortcuts import redirect, render
from django.urls import reverse

from django_config.cache_utils import cache_page_skip_bots
from lib.business.i129.approval_stats import get_employer_approval_stats
from lib.business.i129.demographic_pay_panel import get_employer_demographic_pay
from lib.business.i129.pay_comparison import get_employer_pay_comparison
from lib.business.salary.common_chart_builder import build_salary_histogram_chart
from lib.business.salary.common_stats import (
    Median,
    calculate_filing_pace,
    calculate_filing_pace_by_fiscal_year,
    calculate_latency_trend,
    calculate_processing_latency,
    calculate_program_breakdown,
    calculate_recent_filing_activity,
    calculate_salary_histogram_with_overlays,
    calculate_salary_percentiles,
    calculate_yoy_trends,
    growth_headline,
)
from lib.business.salary.employer_renames import get_rename_link
from lib.business.salary.employer_stats import (
    EMPLOYER_PROFILE_DEFAULT_YEARS,
    employer_profile_records,
    employer_profile_window_start,
    is_thin_employer_profile,
)
from lib.business.salary.precomputed_profiles import PRECOMPUTED_PROFILE_KEY_PREFIX
from lib.business.salary.slug_redirects import resolve_employer_slug
from models.enums.visa_program import VisaProgram
from models.job_title import JobTitle
from models.salary import EmployerCluster
from webapp.views.ads_test import employer_ads_arm

logger = logging.getLogger(__name__)


def _get_cluster_or_404(slug: str):
    """Resolve employer cluster by slug; redirect if name match, else 404."""
    try:
        cluster = EmployerCluster.objects.get(slug=slug)
    except EmployerCluster.DoesNotExist:
        # Stale slug (re-clustering churn): resolve to the current canonical
        # slug via the indexed ladder in slug_redirects.
        target = resolve_employer_slug(slug)
        if target and target != slug:
            return redirect("employer_profile", slug=target, permanent=True)
        raise Http404("Employer not found")
    if cluster.canonical_name == "Unknown" or cluster.slug == "unknown":
        raise Http404("Employer not found")
    return cluster


def _parse_employer_profile_params(request):
    """Parse years, program, level from request; return dict with start_year, level_choices, etc."""
    try:
        years = min(int(request.GET.get("years", EMPLOYER_PROFILE_DEFAULT_YEARS)), 20)
    except (ValueError, TypeError):
        years = EMPLOYER_PROFILE_DEFAULT_YEARS
    program_filter = request.GET.get("program", "all").lower()
    level_param = request.GET.get("level", "all").lower().strip()
    level_choices = list(JobTitle._meta.get_field("experience_level").choices)
    level_values = {value for value, _ in level_choices if value}
    if level_param == "unspecified":
        experience_level = ""
        level_filter = "unspecified"
    elif level_param in level_values:
        experience_level = level_param
        level_filter = level_param
    else:
        experience_level = None
        level_filter = "all"
    start_year = employer_profile_window_start(years)
    return {
        "years": years,
        "program_filter": program_filter,
        "level_filter": level_filter,
        "level_choices": level_choices,
        "experience_level": experience_level,
        "start_year": start_year,
    }


def _get_employer_records_queryset(cluster, params):
    """Base SalaryRecord queryset for this employer and filters."""
    records = employer_profile_records(cluster, params["start_year"])
    if params["program_filter"] == "h1b":
        records = records.filter(visa_program=VisaProgram.H1B)
    elif params["program_filter"] == "perm":
        records = records.filter(visa_program=VisaProgram.PERM)
    return records


def _compute_employer_stats(records, slug: str, start_year: int) -> dict:
    """Compute stats dict (basic, top_titles, state_dist, yoy_trends, etc.) for employer profile."""
    t0 = time.perf_counter()
    basic_stats = records.aggregate(
        total_filings=Count("id"),
        approved_filings=Count("id", filter=Q(case_status=1)),
        min_salary=Min("wage_annual"),
        max_salary=Max("wage_annual"),
    )
    logger.info(
        "[employer_profile] basic_stats slug=%s took %.3fs",
        slug,
        time.perf_counter() - t0,
    )
    approval_rate = (
        (basic_stats["approved_filings"] / basic_stats["total_filings"] * 100)
        if basic_stats["total_filings"]
        else 0
    )

    t0 = time.perf_counter()
    top_titles = list(
        records.filter(
            job_title_entity__isnull=False,
            job_title_entity__canonical_cluster__isnull=False,
        )
        .values(
            "job_title_entity__canonical_cluster__canonical_title",
            "job_title_entity__canonical_cluster__slug",
            "job_title_entity__canonical_cluster__id",
        )
        .annotate(
            count=Count("id"),
            median_salary=Median("wage_annual"),
            min_salary=Min("wage_annual"),
            max_salary=Max("wage_annual"),
        )
        .order_by("-count", "job_title_entity__canonical_cluster__canonical_title")[:10]
    )
    logger.info(
        "[employer_profile] top_titles slug=%s took %.3fs",
        slug,
        time.perf_counter() - t0,
    )

    t0 = time.perf_counter()
    salary_percentiles = calculate_salary_percentiles(records)
    # basic_stats carries no median of its own — same number, same rows, one sort.
    basic_stats["median_salary"] = salary_percentiles["p50"]
    logger.info(
        "[employer_profile] salary_percentiles slug=%s took %.3fs",
        slug,
        time.perf_counter() - t0,
    )
    t0 = time.perf_counter()
    histogram_data, title_histograms = _build_employer_salary_histograms(
        records,
        top_titles,
        basic_stats.get("min_salary"),
        basic_stats.get("max_salary"),
    )
    logger.info(
        "[employer_profile] salary_histograms slug=%s took %.3fs",
        slug,
        time.perf_counter() - t0,
    )
    if histogram_data and title_histograms:
        histogram_data["overlays"] = _build_job_title_overlays(
            title_histograms, limit=6
        )

    t0 = time.perf_counter()
    state_dist = list(
        records.exclude(worksite_state="")
        .values("worksite_state")
        .annotate(count=Count("id"), median_salary=Median("wage_annual"))
        .order_by("-count")[:15]
    )
    logger.info(
        "[employer_profile] state_dist slug=%s took %.3fs",
        slug,
        time.perf_counter() - t0,
    )

    t0 = time.perf_counter()
    yoy_trends = calculate_yoy_trends(records)
    logger.info(
        "[employer_profile] yoy_trends slug=%s took %.3fs",
        slug,
        time.perf_counter() - t0,
    )
    growth = growth_headline(yoy_trends, start_year)

    t0 = time.perf_counter()
    program_breakdown = calculate_program_breakdown(records)
    logger.info(
        "[employer_profile] program_breakdown slug=%s took %.3fs",
        slug,
        time.perf_counter() - t0,
    )

    t0 = time.perf_counter()
    recent_activity = calculate_recent_filing_activity(records)
    logger.info(
        "[employer_profile] recent_activity slug=%s took %.3fs",
        slug,
        time.perf_counter() - t0,
    )

    t0 = time.perf_counter()
    filing_pace = calculate_filing_pace(records)
    if not filing_pace:
        filing_pace_fallback = calculate_filing_pace_by_fiscal_year(records)
    else:
        filing_pace_fallback = []
    logger.info(
        "[employer_profile] filing_pace slug=%s exact=%s took %.3fs",
        slug,
        bool(filing_pace),
        time.perf_counter() - t0,
    )

    t0 = time.perf_counter()
    processing_latency = calculate_processing_latency(records)
    logger.info(
        "[employer_profile] processing_latency slug=%s available=%s took %.3fs",
        slug,
        processing_latency is not None,
        time.perf_counter() - t0,
    )

    t0 = time.perf_counter()
    latency_trend = calculate_latency_trend(records)
    logger.info(
        "[employer_profile] latency_trend slug=%s points=%d took %.3fs",
        slug,
        len(latency_trend),
        time.perf_counter() - t0,
    )

    return {
        "basic": basic_stats,
        "approval_rate": approval_rate,
        **growth,
        "top_titles": top_titles,
        "salary_percentiles": salary_percentiles,
        "salary_histogram": histogram_data,
        "job_title_histograms": title_histograms,
        "state_dist": state_dist,
        "yoy_trends": yoy_trends,
        "program_breakdown": program_breakdown,
        "recent_activity": recent_activity,
        "filing_pace": filing_pace,
        "filing_pace_fallback": filing_pace_fallback,
        "processing_latency": processing_latency,
        "latency_trend": latency_trend,
    }


def _build_employer_chart_data(
    stats: dict, cluster: EmployerCluster, slug: str
) -> dict:
    """Build Plotly chart_data from stats (salary histogram, state charts, job title histograms)."""
    t0 = time.perf_counter()
    chart_data = _build_employer_profile_charts(
        stats, cluster.canonical_name, slug=slug
    )
    if stats.get("job_title_histograms"):
        t_job = time.perf_counter()
        job_title_charts = [
            {
                "id": i,
                "title": item["title"],
                "slug": item.get("slug"),
                "chart": build_salary_histogram_chart(
                    item["histogram"],
                    f"Salary Distribution - {item['title']}",
                    label="All Filings",
                ),
            }
            for i, item in enumerate(stats["job_title_histograms"], start=1)
        ]
        chart_data["job_title_histograms"] = job_title_charts
        logger.info(
            "[employer_profile] build_chart job_title_histograms slug=%s count=%d took %.3fs",
            slug,
            len(job_title_charts),
            time.perf_counter() - t_job,
        )
    total_bytes = sum(len(v) for v in chart_data.values() if isinstance(v, str))
    total_bytes += sum(
        len(item.get("chart", ""))
        for item in chart_data.get("job_title_histograms") or []
    )
    logger.info(
        "[employer_profile] build_charts slug=%s took %.3fs chart_payload_bytes=%d",
        slug,
        time.perf_counter() - t0,
        total_bytes,
    )
    return chart_data


def _precomputed_payload_key(cluster_id: int, start_year: int) -> str:
    return f"{PRECOMPUTED_PROFILE_KEY_PREFIX}employer.{cluster_id}.{start_year}"


def _is_default_render(params: dict) -> bool:
    return (
        params["years"] == EMPLOYER_PROFILE_DEFAULT_YEARS
        and params["program_filter"] == "all"
    )


def warm_employer_profile(cluster: EmployerCluster) -> dict:
    """Compute the default-render payload and store it. For warmers only."""
    params = {
        "years": EMPLOYER_PROFILE_DEFAULT_YEARS,
        "program_filter": "all",
        "start_year": employer_profile_window_start(EMPLOYER_PROFILE_DEFAULT_YEARS),
    }
    records = _get_employer_records_queryset(cluster, params)
    stats = _compute_employer_stats(records, cluster.slug, params["start_year"])
    payload = {
        "stats": stats,
        "chart_data": _build_employer_chart_data(stats, cluster, cluster.slug),
    }
    caches[settings.AGGREGATES_CACHE_ALIAS].set(
        _precomputed_payload_key(cluster.id, params["start_year"]), payload
    )
    return payload


def _get_or_compute_page_payload(
    cluster, records, slug: str, cache_key: str, params: dict
) -> tuple:
    """
    Return (stats, chart_data, cache_hit).
    """
    if _is_default_render(params):
        stored = caches[settings.AGGREGATES_CACHE_ALIAS].get(
            _precomputed_payload_key(cluster.id, params["start_year"])
        )
        if stored is not None:
            return stored["stats"], stored["chart_data"], True
    page_payload = cache.get(cache_key)
    if page_payload is not None:
        return (
            page_payload["stats"],
            page_payload["chart_data"],
            True,
        )
    t_stats = time.perf_counter()
    stats = _compute_employer_stats(records, slug, params["start_year"])
    logger.info(
        "[employer_profile] stats_compute_total slug=%s took %.3fs",
        slug,
        time.perf_counter() - t_stats,
    )

    chart_data = _build_employer_chart_data(stats, cluster, slug)

    payload = {
        "stats": stats,
        "chart_data": chart_data,
    }
    cache.set(cache_key, payload)
    return (stats, chart_data, False)


def _employer_salary_phrase(stats: dict) -> str:
    """SERP-snippet salary phrase for the meta description: p50 median + p10-p90
    range, or a generic phrase when the profile has no salary data."""
    pct = stats.get("salary_percentiles") or {}
    p50, p10, p90 = pct.get("p50") or 0, pct.get("p10") or 0, pct.get("p90") or 0
    if not p50:
        return "DOL wage data"
    phrase = f"${p50:,.0f} median salary"
    if p10 and p90:
        phrase += f" (${p10:,.0f}–${p90:,.0f})"
    return phrase


@cache_page_skip_bots(settings.CACHE_TIMEOUT)
def employer_profile_view(request, slug):
    """
    Employer profile page showing sponsorship statistics and trends.

    Args:
        slug: Employer cluster slug (from URL)

    Query params:
        years: Number of fiscal years to show (default: 5, max: 20)
        program: Filter by visa program (h1b, perm, all) (default: all)
        level: Filter by experience level (entry, junior, mid, senior, staff, principal,
               lead, manager, director, unspecified, all) (default: all)
    """
    t_page_start = time.perf_counter()

    result = _get_cluster_or_404(slug)
    if hasattr(result, "status_code"):
        return result
    cluster = result

    params = _parse_employer_profile_params(request)
    records = _get_employer_records_queryset(cluster, params)
    cache_key = (
        f"employer_page_v5:{cluster.id}:{params['program_filter']}:{params['years']}"
    )
    stats, chart_data, cache_hit = _get_or_compute_page_payload(
        cluster, records, slug, cache_key, params
    )

    # Build SEO metadata. The meta description leads with the numbers an
    # "<employer> h1b / salary / sponsorship" searcher actually wants — real
    # median + range + filing volume — to lift CTR on the pos 6-8 employer-name
    # rankings (GSC-validated as independent organic rankings, NOT sitelinks;
    # Notion /salaries ticket). The old description led with a generic
    # "visa sponsorship statistics:" label + the ~99% LCA certification
    # ("approval") rate, which is non-differentiating and slightly misleading.
    seo = {
        "title": f"{cluster.canonical_name} H-1B & PERM Sponsorship Data | Visa Bulletin",
        "description": (
            f"{cluster.canonical_name}: {stats['basic']['total_filings']:,} "
            f"H-1B & PERM filings, {_employer_salary_phrase(stats)}. "
            f"Free DOL wage data by job title, year & state."
        ),
        "canonical_url": request.build_absolute_uri(request.path),
    }

    # Actual-pay (I-129) vs LCA-posted vs prevailing for this employer — the unique
    # differentiator no free competitor shows. None when the matched cell is too thin
    # to publish (template hides the section). Scoped via the employer_cluster_id the
    # linker backfilled; cheap inside the page-cached view (indexed by migration 0053).
    pay_comparison = get_employer_pay_comparison(cluster)
    # USCIS I-129 petition approval rate (Data Hub) — the meaningful signal vs the
    # ~99% LCA cert rate. None when too thin (template hides the section).
    approval_stats = get_employer_approval_stats(cluster)
    # Actual pay by beneficiary background (country of birth / education / gender),
    # each gap shown raw AND within job title. Scoped by employer_cluster_id, so it is
    # an index scan over this employer's petitions rather than the whole table. None for
    # almost every employer — two values must clear the adjustment floors, which takes
    # thousands of linked petitions (template hides the section).
    demographic_pay = get_employer_demographic_pay(cluster)

    # Legal-successor cross-link (e.g. Facebook, Inc. -> Meta Platforms, Inc.).
    # None for the vast majority of employers (not in the curated rename map);
    # cheap single indexed slug lookup when present. Template hides the banner
    # when None.
    rename_link = get_rename_link(cluster)

    # Thin-page gate: an employer whose cluster carries almost no data (or whose
    # filings all fall outside the rendered window) renders all-zero stats and a
    # blank chart. Keep it reachable (follow preserves link equity) but out of
    # the index; the ad partial withholds ads on it.
    thin_page = is_thin_employer_profile(cluster, stats["basic"]["total_filings"])

    context = {
        "cluster": cluster,
        "stats": stats,
        "rename_link": rename_link,
        "meta_robots": "noindex, follow" if thin_page else None,
        "thin_page": thin_page,
        # Thin profiles are noindexed and already ad-free, so only indexed ones join.
        "ads_test_arm": None if thin_page else employer_ads_arm(cluster.slug),
        "chart_data": chart_data,
        "pay_comparison": pay_comparison,
        "approval_stats": approval_stats,
        "demographic_pay": demographic_pay,
        "seo": seo,
        "page_title": seo["title"],
        "page_description": seo["description"],
        "canonical_url": seo["canonical_url"],
        "years": params["years"],
        "program_filter": params["program_filter"],
        "level_filter": params["level_filter"],
        "level_choices": params["level_choices"],
        "start_year": params["start_year"],
        "company_autocomplete_url": request.build_absolute_uri(
            reverse("company_autocomplete")
        ),
    }

    t0 = time.perf_counter()
    response = render(request, "webapp/employer_profile.html", context)
    logger.info(
        "[employer_profile] render slug=%s took %.3fs", slug, time.perf_counter() - t0
    )
    logger.info(
        "[employer_profile] page_total slug=%s cache_hit=%s took %.3fs",
        slug,
        cache_hit,
        time.perf_counter() - t_page_start,
    )
    return response


def _build_employer_profile_charts(stats, employer_name, slug=None):
    """Build Plotly chart data for employer profile page."""
    from decimal import Decimal

    import plotly.graph_objs as go

    def _scale_axis_max(value, scale=1.2):
        if not value:
            return 1
        if isinstance(value, Decimal):
            return value * Decimal(str(scale))
        return value * scale

    charts = {}
    log_slug = slug or ""

    # Chart 1: Salary Distribution Histogram
    if stats.get("salary_histogram"):
        t0 = time.perf_counter()
        charts["salary_histogram"] = build_salary_histogram_chart(
            stats["salary_histogram"],
            f"Salary Distribution - {employer_name}",
            label="All Filings",
        )
        if log_slug:
            logger.info(
                "[employer_profile] build_chart salary_histogram slug=%s took %.3fs size=%d",
                log_slug,
                time.perf_counter() - t0,
                len(charts["salary_histogram"]),
            )

    # Chart 2: Filings by State (Bar Chart)
    if stats["state_dist"]:
        t0 = time.perf_counter()
        state_by_filings = sorted(
            stats["state_dist"],
            key=lambda item: item["count"],
            reverse=True,
        )
        states = [s["worksite_state"] for s in state_by_filings]
        counts = [s["count"] for s in state_by_filings]
        medians = [s["median_salary"] for s in state_by_filings]
        max_count = max(counts) if counts else 0
        y_max = _scale_axis_max(max_count)

        fig = go.Figure(
            data=[
                go.Bar(
                    x=states,
                    y=counts,
                    text=[f"{c:,}" for c in counts],
                    textposition="auto",
                    cliponaxis=False,
                    hovertemplate="<b>%{x}</b><br>Filings: %{y:,}<br>Median Salary: $%{customdata[0]:,.0f}<extra></extra>",
                    customdata=[[m] for m in medians],
                    marker_color="rgb(55, 83, 109)",
                )
            ]
        )

        fig.update_layout(
            title="Filings by State",
            xaxis_title="State",
            yaxis_title="Number of Filings",
            height=400,
            template="plotly_white",
            showlegend=False,
            yaxis={"range": [0, y_max]},
            margin=dict(t=60, b=60, l=60, r=20),
        )

        charts["state_filings"] = fig.to_json()
        if log_slug:
            logger.info(
                "[employer_profile] build_chart state_filings slug=%s took %.3fs size=%d",
                log_slug,
                time.perf_counter() - t0,
                len(charts["state_filings"]),
            )

        t0 = time.perf_counter()
        state_by_median = sorted(
            stats["state_dist"],
            key=lambda item: item["median_salary"] or 0,
            reverse=True,
        )
        states = [s["worksite_state"] for s in state_by_median]
        counts = [s["count"] for s in state_by_median]
        medians = [s["median_salary"] for s in state_by_median]
        max_median = max(medians) if medians else 0
        y_max = _scale_axis_max(max_median)

        fig = go.Figure(
            data=[
                go.Bar(
                    x=states,
                    y=medians,
                    text=[f"${m:,.0f}" for m in medians],
                    textposition="auto",
                    cliponaxis=False,
                    hovertemplate="<b>%{x}</b><br>Median Salary: $%{y:,.0f}<br>Filings: %{customdata[0]:,}<extra></extra>",
                    customdata=[[c] for c in counts],
                    marker_color="rgb(26, 118, 255)",
                )
            ]
        )

        fig.update_layout(
            title="Median Salary by State",
            xaxis_title="State",
            yaxis_title="Median Salary ($)",
            height=400,
            template="plotly_white",
            showlegend=False,
            yaxis={"range": [0, y_max]},
            margin=dict(t=60, b=60, l=60, r=20),
        )

        charts["state_median_salary"] = fig.to_json()
        if log_slug:
            logger.info(
                "[employer_profile] build_chart state_median_salary slug=%s took %.3fs size=%d",
                log_slug,
                time.perf_counter() - t0,
                len(charts["state_median_salary"]),
            )

    # Chart 3: Year-over-Year Filing Volume (Line Chart)
    if stats["yoy_trends"] and len(stats["yoy_trends"]) > 1:
        t0 = time.perf_counter()
        years = [t["fiscal_year"] for t in stats["yoy_trends"]]
        counts = [t["count"] for t in stats["yoy_trends"]]

        fig = go.Figure(
            data=[
                go.Scatter(
                    x=years,
                    y=counts,
                    mode="lines+markers",
                    line=dict(color="rgb(55, 83, 109)", width=3),
                    marker=dict(size=8),
                    hovertemplate="<b>FY %{x}</b><br>Filings: %{y:,}<extra></extra>",
                )
            ]
        )

        fig.update_layout(
            title="Filing Volume Over Time",
            xaxis_title="Fiscal Year",
            yaxis_title="Number of Filings",
            height=350,
            template="plotly_white",
            showlegend=False,
        )
        # Integer year ticks — Plotly otherwise picks fractional ("2,022.5")
        # ticks on short series.
        fig.update_xaxes(tickformat="d", dtick=1)

        charts["filing_volume"] = fig.to_json()
        if log_slug:
            logger.info(
                "[employer_profile] build_chart filing_volume slug=%s took %.3fs size=%d",
                log_slug,
                time.perf_counter() - t0,
                len(charts["filing_volume"]),
            )

    # Chart 4: Year-over-Year Salary Trends (Line Chart)
    if stats["yoy_trends"] and len(stats["yoy_trends"]) > 1:
        t0 = time.perf_counter()
        years = [t["fiscal_year"] for t in stats["yoy_trends"]]
        salaries = [t["median_salary"] for t in stats["yoy_trends"]]

        fig = go.Figure(
            data=[
                go.Scatter(
                    x=years,
                    y=salaries,
                    mode="lines+markers",
                    line=dict(color="rgb(26, 118, 255)", width=3),
                    marker=dict(size=8),
                    hovertemplate="<b>FY %{x}</b><br>Median Salary: $%{y:,.0f}<extra></extra>",
                )
            ]
        )

        fig.update_layout(
            title="Median Salary Trend",
            xaxis_title="Fiscal Year",
            yaxis_title="Median Salary ($)",
            height=350,
            template="plotly_white",
            showlegend=False,
        )
        # Integer year ticks — see filing_volume above.
        fig.update_xaxes(tickformat="d", dtick=1)

        charts["salary_trend"] = fig.to_json()
        if log_slug:
            logger.info(
                "[employer_profile] build_chart salary_trend slug=%s took %.3fs size=%d",
                log_slug,
                time.perf_counter() - t0,
                len(charts["salary_trend"]),
            )

    # Chart 5: Filing Pace by Program (quarterly or fiscal year fallback)
    filing_pace = stats.get("filing_pace") or []
    filing_pace_fallback = stats.get("filing_pace_fallback") or []

    if filing_pace:
        t0 = time.perf_counter()
        _build_filing_pace_chart_quarterly(charts, filing_pace)
        if log_slug:
            logger.info(
                "[employer_profile] build_chart filing_pace slug=%s took %.3fs",
                log_slug,
                time.perf_counter() - t0,
            )
    elif filing_pace_fallback:
        t0 = time.perf_counter()
        _build_filing_pace_chart_fiscal_year(charts, filing_pace_fallback)
        if log_slug:
            logger.info(
                "[employer_profile] build_chart filing_pace_fy slug=%s took %.3fs",
                log_slug,
                time.perf_counter() - t0,
            )

    # Chart 6: Latency Trend
    latency_trend = stats.get("latency_trend") or []
    if latency_trend and len(latency_trend) > 1:
        t0 = time.perf_counter()
        labels = [pt["period_label"] for pt in latency_trend]
        medians = [pt["median_days"] for pt in latency_trend]
        fig = go.Figure(
            data=[
                go.Scatter(
                    x=labels,
                    y=medians,
                    mode="lines+markers",
                    line=dict(color="rgb(255, 127, 14)", width=3),
                    marker=dict(size=8),
                    hovertemplate="<b>%{x}</b><br>Median: %{y} days<extra></extra>",
                )
            ]
        )
        fig.update_layout(
            title="Processing Time Trend",
            xaxis_title="Quarter",
            yaxis_title="Median Days",
            height=350,
            template="plotly_white",
            showlegend=False,
        )
        charts["latency_trend"] = fig.to_json()
        if log_slug:
            logger.info(
                "[employer_profile] build_chart latency_trend slug=%s took %.3fs",
                log_slug,
                time.perf_counter() - t0,
            )

    total_charts_size = sum(len(v) for v in charts.values() if isinstance(v, str))
    if log_slug:
        logger.info(
            "[employer_profile] build_charts_total slug=%s charts_bytes=%d chart_keys=%s",
            log_slug,
            total_charts_size,
            list(charts.keys()),
        )
    return charts


def _build_filing_pace_chart_quarterly(charts: dict, pace_data: list[dict]):
    """Build quarterly filing pace chart split by H-1B vs PERM."""
    import plotly.graph_objs as go

    from models.enums.visa_program import VisaProgram

    h1b_programs = {VisaProgram.H1B, VisaProgram.H1B1, VisaProgram.E3}
    periods = sorted({r["period"] for r in pace_data})
    period_labels = [f"Q{(p.month - 1) // 3 + 1} {p.year}" for p in periods]
    period_map = {p: i for i, p in enumerate(periods)}

    h1b_counts = [0] * len(periods)
    perm_counts = [0] * len(periods)
    for row in pace_data:
        idx = period_map.get(row["period"])
        if idx is None:
            continue
        if row["visa_program"] in h1b_programs:
            h1b_counts[idx] += row["count"]
        elif row["visa_program"] == VisaProgram.PERM:
            perm_counts[idx] += row["count"]

    traces = []
    if any(h1b_counts):
        traces.append(
            go.Scatter(
                x=period_labels, y=h1b_counts, mode="lines+markers",
                name="H-1B", line=dict(color="rgb(55, 83, 109)", width=2),
                hovertemplate="<b>%{x}</b><br>H-1B: %{y:,}<extra></extra>",
            )
        )
    if any(perm_counts):
        traces.append(
            go.Scatter(
                x=period_labels, y=perm_counts, mode="lines+markers",
                name="PERM", line=dict(color="rgb(26, 118, 255)", width=2),
                hovertemplate="<b>%{x}</b><br>PERM: %{y:,}<extra></extra>",
            )
        )
    if not traces:
        return

    fig = go.Figure(data=traces)
    fig.update_layout(
        title="Filing Pace by Program (Quarterly)",
        xaxis_title="Quarter", yaxis_title="Filings",
        height=350, template="plotly_white", showlegend=True,
        legend=dict(orientation="h", yanchor="bottom", y=1.02, xanchor="right", x=1),
        margin=dict(t=70, b=60, l=60, r=60),
    )
    charts["filing_pace"] = fig.to_json()


def _build_filing_pace_chart_fiscal_year(charts: dict, pace_data: list[dict]):
    """Fallback filing pace chart using fiscal_year split by program."""
    import plotly.graph_objs as go

    from models.enums.visa_program import VisaProgram

    h1b_programs = {VisaProgram.H1B, VisaProgram.H1B1, VisaProgram.E3}
    years = sorted({r["fiscal_year"] for r in pace_data})
    year_map = {y: i for i, y in enumerate(years)}
    year_labels = [str(y) for y in years]

    h1b_counts = [0] * len(years)
    perm_counts = [0] * len(years)
    for row in pace_data:
        idx = year_map.get(row["fiscal_year"])
        if idx is None:
            continue
        if row["visa_program"] in h1b_programs:
            h1b_counts[idx] += row["count"]
        elif row["visa_program"] == VisaProgram.PERM:
            perm_counts[idx] += row["count"]

    traces = []
    if any(h1b_counts):
        traces.append(
            go.Scatter(
                x=year_labels, y=h1b_counts, mode="lines+markers",
                name="H-1B", line=dict(color="rgb(55, 83, 109)", width=2),
                hovertemplate="<b>FY %{x}</b><br>H-1B: %{y:,}<extra></extra>",
            )
        )
    if any(perm_counts):
        traces.append(
            go.Scatter(
                x=year_labels, y=perm_counts, mode="lines+markers",
                name="PERM", line=dict(color="rgb(26, 118, 255)", width=2),
                hovertemplate="<b>FY %{x}</b><br>PERM: %{y:,}<extra></extra>",
            )
        )
    if not traces:
        return

    fig = go.Figure(data=traces)
    fig.update_layout(
        title="Filing Pace by Program (Annual)",
        xaxis_title="Fiscal Year", yaxis_title="Filings",
        height=350, template="plotly_white", showlegend=True,
        legend=dict(orientation="h", yanchor="bottom", y=1.02, xanchor="right", x=1),
        margin=dict(t=70, b=60, l=60, r=60),
    )
    charts["filing_pace"] = fig.to_json()


def _build_employer_salary_histograms(
    records, top_titles, min_salary, max_salary, num_bins=20
):
    """
    Build salary histogram data for employer and per job title.

    Uses the same 95th-percentile cap as job title profile (common_stats) so the
    chart does not show a long empty tail when a few salaries extend far right.
    """
    overlay_values = [
        t["job_title_entity__canonical_cluster__canonical_title"]
        for t in top_titles
        if t.get("job_title_entity__canonical_cluster__canonical_title")
    ]
    result = calculate_salary_histogram_with_overlays(
        records,
        overlay_values,
        overlay_field="job_title_entity__canonical_cluster__canonical_title",
        num_bins=num_bins,
    )
    if not result or not result.get("bins"):
        return {}, []

    histogram_data = {
        "bins": result["bins"],
        "overlays": [],
        "label": "All Filings",
    }
    title_histograms = _build_title_histograms_from_overlays(
        result["bins"],
        result["overlays"],
        top_titles,
    )
    return histogram_data, title_histograms


def _build_title_histograms_from_overlays(bins, overlays, top_titles):
    """Build per-title histogram list from shared overlay result (same bins, per-title counts)."""
    top_titles_with_title = [
        t
        for t in top_titles
        if t.get("job_title_entity__canonical_cluster__canonical_title")
    ]
    title_histograms = []
    for overlay, top_title in zip(overlays, top_titles_with_title):
        title_label = (
            overlay.get("employer_name")
            or top_title.get("job_title_entity__canonical_cluster__canonical_title")
            or "Unspecified"
        )
        counts = overlay.get("counts", [])
        total = sum(counts)
        if total == 0:
            continue
        filled_bins = [
            {**{k: v for k, v in bin_data.items() if k != "count"}, "count": counts[i]}
            for i, bin_data in enumerate(bins)
        ]
        title_histograms.append(
            {
                "title": title_label,
                "slug": top_title.get("job_title_entity__canonical_cluster__slug")
                or None,
                "total": total,
                "histogram": {
                    "bins": filled_bins,
                    "overlays": [],
                    "label": "All Filings",
                },
            }
        )
    title_histograms.sort(key=lambda item: (-item["total"], item["title"]))
    return title_histograms


def _build_job_title_overlays(title_histograms, limit=6):
    overlays = []
    for item in title_histograms[:limit]:
        histogram = item.get("histogram", {})
        bins = histogram.get("bins", [])
        if not bins:
            continue
        overlays.append(
            {
                "employer_name": item["title"],
                "counts": [bin_data["count"] for bin_data in bins],
            }
        )
    return overlays

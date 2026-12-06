"""
Job title statistics aggregation for profile pages.

Provides comprehensive statistics for job title clusters including:
- Market overview (filings, salary, growth)
- Salary distribution (percentiles, histogram)
- Top employers
- Geographic distribution
- Experience level analysis
- Year-over-year trends
- Related job titles
"""

from datetime import datetime

from django.conf import settings
from django.core.cache import cache, caches
from django.db.models import Count, Max, Min, Q, StdDev

from lib.business.salary.common_stats import (
    Median,
    apply_program_filter,
    calculate_geographic_distributions,
    calculate_salary_histogram_with_experience_overlays,
    calculate_salary_histogram_with_overlays,
    calculate_salary_percentiles,
    calculate_yoy_trends,
    growth_headline,
    min_max_aggregate,
)
from lib.business.salary.precomputed_profiles import PRECOMPUTED_PROFILE_KEY_PREFIX
from models.job_title import JobTitle, JobTitleCluster
from models.salary import SalaryRecord

# Thin-page gate for the /job-title/ surface: profiles below this filing count
# are noindexed (view) and excluded from the sitemap. Hyper-specific 1-3-filing
# titles (requisition-id slugs) give a searcher nothing to do and are the prime
# scaled-content-abuse suspect for the June-2026 profile-impression halving.
# Shared between webapp/views/job_titles/profile.py and webapp/views/seo/sitemaps.py.
INDEXABLE_MIN_FILINGS = 100

# Salary validation bounds (annual)
# These filter out clearly incorrect data (data entry errors, unrealistic values)
MIN_REASONABLE_SALARY = (
    # Full-time federal minimum wage (~$15,080/yr). Low-wage PERM occupations
    # (poultry processing, farm work, housekeeping) legitimately certify
    # $15-30k annual wages — a higher floor silently erases their history
    # (118k real rows sat in the $15-30k band as of 2026-07). Genuine unit
    # miscodes (hourly recorded as annual) are 2-4 digit values, far below this.
    15000
)
MAX_REASONABLE_SALARY = 1000000  # $1M/year maximum (above this is likely data error)


# The /job-title/<slug>/ render without query params. Only that render is precomputed:
# it is the indexable page every crawler fetches; the filtered variants are user clicks.
PROFILE_DEFAULT_YEARS = 5


def is_default_profile_render(
    years: int, program_filter: str, experience_level: str | None, normalized_title: str | None
) -> bool:
    return (
        years == PROFILE_DEFAULT_YEARS
        and program_filter == "all"
        and experience_level is None
        and normalized_title is None
    )


def _precomputed_profile_key(cluster_id: int) -> str:
    # The window start is in the key, so 1 January turns every entry into a miss
    # instead of serving last year's window.
    start_year = datetime.now().year - PROFILE_DEFAULT_YEARS
    return f"{PRECOMPUTED_PROFILE_KEY_PREFIX}job_title.{cluster_id}.{start_year}"


def precomputed_profile(cluster_id: int) -> dict | None:
    """The default-render statistics warm_profiles stored for this cluster, or None."""
    return caches[settings.AGGREGATES_CACHE_ALIAS].get(_precomputed_profile_key(cluster_id))


def warm_job_title_profile(cluster: JobTitleCluster) -> dict:
    """Compute the default-render statistics and store them. For warmers only."""
    caches[settings.AGGREGATES_CACHE_ALIAS].delete(_precomputed_profile_key(cluster.id))
    cache.delete(f"job_title_stats:cluster:{cluster.id}:all:{PROFILE_DEFAULT_YEARS}:all")
    stats = get_job_title_statistics(cluster, PROFILE_DEFAULT_YEARS, "all", None, None)
    caches[settings.AGGREGATES_CACHE_ALIAS].set(_precomputed_profile_key(cluster.id), stats)
    return stats


def get_job_title_statistics(
    cluster: JobTitleCluster,
    years: int = 5,
    program_filter: str = "all",
    experience_level: str | None = None,
    normalized_title: str | None = None,
) -> dict:
    """
    Compute comprehensive statistics for a job title cluster.

    Args:
        cluster: JobTitleCluster instance
        years: Number of fiscal years to include (default: 5)
        program_filter: Visa program filter ('all', 'h1b', 'perm')
        experience_level: Experience level filter (None for all, '' for unspecified)
        normalized_title: Base normalized title for aggregating across levels

    Returns:
        Dictionary with all statistics sections
    """
    # Build cache key
    level_cache_key = "all"
    if experience_level == "":
        level_cache_key = "unspecified"
    elif experience_level:
        level_cache_key = experience_level
    if normalized_title:
        base_key = f"normalized:{normalized_title}"
    else:
        base_key = f"cluster:{cluster.id}"
    cache_key = f"job_title_stats:{base_key}:{program_filter}:{years}:{level_cache_key}"
    if is_default_profile_render(years, program_filter, experience_level, normalized_title):
        stats = precomputed_profile(cluster.id)
        if stats is not None:
            return stats
    stats = cache.get(cache_key)

    if stats is not None:
        return stats

    # Calculate start year
    current_year = datetime.now().year
    start_year = current_year - years
    original_years = years
    auto_expanded = False
    end_year = None  # last fiscal year with data; set only when the window expands

    # Build base queryset - use normalized title when aggregating across levels.
    # When normalized_title is set, count matches JobTitleCluster.total_filings
    # (stats script sets cluster total_filings by normalized title so autocomplete matches profile).
    base_filters = {
        "fiscal_year__gte": start_year,
        "wage_annual__isnull": False,
        "wage_annual__gte": MIN_REASONABLE_SALARY,  # Filter out suspiciously low values
        "wage_annual__lte": MAX_REASONABLE_SALARY,  # Filter out suspiciously high values
    }
    if normalized_title:
        base_filters["job_title_entity__title_normalized"] = normalized_title
    else:
        cluster_title_ids = JobTitle.ids_in_cluster(cluster.id)
        base_filters["job_title_entity_id__in"] = cluster_title_ids
    records = SalaryRecord.objects.filter(**base_filters)

    # Apply program filter
    records = apply_program_filter(records, program_filter)

    if experience_level is not None:
        records = records.filter(job_title_entity__experience_level=experience_level)

    # A. Market Overview - Check if we got any results
    basic_stats = records.aggregate(
        total_filings=Count("id"),
        min_salary=Min("wage_annual"),
        max_salary=Max("wage_annual"),
        std_salary=StdDev("wage_annual"),
    )

    # Auto-expand to all available years if no data in requested window
    if not basic_stats["total_filings"] or basic_stats["total_filings"] == 0:
        # Remove fiscal_year filter to get all available data (keep salary bounds)
        base_filters_all_years = {
            k: v for k, v in base_filters.items() if k != "fiscal_year__gte"
        }
        base_filters_all_years["wage_annual__isnull"] = False
        base_filters_all_years["wage_annual__gte"] = MIN_REASONABLE_SALARY
        base_filters_all_years["wage_annual__lte"] = MAX_REASONABLE_SALARY

        if normalized_title:
            base_filters_all_years["job_title_entity__title_normalized"] = (
                normalized_title
            )
        else:
            base_filters_all_years["job_title_entity_id__in"] = cluster_title_ids

        records_all_years = SalaryRecord.objects.filter(**base_filters_all_years)
        records_all_years = apply_program_filter(records_all_years, program_filter)

        if experience_level is not None:
            records_all_years = records_all_years.filter(
                job_title_entity__experience_level=experience_level
            )

        # Check if we have any data at all
        basic_stats_all_years = records_all_years.aggregate(
            total_filings=Count("id"),
        )

        if (
            basic_stats_all_years["total_filings"]
            and basic_stats_all_years["total_filings"] > 0
        ):
            # We have data in other years - expand window and recalculate
            auto_expanded = True

            # Get the actual min/max fiscal years for accurate display
            year_range = min_max_aggregate(
                records_all_years,
                min_year=Min("fiscal_year"),
                max_year=Max("fiscal_year"),
            )
            start_year = year_range["min_year"]
            end_year = year_range["max_year"]

            # Use the expanded queryset
            records = records_all_years

            # Recalculate basic stats with expanded data
            basic_stats = records.aggregate(
                total_filings=Count("id"),
                min_salary=Min("wage_annual"),
                max_salary=Max("wage_annual"),
                std_salary=StdDev("wage_annual"),
            )

            # Update cache key to reflect expansion
            cache_key = (
                f"job_title_stats:{base_key}:{program_filter}:all:{level_cache_key}"
            )

    # B. Salary Distribution (percentiles)
    salary_percentiles = calculate_salary_percentiles(records)
    # basic_stats carries no median of its own — this is the same number over the same
    # rows, so computing it twice would just sort the set twice.
    basic_stats["median_salary"] = salary_percentiles["p50"]

    # C. Top Employers for This Role
    # Note: Records with employer=None or employer.canonical_cluster=None group under
    # canonical_name=None (displayed as "None"). We exclude that group so we don't show
    # "None" as a company name (see company_comparison for root-cause trace).
    top_employers_raw = list(
        records.values(
            "employer__canonical_cluster__canonical_name",
            "employer__canonical_cluster__slug",
        )
        .annotate(
            count=Count("id"),
            median_salary=Median("wage_annual"),
            min_salary=Min("wage_annual"),
            max_salary=Max("wage_annual"),
            approval_rate=Count("id", filter=Q(case_status=1)) * 100.0 / Count("id"),
            last_filing=Max("case_submitted"),
        )
        .order_by("-count")
    )
    top_employers = [
        e
        for e in top_employers_raw
        if e.get("employer__canonical_cluster__canonical_name")
    ][:15]

    # Salary histogram data (overall + top employer overlays)
    overlay_employers = [
        employer["employer__canonical_cluster__canonical_name"]
        for employer in top_employers[:5]
        if employer.get("employer__canonical_cluster__canonical_name")
    ]
    salary_histogram = calculate_salary_histogram_with_overlays(
        records,
        overlay_employers,
    )

    # D. Experience vs Salary Analysis
    experience_analysis = list(
        records.values("job_title_entity__experience_level")
        .annotate(
            count=Count("id"),
            median_salary=Median("wage_annual"),
            min_salary=Min("wage_annual"),
            max_salary=Max("wage_annual"),
        )
        .order_by("job_title_entity__experience_level")
    )
    for item in experience_analysis:
        item["experience_level_display"] = JobTitle.format_experience_level(
            item.get("job_title_entity__experience_level")
        )
    experience_analysis.sort(key=lambda x: x["count"], reverse=True)
    experience_levels = {
        item["job_title_entity__experience_level"]
        for item in experience_analysis
        if item.get("job_title_entity__experience_level")
    }
    experience_has_unspecified = any(
        not item.get("job_title_entity__experience_level")
        for item in experience_analysis
    )
    experience_order = [
        "entry",
        "junior",
        "mid",
        "senior",
        "staff",
        "principal",
        "lead",
        "manager",
        "director",
    ]
    roman_order = ["i", "ii", "iii", "iv", "v"]
    experience_levels_sorted = [
        level for level in experience_order if level in experience_levels
    ]
    experience_levels_sorted.extend(
        [level for level in roman_order if level in experience_levels]
    )
    remaining_levels = sorted(experience_levels - set(experience_levels_sorted))
    experience_levels_sorted.extend(remaining_levels)
    experience_has_levels = bool(experience_levels)
    experience_salary_histogram = calculate_salary_histogram_with_experience_overlays(
        records,
        experience_levels_sorted,
        include_unspecified=experience_has_unspecified,
    )
    for overlay in experience_salary_histogram.get("overlays", []):
        overlay["employer_name"] = JobTitle.format_experience_level(
            overlay.get("employer_name")
        )

    # E. Geographic Distribution
    geographic_dist, geographic_dist_by_median = calculate_geographic_distributions(
        records,
        limit=20,
    )

    # Top metro areas (city + state combinations)
    top_metros = list(
        records.exclude(worksite_city="")
        .exclude(worksite_state="")
        .values("worksite_city", "worksite_state")
        .annotate(
            count=Count("id"),
            median_salary=Median("wage_annual"),
        )
        .order_by("-count")[:10]
    )

    # F. Related Job Titles (other titles in same cluster)
    related_titles = list(
        JobTitle.objects.filter(canonical_cluster=cluster)
        .exclude(total_filings=0)
        .annotate(filing_count=Count("salary_records"))
        .order_by("-total_filings")[:20]
    )

    # G. Year-over-Year Trends
    yoy_trends = calculate_yoy_trends(records)

    # Growth headline (use latest non-partial year when possible). The gate
    # travels with the figure: below GROWTH_MIN_BASE_FILINGS base-year filings
    # the percentage is base noise and the tile is withheld.
    growth = growth_headline(yoy_trends, start_year)

    # H. Company Comparison (top 5 employers with detailed stats)
    # "None" row: records where employer_id is NULL or employer.canonical_cluster_id is NULL.
    # Raw-data trace: (1) employer_id NULL → employer_name present but FK never set (e.g. legacy
    # import or fix_missing_employers not run); (2) canonical_cluster NULL → employer exists but
    # clustering not run (e.g. fix_missing_employers creates employer without assign_to_cluster,
    # or ingest with skip_clustering and cluster_existing_employers not run). Exclude the None
    # group from display so we don't show "None" as a company name.
    company_comparison = list(
        records.values(
            "employer__canonical_cluster__canonical_name",
            "employer__canonical_cluster__slug",
        )
        .annotate(
            count=Count("id"),
            median_salary=Median("wage_annual"),
            approval_rate=Count("id", filter=Q(case_status=1)) * 100.0 / Count("id"),
        )
        .order_by("-count")
    )
    # Drop the group with no company name (employer null or unclustered), then take top 5
    company_comparison = [
        c
        for c in company_comparison
        if c.get("employer__canonical_cluster__canonical_name")
    ][:5]

    # Compile all stats
    stats = {
        "basic": basic_stats,
        **growth,
        "salary_percentiles": salary_percentiles,
        "salary_histogram": salary_histogram,
        "top_employers": top_employers,
        "experience_analysis": experience_analysis,
        "experience_has_levels": experience_has_levels,
        "experience_salary_histogram": experience_salary_histogram,
        "geographic_dist": geographic_dist,
        "geographic_dist_by_median": geographic_dist_by_median,
        "top_metros": top_metros,
        "related_titles": related_titles,
        "yoy_trends": yoy_trends,
        "company_comparison": company_comparison,
        "auto_expanded": auto_expanded,
        "original_years": original_years,
        "start_year": start_year,
        "end_year": end_year,
    }

    # Cache for 6 hours
    cache.set(cache_key, stats)

    return stats


def get_related_job_titles(
    cluster: JobTitleCluster,
    limit: int = 20,
    normalized_title: str | None = None,
) -> list[dict]:
    """
    Get related job titles from the same cluster with career progression paths.

    Returns titles grouped by experience level for career path visualization.
    """
    if normalized_title:
        base_key = f"normalized:{normalized_title}"
    else:
        base_key = f"cluster:{cluster.id}"
    cache_key = f"job_title_related:{base_key}:{limit}"
    related = cache.get(cache_key)

    if related is not None:
        return related

    # Get all job titles in cluster with statistics
    title_query = JobTitle.objects.exclude(total_filings=0)
    if normalized_title:
        title_query = title_query.filter(title_normalized=normalized_title)
    else:
        title_query = title_query.filter(canonical_cluster=cluster)
    titles = list(
        title_query.values(
            "title",
            "title_normalized",
            "experience_level",
            "total_filings",
            "avg_salary",
        ).order_by("-total_filings")[:limit]
    )

    # Group by experience level for career path visualization
    experience_groups = {
        "entry": [],
        "junior": [],
        "mid": [],
        "senior": [],
        "staff": [],
        "principal": [],
        "lead": [],
        "manager": [],
        "director": [],
        "": [],  # Unspecified
    }

    for title in titles:
        level = title["experience_level"] or ""
        if level in experience_groups:
            experience_groups[level].append(title)

    related = {
        "all_titles": titles,
        "by_experience": experience_groups,
    }

    # Cache for 6 hours
    cache.set(cache_key, related)

    return related

# Build file for tests
# Following rule: One Bazel target per file
# Tests use pytest format but work with Bazel py_test
# DB-using tests: use django_py_test() from django_test.bzl for common deps and CREATEDB flow.

load("@rules_python//python:defs.bzl", "py_library", "py_test")
load("@visa_bulletin_pip//:requirements.bzl", "requirement")
load(":django_test.bzl", "django_py_test")
load(":pytest_test.bzl", "pytest_py_test")

exports_files([
    "test_salary_data.csv",
])

# Shared Django setup library - used by multiple test targets.
# Calls ensure_test_db.grant_createdb() on first DB test when PG_SUPERUSER_* is set (no manual step).
py_library(
    name = "django_setup",
    srcs = ["django_setup.py"],
    visibility = ["//visibility:public"],
    deps = [
        ":ensure_test_db_lib",
        requirement("Django"),
        "//django_config:settings",
    ],
)

# Grant CREATEDB logic: used by django_setup on first DB test when PG_SUPERUSER_* set (or .env).
py_library(
    name = "ensure_test_db_lib",
    srcs = ["ensure_test_db.py"],
    visibility = ["//visibility:public"],
    deps = [requirement("psycopg2_binary")],
)

# Pytest config and fixtures; tests that use pytest depend on this instead of listing conftest.py in srcs.
py_library(
    name = "conftest_lib",
    srcs = ["conftest.py"],
    visibility = ["//visibility:public"],
    deps = [
        ":django_setup",
        "//extractors:bulletin_handler",
        "//models:bulletin",
        "//models:visa_cutoff_date",
        "//webapp:apps",
        requirement("pytest"),
        requirement("pytest-django"),
    ],
)

django_py_test(
    name = "test_cache_bot_detection",
    size = "medium",
    srcs = ["test_cache_bot_detection.py"],
    data = ["//scripts:warm_cache.sh"],
    deps = ["//django_config:cache_utils"],
)

django_py_test(
    name = "test_sitemap_bot_cache",
    size = "medium",
    srcs = ["test_sitemap_bot_cache.py"],
    deps = [
        "//django_config:cache_utils",
        "//webapp/views/seo:sitemaps",
    ],
)

django_py_test(
    name = "test_render_sitemap",
    size = "medium",
    srcs = ["test_render_sitemap.py"],
    deps = [
        "//scripts/seo:render_sitemap_lib",
    ],
)

# No Django, no DB — builds synthetic BUILD trees in a tmpdir. The repo-wide scan
# runs from the pre-commit hook instead, because glob() cannot cross packages.
pytest_py_test(
    name = "test_clustering_engine",
    size = "small",
    srcs = ["test_clustering_engine.py"],
    deps = [
        "//lib/business:clustering_engine",
    ],
)

pytest_py_test(
    name = "test_bazel_dep_check",
    size = "small",
    srcs = ["test_bazel_dep_check.py"],
    deps = [
        "//tools:bazel_dep_check",
    ],
)

pytest_py_test(
    name = "test_ads_test",
    size = "small",
    srcs = ["test_ads_test.py"],
    deps = ["//webapp/views:ads_test"],
)

# No Django, no DB, no real bazel — drives the tracked hook against a throwaway
# git repo with a stub `bazel` on PATH. Pins the pathspec that made nested BUILD
# files invisible, and the exit-classification that twice reported a broken run
# as a passing one.
pytest_py_test(
    name = "test_pre_commit_hook",
    size = "small",
    srcs = ["test_pre_commit_hook.py"],
    data = ["//tools:hooks/pre-commit"],
)

django_py_test(
    name = "test_copy_schema",
    size = "medium",
    srcs = ["test_copy_schema.py"],
    deps = [
        "//lib/ingest:schema",
        "//models:salary",
    ],
)

django_py_test(
    name = "test_seo_page_heading",
    size = "medium",
    srcs = ["test_seo_page_heading.py"],
    deps = [
        "//lib/business/bulletin:cutoff_data_aggregator",
        "//models/enums:country",
        "//models/enums:visa_category",
    ],
)

pytest_py_test(
    name = "test_base_overflow_guard",
    size = "small",
    srcs = ["test_base_overflow_guard.py"],
    data = [
        "//webapp:templates",
    ],
)

# The runtime half of test_base_overflow_guard: that guard pins `overflow-x: clip`
# on base.html, and clip is precisely what stops the ad sweep's `overflow_px` from
# ever seeing a recurrence. This pins the sweep's own metrics instead — the
# reserved-empty rule that measured the CSS-hidden `ins` and so read 0 on 27
# consecutive shots, and the over-wide rule that must ignore scroll-contained
# tables. Pure python: it imports the sweep script by path and exercises the
# derivation, no browser and no network.
pytest_py_test(
    name = "test_ad_guard_metrics",
    size = "small",
    srcs = ["test_ad_guard_metrics.py"],
    data = [
        "//scripts:toplevel_python_sources",
        "//webapp/views:ads_test",
    ],
)

django_py_test(
    name = "test_blog_excerpt",
    size = "medium",
    srcs = ["test_blog_excerpt.py"],
    deps = ["//webapp/views:blog_views"],
)

pytest_py_test(
    name = "test_blog_table_wrap_guard",
    size = "small",
    srcs = ["test_blog_table_wrap_guard.py"],
    data = [
        "//scripts/oneoff:generate_i129_story_posts.py",
        "//webapp:templates",
    ],
)

pytest_py_test(
    name = "test_template_comment_guard",
    size = "small",
    srcs = ["test_template_comment_guard.py"],
    data = ["//webapp:templates"],
)

pytest_py_test(
    name = "test_chart_space_reservation_guard",
    size = "small",
    srcs = ["test_chart_space_reservation_guard.py"],
    data = [
        "//lib/business/bulletin:chart_builder.py",
        "//webapp:templates",
    ],
)

# Scans first-party sources, so it needs them in its runfiles rather than on the
# import path: //webapp/views:views pulls every view package transitively.
pytest_py_test(
    name = "test_growth_tile_guard",
    size = "small",
    srcs = ["test_growth_tile_guard.py"],
    data = [
        "//lib/business/salary:all_py",
        "//webapp:templates",
        "//webapp:urls",
        "//webapp/views:views",
    ],
)

# The PEP-723 scripts under scripts/ import mcp/daily_checkup_server.py, which needs
# mcp 1.x (`mcp.server.fastmcp`; removed in 2.0.0). Each script resolves its own uv env,
# so an unbounded "mcp" dep kills them one at a time as caches rebuild — silently, while
# the digest keeps working off its lockfile. This holds every importer to the locked line.
pytest_py_test(
    name = "test_mcp_pin_guard",
    size = "small",
    srcs = ["test_mcp_pin_guard.py"],
    data = [
        "//mcp:pyproject.toml",
        "//mcp:uv.lock",
        "//scripts:toplevel_python_sources",
    ],
    deps = [requirement("packaging")],
)

pytest_py_test(
    name = "test_wayback_cache",
    size = "small",
    srcs = ["test_wayback_cache.py"],
    deps = [
        "//lib/business/bulletin:wayback",
    ],
)

pytest_py_test(
    name = "test_release_bracket",
    size = "small",
    srcs = ["test_release_bracket.py"],
    deps = [
        "//lib/business/bulletin:release_bracket",
    ],
)

pytest_py_test(
    name = "test_fetch_release_brackets",
    size = "small",
    srcs = ["test_fetch_release_brackets.py"],
    data = [
        "//scripts:fetch_bulletin_via_browser.py",
    ],
    deps = [
        "//lib/business/bulletin:release_bracket",
        requirement("python-dateutil"),
    ],
)

pytest_py_test(
    name = "test_fetch_bulletin_wall",
    size = "small",
    srcs = ["test_fetch_bulletin_wall.py"],
    data = [
        "//scripts:fetch_bulletin_via_browser.py",
    ],
    deps = [
        "//lib/business/bulletin:release_bracket",
        requirement("python-dateutil"),
    ],
)

pytest_py_test(
    name = "test_bulletin_html_cache",
    size = "small",
    srcs = ["test_bulletin_html_cache.py"],
    deps = [
        "//lib/utils:http_utils",
    ],
)

pytest_py_test(
    name = "test_shared_chrome_cookie_scope",
    size = "small",
    srcs = ["test_shared_chrome_cookie_scope.py"],
    data = [
        "//scripts:fetch_bulletin_via_browser.py",
    ],
)

pytest_py_test(
    name = "test_bulletin_sync_alerting",
    size = "small",
    srcs = ["test_bulletin_sync_alerting.py"],
    data = [
        "//mcp:daily_checkup_server.py",
        "//scripts:sync_bulletin_to_prod.sh",
    ],
)

django_py_test(
    name = "test_ingest_exit_codes",
    size = "medium",
    srcs = ["test_ingest_exit_codes.py"],
    deps = [
        ":conftest_lib",
        "//models/ingest:ingest",
        "//scripts/cron:refresh_bulletin_lib",
        "//scripts/ingest:run_pipeline_lib",
        requirement("pytest-django"),
    ],
)

django_py_test(
    name = "test_record_release_dates",
    size = "medium",
    srcs = ["test_record_release_dates.py"],
    deps = [
        ":conftest_lib",
        "//lib/business/bulletin:release_bracket",
        "//lib/utils:http_utils",
        "//models:bulletin",
        "//scripts/cron:refresh_bulletin_lib",
        "//scripts/oneoff:correct_bridge_release_dates_lib",
        requirement("pytest-django"),
    ],
)

django_py_test(
    name = "test_backfill_release_dates",
    size = "medium",
    srcs = ["test_backfill_release_dates.py"],
    deps = [
        ":conftest_lib",
        "//models:bulletin",
        "//scripts/bulletin:backfill_release_dates_lib",
        requirement("pytest-django"),
    ],
)

django_py_test(
    name = "test_worksite_record_copy_bug",
    size = "medium",
    srcs = ["test_worksite_record_copy_bug.py"],
    deps = [
        "//models:salary",
        "//models/enums:visa_program",
    ],
)

django_py_test(
    name = "test_wage_unit_parsing",
    size = "medium",
    srcs = ["test_wage_unit_parsing.py"],
    deps = [
        "//models/enums:visa_program",
        "//lib/parsing/salary:wage_unit_correction",
    ],
)

django_py_test(
    name = "test_parser",
    size = "medium",
    srcs = ["test_parser.py"],
    data = [
        "//data/bulletin/saved_pages:test_data",
    ],
    deps = [
        "//lib/parsing/bulletin:parser",
        "//lib/parsing/bulletin:bulletin_table",
        requirement("beautifulsoup4"),
        requirement("soupsieve"),
    ],
)

# Same dep graph as refresh_bulletin (parser via visa_bulletin plugin). Parser must list
# //models/enums:family_preference so runfiles include it (prod ModuleNotFoundError otherwise).
django_py_test(
    name = "test_bulletin_parser_deps",
    size = "medium",
    srcs = ["test_bulletin_parser_deps.py"],
    deps = [
        "//lib/ingest/plugins:visa_bulletin",
        "//models/ingest:ingest",
    ],
)

django_py_test(
    name = "test_legacy_row_label",
    size = "medium",
    srcs = ["test_legacy_row_label.py"],
    data = [
        "//data/bulletin/saved_pages:test_data",
    ],
    deps = [
        ":conftest_lib",
        "//lib/parsing/bulletin:parser",
        requirement("beautifulsoup4"),
        requirement("soupsieve"),
    ],
)

django_py_test(
    name = "test_bulletin_format_version",
    # Parses the whole 291-page committed corpus TWICE (once under the real
    # format boundary, once under the retired year-only rule), so it needs more
    # than the 60s "small" budget on a loaded box.
    size = "medium",
    srcs = ["test_bulletin_format_version.py"],
    data = [
        "//data/bulletin/saved_pages:test_data",
    ],
    deps = [
        ":conftest_lib",
        "//lib/ingest/plugins:visa_bulletin",
        "//lib/parsing/bulletin:parser",
        "//models/ingest:enums",
        requirement("beautifulsoup4"),
        requirement("soupsieve"),
    ],
)

django_py_test(
    name = "test_extractor",
    size = "medium",
    srcs = ["test_extractor.py"],
    data = [
        "//data/bulletin/saved_pages:test_data",
    ],
    deps = [
        ":conftest_lib",
        "//lib/parsing/bulletin:bulletin_table",
        "//lib/parsing/bulletin:parser",
        "//lib/parsing/bulletin:publication_data",
        "//models:bulletin",
        "//models:visa_cutoff_date",
        "//lib/parsing/bulletin:table_to_cutoff_data",
        "//models/enums:visa_category",
        "//models/enums:action_type",
        "//models/enums:country",
        requirement("pytest-django"),
    ],
)

django_py_test(
    name = "test_integration",
    size = "medium",
    srcs = ["test_integration.py"],
    data = [
        "//data/bulletin/saved_pages:test_data",
    ],
    deps = [
        ":conftest_lib",
        "//lib/parsing/bulletin:parser",
        "//lib/parsing/bulletin:publication_data",
        "//models:bulletin",
        "//models:visa_cutoff_date",
        "//lib/parsing/bulletin:db_importer",
        "//models/enums:visa_category",
        "//models/enums:action_type",
        "//models/enums:country",
        requirement("beautifulsoup4"),
        requirement("pytest-django"),
    ],
)

django_py_test(
    name = "test_country_header_parsing",
    size = "medium",
    srcs = ["test_country_header_parsing.py"],
    data = [
        "//data/bulletin/saved_pages:test_data",
    ],
    deps = [
        "//lib/parsing/bulletin:parser",
        "//lib/parsing/bulletin:table_to_cutoff_data",
        "//lib/parsing/bulletin:publication_data",
        "//models/enums:country",
        requirement("beautifulsoup4"),
        requirement("soupsieve"),
    ],
)

django_py_test(
    name = "test_projection",
    size = "medium",
    srcs = ["test_projection.py"],
    deps = [
        "//lib/business/bulletin:cutoff_projection",
    ],
)

django_py_test(
    name = "test_chart_builder",
    size = "medium",
    srcs = ["test_chart_builder.py"],
    deps = [
        "//lib/business/bulletin:chart_builder",
        "//models/enums:country",
        requirement("plotly"),
    ],
)

django_py_test(
    name = "test_bulletin_narrator",
    srcs = ["test_bulletin_narrator.py"],
    deps = [
        "//lib/business/blog:blog",
        "//models/enums:country",
    ],
)

pytest_py_test(
    name = "test_calibration_cache",
    srcs = ["test_calibration_cache.py"],
    deps = [
        "//lib/business/vqs:calibration",
    ],
)

django_py_test(
    name = "test_prediction_category_landing",
    srcs = ["test_prediction_category_landing.py"],
    deps = [
        "//django_config:context_processors",
        "//django_config:urls",
        "//models:bulletin",
        "//webapp:urls",
        "//webapp/views:views",
    ],
)

django_py_test(
    name = "test_next_bulletin",
    srcs = ["test_next_bulletin.py"],
    deps = [
        "//django_config:context_processors",
        "//django_config:urls",
        "//lib/business/bulletin:release_schedule",
        "//models:bulletin",
        "//webapp:urls",
        "//webapp/views:views",
    ],
)

django_py_test(
    name = "test_cluster_merge",
    size = "medium",
    srcs = ["test_cluster_merge.py"],
    deps = [
        "//lib/utils:db_utils",
        "//models:salary",
    ],
)

django_py_test(
    name = "test_clustering_job_integration",
    srcs = ["test_clustering_job_integration.py"],
    deps = [
        "//models:salary",
        "//scripts/salary:cluster_existing_employers_lib",
    ],
)

django_py_test(
    name = "test_webapp_ui",
    size = "medium",
    srcs = ["test_webapp_ui.py"],
    deps = [
        "//webapp/views:views",
        "//models:blog",
        "//models:visa_cutoff_date",
    ],
)

django_py_test(
    name = "test_employment_preference",
    size = "medium",
    srcs = ["test_employment_preference.py"],
    deps = [
        "//models/enums:employment_preference",
    ],
)

django_py_test(
    name = "test_visa_class_utils",
    size = "medium",
    srcs = ["test_visa_class_utils.py"],
    deps = [
        "//lib/business/bulletin:visa_class_utils",
        "//models:visa_cutoff_date",
        "//models:bulletin",
        "//models/enums:visa_category",
        "//models/enums:action_type",
        "//models/enums:country",
        "//models/enums:family_preference",
        "//models/enums:employment_preference",
    ],
)

django_py_test(
    name = "test_dashboard_integration",
    size = "medium",
    srcs = ["test_dashboard_integration.py"],
    deps = [
        "//webapp/views:views",
        "//models:visa_cutoff_date",
        "//models:bulletin",
        "//models/enums:visa_category",
        "//models/enums:action_type",
        "//models/enums:country",
        "//django_config:urls",
        "//webapp:urls",
    ],
)

django_py_test(
    name = "test_coupling",
    # Pure-math module (no DB); "medium" only tolerates the Django app-registry
    # load, which can exceed the small (60s) budget under concurrent build load.
    size = "medium",
    srcs = ["test_coupling.py"],
    deps = [
        "//lib/business/vqs:coupling",
        "//models/enums:country",
        requirement("python-dateutil"),
    ],
)

django_py_test(
    name = "test_dashboard_maturity_invariant",
    size = "medium",
    srcs = ["test_dashboard_maturity_invariant.py"],
    deps = [
        "//webapp/views:views",
        "//models:visa_cutoff_date",
        "//models:bulletin",
        "//models/enums:visa_category",
        "//models/enums:action_type",
        "//models/enums:country",
        "//django_config:urls",
        "//webapp:urls",
    ],
)

django_py_test(
    name = "test_salary",
    size = "medium",
    srcs = ["test_salary.py"],
    deps = [
        "//lib/utils:location_utils",
        "//models:salary",
        "//models/enums:visa_program",
        "//models/ingest:ingest",
        "//lib/parsing/salary:wage_unit_correction",
    ],
)

django_py_test(
    name = "test_salary_search_view",
    size = "medium",
    srcs = ["test_salary_search_view.py"],
    deps = [
        "//lib/business/salary:common_stats",
        "//django_config:urls",
        "//django_config:context_processors",
        "//models:salary",
        "//models:job_title",
        "//models/enums:visa_program",
        "//webapp:urls",
        "//webapp/views:views",
        "//webapp/views:ads_test",
    ],
)

django_py_test(
    name = "test_fenced_page_ids",
    srcs = ["test_fenced_page_ids.py"],
    deps = [
        "//models:salary",
        "//models/enums:visa_program",
        "//lib/utils:filter_utils",
    ],
)

django_py_test(
    name = "test_cluster_job_titles_progress",
    srcs = ["test_cluster_job_titles_progress.py"],
    deps = [
        "//scripts/salary:cluster_job_titles_lib",
    ],
)

django_py_test(
    name = "test_cluster_stats_freshness",
    srcs = ["test_cluster_stats_freshness.py"],
    deps = [
        "//models:salary",
        "//models:job_title",
        "//models/enums:visa_program",
        "//scripts/salary:cluster_existing_employers_lib",
        "//scripts/salary:update_job_title_cluster_stats_lib",
    ],
)

django_py_test(
    name = "test_fenced_aggregate",
    srcs = ["test_fenced_aggregate.py"],
    deps = [
        "//models:salary",
        "//models/enums:visa_program",
        "//lib/utils:filter_utils",
    ],
)

django_py_test(
    name = "test_salary_search_resolvers",
    size = "medium",
    srcs = ["test_salary_search_resolvers.py"],
    deps = [
        "//django_config:context_processors",
        "//django_config:urls",
        "//lib/utils:filter_utils",
        "//models:salary",
        "//models/enums:visa_program",
        "//webapp:urls",
        "//webapp/views:views",
    ],
)

django_py_test(
    name = "test_salary_import",
    # Un-quarantined 2026-06-20: all 11 failures were one BUILD dep-gap, not a
    # logic regression. db_importer._get_or_create_employer does a runtime
    # `from lib.business.salary.employer_clustering import assign_to_cluster`
    # (local import to avoid a lib-level cycle); without the dep in runfiles every
    # row errored before validation ran, so even the rejection tests failed. The 3
    # salary_search view tests also needed webapp views+urls (like
    # test_salary_real_data). Added all three deps.
    size = "medium",
    srcs = ["test_salary_import.py"],
    data = [
        ":test_salary_data.csv",
    ],
    deps = [
        ":conftest_lib",
        "//lib/business/salary:employer_clustering",
        "//lib/parsing/salary:db_importer",
        "//lib/parsing/salary:wage_unit_correction",
        "//lib/utils:data_source_utils",
        "//models:salary",
        "//models/enums:visa_program",
        "//webapp:urls",
        "//webapp/views:views",
        requirement("pytest-django"),
    ],
)

django_py_test(
    name = "test_ingest_integration",
    size = "medium",
    srcs = ["test_ingest_integration.py"],
    deps = [
        ":conftest_lib",
        "//lib/ingest:ingest",
        "//lib/ingest:orchestrator",
        "//lib/ingest:registry",
        "//lib/ingest/plugins:plugins",
        "//models/ingest:ingest",
        "//models:salary",
        requirement("pytest-django"),
        requirement("openpyxl"),
    ],
)

django_py_test(
    name = "test_salary_real_data",
    size = "medium",
    srcs = ["test_salary_real_data.py"],
    deps = [
        "//models:salary",
        "//models/enums:visa_program",
        "//webapp/views:views",
        "//webapp:urls",
        requirement("pytest-django"),
    ],
)

django_py_test(
    name = "test_ingest_models",
    size = "medium",
    srcs = ["test_ingest_models.py"],
    deps = [
        ":conftest_lib",
        "//models/ingest:ingest",
        "//models/ingest:enums",
        requirement("pytest-django"),
    ],
)

django_py_test(
    name = "test_ingest_plugins",
    # Un-quarantined 2026-06-20: test_download was fixed in commit 04ea649 (the
    # last remaining failure); the target now runs fully green.
    size = "medium",
    srcs = ["test_ingest_plugins.py"],
    deps = [
        ":conftest_lib",
        "//lib/ingest:base",
        "//lib/ingest:registry",
        "//lib/ingest/plugins:dol_lca",
        "//lib/ingest/plugins:dol_perm",
        "//lib/utils:http_utils",
        "//models/ingest:ingest",
        "//models/ingest:enums",
        "//models:salary",
        requirement("pytest-django"),
        requirement("openpyxl"),
    ],
)

django_py_test(
    name = "test_worksite_record",
    size = "medium",
    srcs = ["test_worksite_record.py"],
    deps = [
        "//models:salary",
        "//models/enums:visa_program",
        "//models/ingest:ingest",
    ],
)

django_py_test(
    name = "test_lca_plugin",
    # Un-quarantined 2026-06-20: 5 failures were a missing @pytest.mark.django_db
    # on the DB-touching classes (TestLCATransformRouting/Parse/Validation); the
    # 6th was a stale fixture (a year-less filename -> _fiscal_year=None) fixed by
    # using an FY2024 filename. See umbrella "test suite false-green" ticket.
    size = "medium",
    srcs = ["test_lca_plugin.py"],
    deps = [
        "//lib/ingest:base",
        "//lib/ingest:registry",
        "//lib/ingest/plugins:dol_lca",
        "//lib/parsing/salary:file_detection",
        "//models/ingest:ingest",
        "//models/ingest:enums",
        "//models:salary",
        requirement("pytest-django"),
        requirement("openpyxl"),
    ],
)

django_py_test(
    name = "test_ingest_versioning",
    size = "medium",
    srcs = ["test_ingest_versioning.py"],
    tags = ["exclusive"],
    deps = [
        ":conftest_lib",
        "//lib/ingest:versioning",
        "//models/ingest:ingest",
        "//models:salary",
        "//models:visa_cutoff_date",
        requirement("pytest-django"),
    ],
)

django_py_test(
    name = "test_validation",
    # Un-quarantined 2026-06-20: the 5 failing wage-unit assertions were stale
    # (asserted old arbitrary $500/hr,$50K/mo thresholds + a higher min). The
    # should_correct_wage_unit redesign to a single data-driven [MIN_ANNUAL,
    # MAX_ANNUAL] range was intentional (ticket 38462b8d); tests rewritten to the
    # new contract.
    size = "medium",
    srcs = ["test_validation.py"],
    deps = [
        "//lib/utils:location_utils",
        "//lib/parsing/salary:wage_unit_correction",
        "//scripts/salary:fix_state_codes_lib",
        "//scripts/salary:cleanup_orphaned_employers_lib",
        "//models:salary",
        "//models/enums:visa_program",
    ],
)

django_py_test(
    name = "test_employer_clustering",
    # Un-quarantined 2026-06-20: 3 failures were fixture unique-collisions
    # (normalize_name collapses "Google Inc."/"Google" -> "google", etc.); 2 were
    # stale matching assertions against a pre-rewrite 0.85 threshold (the impl has
    # used a 0.95 similarity threshold since commit 2ffb1ec, favoring precision).
    # Rewritten to the real contract + a precision-boundary non-match test. See
    # umbrella "test suite false-green" ticket.
    size = "medium",
    srcs = ["test_employer_clustering.py"],
    deps = [
        "//lib/business/salary:employer_clustering",
        "//models:salary",
        "//models/enums:visa_program",
        "//models/ingest:ingest",
    ],
)

# test_clustering_evaluator + test_clustering_metrics + test_llm_validation_integration
# removed 2026-06-20 with the Ollama LLM clustering-evaluator subsystem (Ollama retired).

django_py_test(
    name = "test_clustering_regression",
    size = "medium",
    srcs = ["test_clustering_regression.py"],
    deps = [
        "//lib/business/salary:employer_clustering",
        "//models:salary",
    ],
)

django_py_test(
    name = "test_clustering_precision",
    size = "medium",
    srcs = ["test_clustering_precision.py"],
    deps = [
        "//lib/business/salary:employer_clustering",
        "//models:salary",
    ],
)

django_py_test(
    name = "test_clustering_recall",
    size = "medium",
    srcs = ["test_clustering_recall.py"],
    deps = [
        "//lib/business/salary:employer_clustering",
        "//models:salary",
    ],
)

django_py_test(
    name = "test_perm_job_title_parsing",
    size = "medium",
    srcs = ["test_perm_job_title_parsing.py"],
    deps = [
        "//lib/parsing/salary:db_importer",
    ],
)

django_py_test(
    name = "test_data_source_utils",
    size = "medium",
    srcs = ["test_data_source_utils.py"],
    deps = [
        ":conftest_lib",
        "//lib/utils:data_source_utils",
        "//models/ingest:ingest",
    ],
)

django_py_test(
    name = "test_orchestrator_upsert",
    size = "medium",
    srcs = ["test_orchestrator_upsert.py"],
    deps = [
        ":conftest_lib",
        "//lib/ingest:orchestrator",
        "//models:salary",
        "//models/enums:visa_program",
        "//models/ingest:ingest",
    ],
)

django_py_test(
    name = "test_exception_utils",
    size = "medium",
    srcs = ["test_exception_utils.py"],
    deps = [
        "//lib/utils:exception_utils",
    ],
)

django_py_test(
    name = "test_dol_transform_golden",
    # Golden rebaselined 2026-06-23 from verified transform output (440 annotated
    # non-error cases) after categorizing every drift: 3204 None->value enrichment
    # (dates/employer_id/prevailing_wage_unit), worksite_state full-name->2-letter
    # (normalize_state_code), the resolved PERM/H1B employer-title preference, and
    # the wage-unit annualization fix — ZERO field losses. Regenerate with
    # //scripts/oneoff:regen_dol_golden (it ABORTS if any annotated case now
    # transforms to None — a real regression vs benign drift).
    size = "medium",
    srcs = ["test_dol_transform_golden.py"],
    data = [
        "//tests/data:dol_golden_test_data",
    ],
    deps = [
        ":conftest_lib",
        "//lib/ingest/plugins:dol_perm",
        "//lib/ingest/plugins:dol_lca",
        "//lib/utils:bazel_runfiles",
        "//lib/utils:data_source_utils",
        "//models:salary",
        requirement("pytest-django"),
        requirement("PyYAML"),
    ],
)

django_py_test(
    name = "test_dol_parsing_smoke",
    size = "medium",
    srcs = ["test_dol_parsing_smoke.py"],
    deps = [
        "//lib/ingest:registry",
        "//lib/ingest/plugins:dol_lca",
        "//lib/ingest/plugins:dol_perm",
        "//lib/utils:http_utils",
        "//models/ingest:ingest",
        "//models:salary",
        requirement("openpyxl"),
    ],
    tags = ["smoke", "parsing"],
)

django_py_test(
    name = "test_dol_parsing_comprehensive",
    size = "medium",
    srcs = ["test_dol_parsing_comprehensive.py"],
    deps = [
        "//lib/ingest:registry",
        "//lib/ingest/plugins:dol_lca",
        "//lib/ingest/plugins:dol_perm",
        "//models/ingest:ingest",
        "//models:salary",
    ],
    tags = ["smoke", "parsing", "precommit"],
)

django_py_test(
    name = "test_file_discovery",
    size = "small",
    srcs = ["test_file_discovery.py"],
    deps = [
        "//lib/utils:http_utils",
        "//lib/utils:excel_utils",
        "//scripts/salary:collect_dol_golden_test_data",
        requirement("openpyxl"),
    ],
)

django_py_test(
    name = "test_cluster_utils",
    size = "medium",
    srcs = ["test_cluster_utils.py"],
    deps = [
        "//lib/business/salary:cluster_utils",
    ],
)

django_py_test(
    name = "test_batched_updates_case_insensitive",
    size = "medium",
    srcs = ["test_batched_updates_case_insensitive.py"],
    deps = [
        "//lib/utils:db_utils",
        "//models:salary",
    ],
)

django_py_test(
    name = "test_clustering_cache_fix",
    size = "medium",
    srcs = ["test_clustering_cache_fix.py"],
    deps = [
        "//lib/utils:db_utils",
        "//models:salary",
    ],
)

django_py_test(
    name = "test_job_title_normalization",
    srcs = ["test_job_title_normalization.py"],
    deps = [
        "//models:job_title",
    ],
)

django_py_test(
    name = "test_employer_profile_view",
    size = "medium",
    srcs = ["test_employer_profile_view.py"],
    deps = [
        "//django_config:context_processors",
        "//django_config:urls",
        "//lib/business/salary:common_stats",
        "//lib/business/salary:employer_stats",
        "//models:job_title",
        "//models:salary",
        "//models/enums:visa_program",
        "//webapp:urls",
        "//webapp/views:views",
        "//webapp/views:ads_test",
    ],
)

django_py_test(
    name = "test_employer_renames",
    size = "medium",
    srcs = ["test_employer_renames.py"],
    deps = [
        "//django_config:context_processors",
        "//django_config:urls",
        "//lib/business/salary:employer_renames",
        "//models:salary",
        "//webapp:urls",
        "//webapp/views:views",
    ],
)

django_py_test(
    name = "test_employer_rankings_view",
    size = "medium",
    srcs = ["test_employer_rankings_view.py"],
    deps = [
        "//django_config:context_processors",
        "//django_config:urls",
        "//models:salary",
        "//models/enums:visa_program",
        "//webapp:urls",
        "//webapp/views:views",
        "//webapp/views/employers:rankings",
    ],
)

django_py_test(
    name = "test_visa_program",
    size = "medium",
    srcs = ["test_visa_program.py"],
    deps = [
        "//models/enums:visa_program",
    ],
)

django_py_test(
    name = "test_employer_directory_view",
    size = "medium",
    srcs = ["test_employer_directory_view.py"],
    deps = [
        "//django_config:urls",
        "//django_config:context_processors",
        "//models:salary",
        "//models/enums:visa_program",
        "//webapp:urls",
        "//webapp/views:views",
    ],
)

django_py_test(
    name = "test_single_h1",
    size = "medium",
    srcs = ["test_single_h1.py"],
    deps = [
        "//django_config:urls",
        "//django_config:context_processors",
        "//webapp:urls",
        "//webapp/views:views",
    ],
)

django_py_test(
    name = "test_template_override_reload",
    size = "small",
    srcs = ["test_template_override_reload.py"],
)

django_py_test(
    name = "test_trust_pages",
    size = "medium",
    srcs = ["test_trust_pages.py"],
    deps = [
        "//django_config:urls",
        "//django_config:context_processors",
        "//webapp:urls",
        "//webapp/views:views",
    ],
)

django_py_test(
    name = "test_dataset_schema",
    size = "medium",
    srcs = ["test_dataset_schema.py"],
    deps = [
        "//django_config:urls",
        "//django_config:context_processors",
        "//webapp:urls",
        "//webapp/views:views",
    ],
)

django_py_test(
    name = "test_dashboard_content_depth",
    size = "medium",
    srcs = ["test_dashboard_content_depth.py"],
    deps = [
        "//django_config:urls",
        "//django_config:context_processors",
        "//webapp:urls",
        "//webapp/views:views",
    ],
)

django_py_test(
    name = "test_no_init_in_code_dirs",
    size = "small",
    srcs = ["test_no_init_in_code_dirs.py"],
    data = ["//lib/business/salary:no_init_check"],
)

django_py_test(
    name = "test_debug_safety",
    size = "medium",
    srcs = ["test_debug_safety.py"],
    deps = [
        "//django_config:debug_safety",
    ],
)

django_py_test(
    name = "test_job_title_profile_view",
    size = "medium",
    srcs = ["test_job_title_profile_view.py"],
    deps = [
        "//models/ingest:ingest",
        "//models:salary",
        "//models:job_title",
        "//models/enums:visa_program",
        "//models/ingest:ingest_version",
        "//lib/business/salary:common_stats",
        "//lib/business/salary:job_title_stats",
        "//lib/business/salary:job_title_chart_builder",
        "//scripts/salary:update_job_title_cluster_stats_lib",
        "//django_config:urls",
        "//django_config:context_processors",
        "//webapp:urls",
        "//webapp/views:views",
        requirement("plotly"),
    ],
)

# Refresh pipeline tests (no Django)
django_py_test(
    name = "test_refresh_checkpoint",
    size = "small",
    srcs = ["test_refresh_checkpoint.py"],
    deps = [
        "//scripts/cron/refresh:checkpoint",
    ],
)

django_py_test(
    name = "test_refresh_config",
    size = "small",
    srcs = ["test_refresh_config.py"],
    deps = [
        "//scripts/cron/refresh:config",
    ],
)

django_py_test(
    name = "test_refresh_pipeline",
    size = "small",
    srcs = ["test_refresh_pipeline.py"],
    deps = [
        "//scripts/cron/refresh:checkpoint",
        "//scripts/cron/refresh:config",
        "//scripts/cron/refresh:pipeline",
        "//scripts/cron/refresh:runner",
        # steps.py lazily does `from . import services`; needed in runfiles.
        "//scripts/cron/refresh:services",
    ],
)

django_py_test(
    name = "test_refresh_steps",
    size = "small",
    srcs = ["test_refresh_steps.py"],
    deps = [
        "//scripts/cron/refresh:steps",
        "//scripts/cron/refresh:runner",
        "//scripts/cron/refresh:config",
        "//scripts/cron/refresh:services",
    ],
)

# test_refresh_instance + test_traffic_switch + test_refresh_orchestrate removed
# 2026-06-20 with the AWS/Lightsail orchestrator (instance / traffic_switch /
# orchestrate) they covered (Lightsail retired -> homeserver + Cloudflare).

# New tests from wip/pre-cleanup
django_py_test(
    name = "test_supply",
    srcs = ["test_supply.py"],
    deps = [
        "//lib/business/vqs/supply",
        "//models/enums:country",
    ],
)

django_py_test(
    name = "test_url_utils",
    srcs = ["test_url_utils.py"],
    deps = [
        "//lib/utils:url_utils",
    ],
)

django_py_test(
    name = "test_vqs_regime",
    size = "small",
    srcs = ["test_vqs_regime.py"],
    deps = [
        "//lib/business/vqs:regime",
    ],
)

django_py_test(
    name = "test_vqs_metrics",
    size = "small",
    srcs = ["test_vqs_metrics.py"],
    deps = [
        "//lib/business/vqs:metric_config",
    ],
)

django_py_test(
    name = "test_vqs_direction_metrics",
    size = "small",
    srcs = ["test_vqs_direction_metrics.py"],
    deps = [
        "//lib/business/vqs:direction_metrics",
    ],
)

django_py_test(
    name = "test_vqs_gbm_params",
    size = "small",
    srcs = ["test_vqs_gbm_params.py"],
    deps = [
        "//lib/business/vqs:gbm_expert",
    ],
)

django_py_test(
    name = "test_vqs_interval_coverage",
    size = "small",
    srcs = ["test_vqs_interval_coverage.py"],
    deps = [
        "//lib/business/vqs:interval_coverage",
    ],
)

django_py_test(
    name = "test_vqs_reporting",
    size = "small",
    srcs = ["test_vqs_reporting.py"],
    deps = [
        "//lib/business/vqs:accuracy_metrics",
        "//lib/business/vqs:reporting",
        "//models:bulletin",
        "//models:visa_cutoff_date",
        "//models:vqs",
        "//models/enums:action_type",
        "//models/enums:country",
        "//models/enums:visa_category",
    ],
)

django_py_test(
    name = "test_prediction_audit_fixes",
    size = "medium",
    srcs = ["test_prediction_audit_fixes.py"],
    deps = [
        "//lib/business/vqs:accuracy_metrics",
        "//lib/business/vqs:aggregator",
        "//lib/business/vqs:data_cache",
        "//lib/business/vqs:demand",
        "//lib/business/vqs:fy_utilization",
        "//lib/business/vqs:gbm_expert",
        "//lib/business/vqs:queue_snapshot",
        "//lib/business/vqs:metric_config",
        "//lib/business/vqs:prediction_loader",
        "//lib/business/vqs:seasonal_predictor",
        "//lib/business/vqs/supply",
        "//models:bulletin",
        "//models:visa_cutoff_date",
        "//models:vqs",
        "//models/enums:action_type",
        "//models/enums:country",
        "//scripts:publish_predictions",
    ],
)

django_py_test(
    name = "test_data_cache",
    size = "small",
    srcs = ["test_data_cache.py"],
    deps = [
        "//lib/business/vqs:data_cache",
        # data_cache lazily imports models.bulletin / models.visa_cutoff_date inside
        # its functions, so the bulletin enum chain isn't picked up statically.
        "//models/enums:action_type",
        "//models/enums:country",
        "//models/enums:employment_preference",
        "//models/enums:family_preference",
        "//models/enums:visa_category",
    ],
)

django_py_test(
    name = "test_solver_regime_display",
    size = "medium",
    srcs = ["test_solver_regime_display.py"],
    deps = [
        "//lib/business/vqs:solver",
        "//lib/business/vqs:regime",
        "//lib/business/vqs:expert_pool",
    ],
)

django_py_test(
    name = "test_profile_slug_redirects",
    size = "medium",
    srcs = ["test_profile_slug_redirects.py"],
    deps = [
        "//django_config:context_processors",
        "//django_config:urls",
        "//lib/business/salary:job_title_stats",
        "//models:job_title",
        "//models:salary",
        "//webapp/views/employers:profile",
        "//webapp/views/job_titles:profile",
        "//webapp/views/seo:sitemaps",
    ],
)

django_py_test(
    name = "test_similar_titles",
    size = "medium",
    srcs = ["test_similar_titles.py"],
    deps = [
        "//django_config:context_processors",
        "//django_config:urls",
        "//lib/business/salary:job_title_stats",
        "//lib/business/salary:similar_titles",
        "//models:job_title",
        "//webapp/views/job_titles:profile",
    ],
)

django_py_test(
    name = "test_populate_job_title_slugs_refresh",
    size = "medium",
    srcs = ["test_populate_job_title_slugs_refresh.py"],
    deps = [
        "//models:job_title",
        "//scripts/salary:populate_job_title_slugs_lib",
    ],
)

django_py_test(
    name = "test_robots_noncanonical_host",
    size = "medium",
    srcs = ["test_robots_noncanonical_host.py"],
    deps = [
        "//django_config:urls",
        "//webapp/views/seo:sitemaps",
    ],
)

django_py_test(
    name = "test_sitemap_lastmod",
    size = "medium",
    srcs = ["test_sitemap_lastmod.py"],
    deps = [
        "//django_config:urls",
        "//models:bulletin",
        "//models:job_title",
        "//models:salary",
        "//webapp/views/seo:sitemaps",
    ],
)

django_py_test(
    name = "test_priority_date_landing",
    size = "medium",
    srcs = ["test_priority_date_landing.py"],
    deps = [
        "//django_config:context_processors",
        "//django_config:urls",
        "//models:bulletin",
        "//models:visa_cutoff_date",
        "//models/enums:action_type",
        "//models/enums:country",
        "//webapp:urls",
        "//webapp/views/seo:sitemaps",
        "//webapp/views:views",
        requirement("pytest-django"),
    ],
)

django_py_test(
    name = "test_spanish_cluster",
    size = "medium",
    srcs = ["test_spanish_cluster.py"],
    deps = [
        "//django_config:context_processors",
        "//django_config:urls",
        "//models:bulletin",
        "//models:visa_cutoff_date",
        "//models/enums:action_type",
        "//models/enums:country",
        "//webapp:urls",
        "//webapp/views:views",
        requirement("pytest-django"),
    ],
)

django_py_test(
    name = "test_forecast_accuracy_claim_scope",
    size = "medium",
    srcs = ["test_forecast_accuracy_claim_scope.py"],
    deps = [
        "//django_config:context_processors",
        "//django_config:urls",
        "//webapp:urls",
        "//webapp/views:views",
        requirement("pytest-django"),
    ],
)

django_py_test(
    name = "test_priority_date_calculator",
    size = "medium",
    srcs = ["test_priority_date_calculator.py"],
    deps = [
        "//django_config:context_processors",
        "//django_config:urls",
        "//models:bulletin",
        "//models:visa_cutoff_date",
        "//models/enums:action_type",
        "//models/enums:country",
        "//webapp:urls",
        "//webapp/views:views",
        requirement("pytest-django"),
    ],
)

django_py_test(
    name = "test_h1b_sponsors_landing",
    size = "medium",
    srcs = ["test_h1b_sponsors_landing.py"],
    deps = [
        "//django_config:context_processors",
        "//django_config:urls",
        "//models:job_title",
        "//models:salary",
        "//models/enums:visa_program",
        "//webapp:urls",
        "//webapp/views:views",
        requirement("pytest-django"),
    ],
)

django_py_test(
    name = "test_occupation_salary",
    size = "medium",
    srcs = ["test_occupation_salary.py"],
    deps = [
        "//django_config:context_processors",
        "//lib/business/i129:pay_comparison",
        "//django_config:urls",
        "//models:salary",
        "//models/enums:visa_program",
        "//webapp:urls",
        "//webapp/views:views",
        requirement("pytest-django"),
    ],
)

django_py_test(
    name = "test_h1b_sponsors_state_landing",
    size = "medium",
    srcs = ["test_h1b_sponsors_state_landing.py"],
    deps = [
        "//django_config:context_processors",
        "//django_config:urls",
        "//models:job_title",
        "//models:salary",
        "//models/enums:visa_program",
        "//webapp:urls",
        "//webapp/views:views",
        requirement("pytest-django"),
    ],
)

django_py_test(
    name = "test_h1b_salary_pair_landing",
    size = "medium",
    srcs = ["test_h1b_salary_pair_landing.py"],
    deps = [
        "//django_config:context_processors",
        "//django_config:urls",
        "//models:job_title",
        "//models:salary",
        "//models/enums:visa_program",
        "//webapp:urls",
        "//webapp/views:views",
        requirement("pytest-django"),
    ],
)

django_py_test(
    name = "test_h1b_lottery",
    size = "medium",
    srcs = ["test_h1b_lottery.py"],
    deps = [
        "//django_config:context_processors",
        "//django_config:urls",
        "//lib/business/i129:lottery_season",
        "//models:i129",
        "//webapp:urls",
        "//webapp/views:views",
        "//webapp/views/seo:sitemaps",
        requirement("pytest-django"),
    ],
)

django_py_test(
    name = "test_priority_date_rollup",
    size = "medium",
    srcs = ["test_priority_date_rollup.py"],
    deps = [
        "//django_config:context_processors",
        "//django_config:urls",
        "//models:bulletin",
        "//models:visa_cutoff_date",
        "//models/enums:action_type",
        "//models/enums:country",
        "//webapp:urls",
        "//webapp/views:views",
        requirement("pytest-django"),
    ],
)

django_py_test(
    name = "test_retention_banner",
    size = "medium",
    srcs = ["test_retention_banner.py"],
    # The anchor tests read rendered markup, so a template edit must invalidate
    # this target — without it bazel reports a cached PASS over changed templates.
    data = ["//webapp:templates"],
    deps = [
        "//django_config:context_processors",
        "//django_config:urls",
        "//models:bulletin",
        "//models:visa_cutoff_date",
        "//models:vqs",
        "//models/enums:action_type",
        "//models/enums:country",
        "//webapp:urls",
        "//webapp/views:views",
        "//webapp/views/bulletin:retention",
        requirement("pytest-django"),
    ],
)

django_py_test(
    name = "test_prediction_month_forecast",
    size = "medium",
    srcs = ["test_prediction_month_forecast.py"],
    deps = [
        "//django_config:context_processors",
        "//django_config:urls",
        "//models:bulletin",
        "//models:visa_cutoff_date",
        "//models:vqs",
        "//models/enums:action_type",
        "//models/enums:country",
        "//webapp:urls",
        "//webapp/views:views",
        "//webapp/views:prediction_views",
        requirement("pytest-django"),
    ],
)

django_py_test(
    name = "test_eb5_series_label",
    size = "medium",
    srcs = ["test_eb5_series_label.py"],
    data = ["//webapp:templates"],
    deps = [
        "//django_config:context_processors",
        "//django_config:urls",
        "//lib/business/bulletin:eb_series",
        "//lib/business/vqs:accuracy_surfacing",
        "//lib/business/vqs:data_cache",
        "//models:bulletin",
        "//models:visa_cutoff_date",
        "//models:vqs",
        "//models/enums:action_type",
        "//models/enums:country",
        "//webapp:urls",
        "//webapp/views:views",
        "//webapp/views:prediction_views",
        requirement("pytest-django"),
    ],
)

django_py_test(
    name = "test_october_reset",
    size = "medium",
    srcs = ["test_october_reset.py"],
    deps = [
        "//lib/business/vqs:data_cache",
        "//lib/business/vqs:october_reset",
        "//models:bulletin",
        "//models:visa_cutoff_date",
        "//models/enums:country",
        requirement("pytest-django"),
    ],
)

django_py_test(
    name = "test_published_floor",
    size = "medium",
    srcs = ["test_published_floor.py"],
    deps = [
        "//lib/business/vqs:data_cache",
        "//lib/business/vqs:october_reset",
        "//models:bulletin",
        "//models:published_floor",
        "//models:visa_cutoff_date",
        "//models/enums:country",
        requirement("pytest-django"),
    ],
)

django_py_test(
    name = "test_i129_plugin",
    size = "medium",
    srcs = ["test_i129_plugin.py"],
    deps = [
        "//lib/ingest/plugins:uscis_i129",
        "//models:i129",
        "//models/enums:visa_program",
        "//models/ingest:enums",
    ],
)

django_py_test(
    name = "test_uscis_datahub_plugin",
    size = "medium",
    srcs = ["test_uscis_datahub_plugin.py"],
    deps = [
        "//lib/ingest/plugins:uscis_datahub",
        "//models:uscis_employer",
        requirement("pytest-django"),
        requirement("requests"),
    ],
)

django_py_test(
    name = "test_i129_pay_comparison",
    size = "medium",
    srcs = ["test_i129_pay_comparison.py"],
    deps = [
        "//lib/business/i129:pay_comparison",
        "//lib/business/salary:soc_occupations",
        "//models:i129",
        "//models:salary",
        "//models/enums:case_status",
        "//models/enums:visa_program",
        requirement("pytest-django"),
    ],
)

# No DB: canned probe results exercise the pass/fail verdict directly.
django_py_test(
    name = "test_warm_occupations_probe",
    size = "small",
    srcs = ["test_warm_occupations_probe.py"],
    deps = [
        "//django_config:cache_utils",
        "//scripts/salary:warm_occupations_lib",
    ],
)

django_py_test(
    name = "test_i129_demographic_pay",
    size = "medium",
    srcs = ["test_i129_demographic_pay.py"],
    deps = [
        "//lib/business/i129:demographic_pay",
        "//models:i129",
        "//models:salary",
        requirement("pytest-django"),
    ],
)

django_py_test(
    name = "test_i129_demographic_pay_panel",
    size = "medium",
    srcs = ["test_i129_demographic_pay_panel.py"],
    data = [
        "//webapp:templates",
    ],
    deps = [
        "//lib/business/i129:demographic_pay",
        "//lib/business/i129:demographic_pay_panel",
        "//models:i129",
        "//models:salary",
        requirement("pytest-django"),
    ],
)

django_py_test(
    name = "test_i129_employer_linker",
    size = "medium",
    srcs = ["test_i129_employer_linker.py"],
    deps = [
        "//lib/business/i129:employer_linker",
        "//models:i129",
        "//models:salary",
        "//models:uscis_employer",
        requirement("pytest-django"),
    ],
)

django_py_test(
    name = "test_i129_approval_stats",
    size = "medium",
    srcs = ["test_i129_approval_stats.py"],
    deps = [
        "//lib/business/i129:approval_stats",
        "//models:salary",
        "//models:uscis_employer",
        requirement("pytest-django"),
    ],
)


django_py_test(
    name = "test_dashboard_flat_horizon",
    size = "medium",
    srcs = ["test_dashboard_flat_horizon.py"],
    deps = [
        "//webapp/views:views",
        "//models:visa_cutoff_date",
        "//models:bulletin",
        "//models/enums:visa_category",
        "//models/enums:action_type",
        "//models/enums:country",
        "//django_config:urls",
        "//webapp:urls",
    ],
)

django_py_test(
    name = "test_dashboard_published_horizons",
    size = "medium",
    srcs = ["test_dashboard_published_horizons.py"],
    data = [
        "//webapp:templates",
    ],
    deps = [
        "//webapp/views:views",
        "//lib/business/vqs:prediction_loader",
        "//scripts:publish_predictions_lib",
        "//models/enums:country",
        "//models/enums:action_type",
        "//django_config:urls",
        "//webapp:urls",
    ],
)

django_py_test(
    name = "test_median_cards_show_the_median",
    size = "medium",
    srcs = ["test_median_cards_show_the_median.py"],
    data = [
        "//webapp:templates",
    ],
    deps = [
        "//django_config:urls",
        "//lib/business/salary:common_stats",
        "//lib/business/salary:job_title_stats",
        "//lib/business/salary:market_overview",
        "//models:salary",
        "//models/enums:visa_program",
        "//webapp:urls",
        "//webapp/views:views",
        requirement("pytest-django"),
    ],
)

django_py_test(
    name = "test_current_cutoff_state",
    size = "medium",
    srcs = ["test_current_cutoff_state.py"],
    deps = [
        "//lib/business/bulletin:cutoff_data_aggregator",
        "//webapp/views:views",
        "//models:visa_cutoff_date",
        "//models:bulletin",
        "//models/enums:visa_category",
        "//models/enums:country",
        "//django_config:urls",
        "//webapp:urls",
    ],
)

# Back-ported from the release branches (2026-08-05): these cover the stable
# canonical prediction URL and the accuracy-rollup surface, which were authored
# on staging/prod and never had a target here.

django_py_test(
    name = "test_stable_prediction_url",
    size = "medium",
    srcs = ["test_stable_prediction_url.py"],
    deps = [
        "//django_config:context_processors",
        "//django_config:urls",
        "//models:bulletin",
        "//models:visa_cutoff_date",
        "//models:vqs",
        "//models/enums:action_type",
        "//models/enums:country",
        "//webapp:urls",
        "//webapp/views:views",
        "//webapp/views:prediction_views",
        "//webapp/views/seo:sitemaps",
        requirement("pytest-django"),
    ],
)

django_py_test(
    name = "test_prediction_detail_structured_data",
    size = "medium",
    srcs = ["test_prediction_detail_structured_data.py"],
    deps = [
        "//django_config:context_processors",
        "//django_config:urls",
        "//models:bulletin",
        "//models:visa_cutoff_date",
        "//models/enums:action_type",
        "//models/enums:country",
        "//webapp:urls",
        "//webapp/views:views",
        "//webapp/views:prediction_views",
        requirement("pytest-django"),
    ],
)

django_py_test(
    name = "test_accuracy_surfacing",
    size = "medium",
    srcs = ["test_accuracy_surfacing.py"],
    deps = [
        "//lib/business/vqs:accuracy_metrics",
        "//lib/business/vqs:accuracy_surfacing",
        "//models/enums:country",
        requirement("pytest-django"),
    ],
)

django_py_test(
    name = "test_accuracy_recap_surfacing",
    size = "medium",
    srcs = ["test_accuracy_recap_surfacing.py"],
    data = ["//webapp:templates"],
    deps = [
        "//django_config:context_processors",
        "//django_config:urls",
        "//lib/business/vqs:accuracy_surfacing",
        "//lib/business/vqs:prediction_loader",
        "//models:bulletin",
        "//models:visa_cutoff_date",
        "//models:vqs",
        "//models/enums:action_type",
        "//models/enums:country",
        "//webapp:urls",
        "//webapp/views:prediction_views",
        "//webapp/views:views",
        "//webapp/views/seo:sitemaps",
        requirement("pytest-django"),
    ],
)

django_py_test(
    name = "test_index_declarations",
    size = "medium",
    srcs = ["test_index_declarations.py"],
    deps = [
        "//lib/utils:index_audit",
        "//models:salary",
        requirement("pytest_django"),
    ],
)

django_py_test(
    name = "test_employer_index_depth_cap",
    size = "medium",
    srcs = ["test_employer_index_depth_cap.py"],
    deps = [
        "//django_config:urls",
        "//django_config:context_processors",
        "//lib/utils:pagination",
        "//models:salary",
        "//models/enums:visa_program",
        "//webapp:urls",
        "//webapp/views:views",
    ],
)

# The origin fetch (ssh -> docker exec -> wget with an explicit Host:) was hand-assembled
# ~35 times in one week, three levels of shell deep, where a space in the header or a `?`
# in the path is lost silently. `scripts/origin_check.py` quotes it once; this pins that.
pytest_py_test(
    name = "test_origin_check",
    size = "small",
    srcs = ["test_origin_check.py"],
    data = ["//scripts:toplevel_python_sources"],
)

# The monthly pre-drop check of the next-month forecast page: a wrong baseline cell
# or a forecast behind its bulletin is a finding, a correct page is clean.
pytest_py_test(
    name = "test_check_forecast_page",
    size = "small",
    srcs = ["test_check_forecast_page.py"],
    data = ["//scripts:toplevel_python_sources"],
)

django_py_test(
    name = "test_statement_timeout",
    srcs = ["test_statement_timeout.py"],
    deps = [
        requirement("pytest_django"),
    ],
)

django_py_test(
    name = "test_precomputed_profiles",
    size = "medium",
    srcs = ["test_precomputed_profiles.py"],
    deps = [
        "//models:salary",
        "//models:job_title",
        "//models/enums:visa_program",
        "//lib/business/salary:common_stats",
        "//lib/business/salary:h1b_salary_pair",
        "//lib/business/salary:h1b_sponsors",
        "//lib/business/salary:market_overview",
        "//lib/business/salary:job_title_stats",
        "//lib/business/salary:precomputed_profiles",
        "//scripts/cache:warm_profiles_lib",
        "//lib/utils:location_utils",
        "//webapp/views/employers:profile",
        "//webapp/views/salary:by_state",
        "//webapp:urls",
        "//webapp/views:views",
        "//django_config:urls",
    ],
)

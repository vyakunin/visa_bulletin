"""Tests for the post-ingest VQS reporting hook.

Regression cover for two defects in the hook:
- a dangling import silently disabled it: the orchestrator imports
  `lib.business.vqs.reporting` lazily, inside a try/except that only logs a
  warning, so an ImportError broke it on every ingest without failing anything;
- it scored a live solver re-run instead of the published forecast. For the
  December 2026 bulletin that printed 6/12 interval coverage, while the forecast
  readers saw contained the actual date in all 12 of those intervals.
"""

from datetime import date

from tests.django_setup import setup_django_for_tests

setup_django_for_tests()

from django.test import TestCase

from lib.business.vqs.accuracy_metrics import (
    BulletinAccuracyRow,
    compute_bulletin_accuracy_summary,
)
from lib.business.vqs.reporting import (
    published_forecast_rows,
    run_post_ingest_evaluation,
)
from models.bulletin import Bulletin
from models.enums.action_type import ActionType
from models.enums.country import Country
from models.enums.visa_category import VisaCategory
from models.visa_cutoff_date import VisaCutoffDate
from models.vqs import PredictedBulletin, PredictedCutoff


def _row(
    visa_class: str = "2nd",
    country: int = 1,
    error_days: int | None = 10,
    action_type: str = "final_action",
) -> BulletinAccuracyRow:
    return BulletinAccuracyRow(
        bulletin_date=date(2026, 8, 1),
        visa_class=visa_class,
        country=country,
        action_type=action_type,
        predicted_cutoff=date(2024, 8, 1),
        actual_cutoff=date(2024, 8, 11),
        error_days=error_days,
    )


class TestReportingHookImports:
    """The hook must be importable -- this is the bug that shipped."""

    def test_reporting_module_imports(self):
        # Regression: `compute_bulletin_accuracy_summary` was imported here but
        # never defined in accuracy_metrics, so this import raised ImportError
        # on every post-ingest run.
        assert callable(run_post_ingest_evaluation)


class TestBulletinAccuracySummary:
    def test_empty_rows_give_null_metrics_not_crash(self):
        summary = compute_bulletin_accuracy_summary([])
        assert summary["overall"]["count"] == 0
        assert summary["overall"]["mean_error_days"] is None
        assert summary["overall"]["mean_abs_error_days"] is None

    def test_mae_uses_absolute_error_signed_mean_does_not(self):
        # +30 and -30 cancel in the signed mean but not in MAE.
        rows = [_row(error_days=30), _row(error_days=-30)]
        summary = compute_bulletin_accuracy_summary(rows)
        assert summary["overall"]["mean_error_days"] == 0.0
        assert summary["overall"]["mean_abs_error_days"] == 30.0
        assert summary["overall"]["count"] == 2

    def test_rows_without_a_prediction_are_excluded(self):
        rows = [_row(error_days=10), _row(error_days=None)]
        summary = compute_bulletin_accuracy_summary(rows)
        assert summary["overall"]["count"] == 1
        assert summary["overall"]["mean_abs_error_days"] == 10.0

    def test_eb4_excluded_by_default_as_policy_driven(self):
        rows = [_row(visa_class="2nd", error_days=10), _row(visa_class="4th", error_days=200)]
        summary = compute_bulletin_accuracy_summary(rows)
        assert summary["overall"]["count"] == 1
        assert summary["overall"]["mean_abs_error_days"] == 10.0

        keep = compute_bulletin_accuracy_summary(rows, exclude_eb4=False)
        assert keep["overall"]["count"] == 2

    def test_by_series_breakdown_is_keyed_like_ci_coverage(self):
        rows = [
            _row(visa_class="2nd", country=1, error_days=10),
            _row(visa_class="2nd", country=1, error_days=20),
            _row(visa_class="3rd", country=2, error_days=-40),
        ]
        summary = compute_bulletin_accuracy_summary(rows)
        assert summary["by_series"]["2nd/1"]["count"] == 2
        assert summary["by_series"]["2nd/1"]["mean_abs_error_days"] == 15.0
        assert summary["by_series"]["3rd/2"]["mean_abs_error_days"] == 40.0


MONTH = date(2026, 12, 1)
FA = ActionType.FINAL_ACTION.value


class TestPublishedForecastIsScored(TestCase):
    """The report scores the stored, published forecast and its stored interval."""

    def setUp(self):
        self.bulletin = Bulletin.objects.create(publication_date=MONTH)
        older = PredictedBulletin.objects.create(
            target_bulletin_month=MONTH, prediction_date=date(2026, 9, 30)
        )
        self.published = PredictedBulletin.objects.create(
            target_bulletin_month=MONTH, prediction_date=date(2026, 11, 30)
        )
        # The older, longer-horizon forecast misses badly; it must not be scored.
        self._predict(older, "2nd", Country.INDIA, date(2010, 1, 1))

    def _actual(self, label, country, cutoff=None, *, current=False, unavailable=False):
        VisaCutoffDate.objects.create(
            bulletin=self.bulletin,
            visa_category=VisaCategory.EMPLOYMENT_BASED,
            visa_class=label,
            action_type=FA,
            country=country.value,
            cutoff_value="C" if current else "U" if unavailable else "01JAN20",
            cutoff_date=cutoff,
            is_current=current,
            is_unavailable=unavailable,
        )

    def _predict(self, pb, series, country, predicted, low=None, high=None):
        PredictedCutoff.objects.create(
            bulletin=pb,
            visa_class=series,
            country=country.value,
            action_type=FA,
            predicted_date=predicted,
            confidence_low=low,
            confidence_high=high,
            model_name="test",
            movement_probability=0.5,
            expert_predictions={},
        )

    def test_scores_the_newest_stored_forecast_and_its_interval(self):
        self._actual("2nd", Country.INDIA, date(2013, 12, 1))
        self._predict(
            self.published, "2nd", Country.INDIA, date(2013, 11, 18),
            low=date(2013, 11, 1), high=date(2014, 1, 1),
        )

        rows = published_forecast_rows(MONTH)

        assert len(rows) == 1
        assert rows[0].predicted_cutoff == date(2013, 11, 18)
        assert rows[0].error_days == 13  # actual is later: positive bias
        assert rows[0].confidence_low == date(2013, 11, 1)

    def test_eb5_unreserved_heading_is_scored_as_5th(self):
        self._actual(
            "5th Unreserved (including C5, T5, I5, R5, NU, RU)", Country.INDIA, date(2022, 5, 1)
        )
        self._predict(self.published, "5th", Country.INDIA, date(2022, 4, 1))

        rows = published_forecast_rows(MONTH)

        assert [(r.visa_class, r.error_days) for r in rows] == [("5th", 30)]

    def test_eb4_set_asides_current_and_unavailable_are_not_scored(self):
        self._actual("4th", Country.INDIA, date(2021, 1, 1))
        self._predict(self.published, "4th", Country.INDIA, date(2020, 1, 1))
        self._actual("5th Set Aside: Rural (20%, including NR, RR)", Country.CHINA, date(2019, 1, 1))
        self._predict(self.published, "5th", Country.CHINA, date(2018, 1, 1))
        self._actual("1st", Country.ALL, current=True)
        self._predict(self.published, "1st", Country.ALL, date(2026, 11, 1))
        self._actual("3rd", Country.INDIA, unavailable=True)
        self._predict(self.published, "3rd", Country.INDIA, date(2013, 1, 1))

        assert published_forecast_rows(MONTH) == []

    def test_report_logs_coverage_of_the_published_interval(self):
        self._actual("2nd", Country.INDIA, date(2013, 12, 1))
        self._predict(
            self.published, "2nd", Country.INDIA, date(2013, 11, 18),
            low=date(2013, 11, 1), high=date(2014, 1, 1),
        )
        self._actual("2nd", Country.CHINA, date(2021, 9, 1))
        self._predict(
            self.published, "2nd", Country.CHINA, date(2021, 7, 1),
            low=date(2021, 6, 1), high=date(2021, 8, 1),
        )

        with self.assertLogs("lib.business.vqs.reporting", level="INFO") as logs:
            run_post_ingest_evaluation(MONTH)

        text = "\n".join(logs.output)
        assert "CI Coverage:   50.0% (1/2)" in text
        assert "n=2" in text

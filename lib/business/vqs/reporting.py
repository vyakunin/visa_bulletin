"""VQS Automated Reporting Module.

Scores the forecast that was PUBLISHED for a newly ingested bulletin: the stored
PredictedBulletin and its calibrated interval, as the analysis post and the
spaghetti chart do. A solver re-run is not what readers saw, and its raw
expert-spread interval is centred before the solver's final adjustment.
"""

import logging
from datetime import date

from lib.business.bulletin.eb_series import series_key_for_label
from lib.business.vqs.accuracy_metrics import (
    BulletinAccuracyRow,
    compute_bulletin_accuracy_summary,
    compute_ci_coverage,
)
from models.bulletin import Bulletin
from models.enums.visa_category import VisaCategory
from models.vqs import PredictedBulletin

logger = logging.getLogger(__name__)

# EB-4 is policy-driven (religious-worker sunsets), so the report scores EB1-3,5.
SCORED_SERIES = ("1st", "2nd", "3rd", "5th")


def published_forecast_rows(bulletin_date: date) -> list[BulletinAccuracyRow]:
    """One row per published EB1-3,5 cutoff whose actual is a real date.

    The forecast is the newest stored PredictedBulletin for the month. A Current
    or Unavailable actual has no date to score against, so it gets no row.
    """
    bulletin = Bulletin.objects.filter(publication_date=bulletin_date).first()
    prediction = (
        PredictedBulletin.objects.filter(target_bulletin_month=bulletin_date)
        .order_by("-prediction_date")
        .first()
    )
    if bulletin is None or prediction is None:
        return []

    actuals: dict[tuple[str, int, str], date] = {}
    for c in bulletin.cutoff_dates.filter(
        visa_category=VisaCategory.EMPLOYMENT_BASED,
        is_current=False,
        is_unavailable=False,
        cutoff_date__isnull=False,
    ):
        series = series_key_for_label(c.visa_class)
        if series in SCORED_SERIES:
            actuals[(series, c.country, c.action_type)] = c.cutoff_date

    rows: list[BulletinAccuracyRow] = []
    for p in prediction.cutoffs.filter(
        visa_class__in=SCORED_SERIES, predicted_date__isnull=False
    ):
        actual = actuals.get((p.visa_class, p.country, p.action_type))
        if actual is None:
            continue
        rows.append(
            BulletinAccuracyRow(
                bulletin_date=bulletin_date,
                visa_class=p.visa_class,
                country=p.country,
                action_type=p.action_type,
                predicted_cutoff=p.predicted_date,
                actual_cutoff=actual,
                error_days=(actual - p.predicted_date).days,
                confidence_low=p.confidence_low,
                confidence_high=p.confidence_high,
            )
        )
    return rows


def run_post_ingest_evaluation(bulletin_date: date):
    """Log accuracy and interval coverage of the published forecast for a new bulletin."""
    logger.info(f"Triggering VQS evaluation for bulletin: {bulletin_date}")

    try:
        rows = published_forecast_rows(bulletin_date)

        if not rows:
            logger.warning(
                f"No published EB1-3,5 forecast with a dated actual for {bulletin_date}"
            )
            return

        ci_result = compute_ci_coverage(rows)
        overall = compute_bulletin_accuracy_summary(rows)["overall"]

        logger.info("VQS Automated Report (published forecast):")
        logger.info(f"  Bulletin: {bulletin_date}")
        logger.info(
            f"  MAE (EB1-3,5): {overall['mean_abs_error_days']:.1f} days "
            f"(bias {overall['mean_error_days']:+.1f}, n={overall['count']})"
        )
        logger.info(
            f"  CI Coverage:   {ci_result.coverage_rate * 100:.1f}% "
            f"({ci_result.hits}/{ci_result.total_with_ci})"
        )

    except Exception as e:
        logger.error(f"Failed to run VQS evaluation: {e}", exc_info=True)

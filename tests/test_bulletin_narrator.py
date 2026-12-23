"""Tests for blog bulletin narrator helpers (horizon selection matches publish_predictions)."""

from datetime import date

from tests.django_setup import setup_django_for_tests

setup_django_for_tests()

import unittest

from lib.business.blog.bulletin_narrator import (
    PRIORITY_SERIES,
    BulletinNarrator,
    horizon_months_from_knowledge,
)


class TestHorizonMonthsFromKnowledge(unittest.TestCase):
    """Matches scripts/publish_predictions horizon_m calculation."""

    def test_one_month_ahead(self):
        self.assertEqual(
            horizon_months_from_knowledge(date(2026, 5, 1), date(2026, 4, 15)),
            1,
        )

    def test_six_months_ahead(self):
        self.assertEqual(
            horizon_months_from_knowledge(date(2026, 5, 1), date(2025, 11, 20)),
            6,
        )

    def test_same_calendar_month_is_zero(self):
        self.assertEqual(
            horizon_months_from_knowledge(date(2026, 5, 1), date(2026, 5, 31)),
            0,
        )


class TestOutlookUnavailable(unittest.TestCase):
    """Future Outlook must render an Unavailable series without a stale cutoff date.

    Regression: India EB-2 went Unavailable but the model persisted its last
    pre-Unavailable cutoff, rendering "Advancing — Next predicted cutoff: 01 Sep
    2013". Unavailable series must carry predicted_date=None + an unavailable flag.
    """

    def test_unavailable_series_has_no_predicted_date(self):
        unavailable = {
            "label": "EB-2 India", "visa_class": "2nd", "country": 3,
            "predicted_date": None, "unavailable": True,
            "regime_label": "Unavailable", "regime_badge_class": "secondary",
        }
        normal = {
            "label": "EB-3 India", "visa_class": "3rd", "country": 3,
            "predicted_date": date(2014, 1, 31), "regime": "advancing",
            "regime_label": "Advancing", "regime_badge_class": "success",
        }
        outlook = BulletinNarrator()._generate_outlook_from_predictions(
            [unavailable, normal], historical_pace=[]
        )
        by_label = {o["label"]: o for o in outlook["series_outlooks"]}

        self.assertTrue(by_label["EB-2 India"]["unavailable"])
        self.assertIsNone(by_label["EB-2 India"]["predicted_date"])
        self.assertEqual(by_label["EB-2 India"]["regime_label"], "Unavailable")

        self.assertEqual(by_label["EB-3 India"]["predicted_date"], date(2014, 1, 31))
        self.assertFalse(by_label["EB-3 India"].get("unavailable", False))


class _FakeCutoff:
    def __init__(self, visa_class, country, cutoff_date=None, is_current=False, is_unavailable=False):
        self.visa_class = visa_class
        self.country = country
        self.cutoff_date = cutoff_date
        self.is_current = is_current
        self.is_unavailable = is_unavailable
        self.action_type = "final_action"


class _FakeQS:
    def __init__(self, rows):
        self._rows = rows

    def all(self):
        return self._rows

    def filter(self, **kwargs):
        at = kwargs.get("action_type")
        return [r for r in self._rows if at is None or r.action_type == at]


class _FakeBulletin:
    def __init__(self, rows):
        self.cutoff_dates = _FakeQS(rows)


class TestMovementsStateTransitions(unittest.TestCase):
    """Key Movements must report Unavailable/Current transitions, not drop them.

    Regression: India EB-2 going from a real cutoff to Unavailable (July 2026) was
    silently omitted because the analyzer only reported date→date moves.
    """

    def test_date_to_unavailable_is_reported(self):
        prev = _FakeBulletin([_FakeCutoff("2nd", 3, cutoff_date=date(2013, 9, 1))])
        curr = _FakeBulletin([_FakeCutoff("2nd", 3, is_unavailable=True)])
        mv = BulletinNarrator()._analyze_movements(curr, prev)
        emp = " ".join(mv["employment"])
        self.assertIn("Unavailable", emp)
        self.assertIn("EB-2 India", emp)
        self.assertIn("01 Sep 2013", emp)

    def test_normal_advance_still_reported(self):
        prev = _FakeBulletin([_FakeCutoff("3rd", 3, cutoff_date=date(2013, 12, 15))])
        curr = _FakeBulletin([_FakeCutoff("3rd", 3, cutoff_date=date(2014, 1, 1))])
        mv = BulletinNarrator()._analyze_movements(curr, prev)
        self.assertTrue(any("advanced by 17 days" in m for m in mv["employment"]))


class TestFamilyMovements(unittest.TestCase):
    """Family-Sponsored movement must be analyzed (was hardcoded 'no movement').

    Country 1=All, 2=China, 4=Mexico. China folds into All when it matches;
    Mexico is reported separately when it diverges.
    """

    def test_family_all_areas_and_diverging_country(self):
        prev = _FakeBulletin([
            _FakeCutoff("F1", 1, cutoff_date=date(2017, 9, 1)),   # All
            _FakeCutoff("F1", 2, cutoff_date=date(2017, 9, 1)),   # China == All
            _FakeCutoff("F1", 4, cutoff_date=date(2001, 5, 1)),   # Mexico diverges
        ])
        curr = _FakeBulletin([
            _FakeCutoff("F1", 1, cutoff_date=date(2018, 2, 1)),   # All advanced
            _FakeCutoff("F1", 2, cutoff_date=date(2018, 2, 1)),   # China still == All
            _FakeCutoff("F1", 4, cutoff_date=date(2001, 6, 1)),   # Mexico advanced
        ])
        fam = " ".join(BulletinNarrator()._analyze_movements(curr, prev)["family"])
        self.assertIn("F1 (All Areas)", fam)
        self.assertIn("F1 Mexico", fam)
        self.assertNotIn("F1 China", fam)  # folded into All Areas

    def test_family_quiet_month_reports_nothing(self):
        prev = _FakeBulletin([_FakeCutoff("F2A", 1, cutoff_date=date(2025, 1, 1))])
        curr = _FakeBulletin([_FakeCutoff("F2A", 1, cutoff_date=date(2025, 1, 1))])
        self.assertEqual(BulletinNarrator()._analyze_movements(curr, prev)["family"], [])


class _FakePredCutoff:
    def __init__(self, visa_class, country, predicted_date):
        self.visa_class = visa_class
        self.country = country
        self.action_type = "final_action"
        self.predicted_date = predicted_date
        self.expert_predictions = {}


class _FakePrediction:
    def __init__(self, rows):
        self._rows = rows
        self.cutoffs = self

    def all(self):
        return self._rows


class _FakeCurrentBulletin:
    def __init__(self, rows, publication_date):
        self.cutoff_dates = _FakeQS(rows)
        self.publication_date = publication_date


class TestSurpriseCardsPriorityGate(unittest.TestCase):
    """Accuracy 'surprise' cards only feature series we publicly commit to predicting.

    Regression: EB-4 (and other non-priority lumpy series) default to a
    persistence / no-move forecast, so their cards read as a systematic
    '+0d predicted / Miss +62d / Underestimated advance' on a category we don't
    claim to predict. accuracy_metrics.py already excludes EB-4 (exclude_eb4);
    the blog narrator must apply the same scope (PRIORITY_SERIES_KEYS).
    """

    def _surprises(self):
        from models.enums.country import Country

        current = _FakeCurrentBulletin(
            [
                # Priority series with a real, large miss → must produce a card.
                _FakeCutoff("2nd", Country.INDIA.value, cutoff_date=date(2024, 1, 1)),
                # EB-4 China: persistence forecast missed by +62d → must be skipped.
                _FakeCutoff("4th", Country.CHINA.value, cutoff_date=date(2022, 9, 15)),
            ],
            publication_date=date(2022, 9, 1),
        )
        prediction = _FakePrediction(
            [
                _FakePredCutoff("2nd", Country.INDIA.value, date(2022, 1, 1)),
                _FakePredCutoff("4th", Country.CHINA.value, date(2022, 7, 15)),
            ]
        )
        narrator = BulletinNarrator()
        narrator._get_previous_bulletin = lambda _d: None  # no DB
        return narrator._analyze_surprises(current, prediction)

    def test_eb4_excluded_priority_kept(self):
        surprises = self._surprises()
        categories = {s["category"] for s in surprises}
        self.assertIn("2nd", categories, "priority EB-2 India miss must produce a card")
        self.assertNotIn("4th", categories, "EB-4 must NOT produce a surprise card")
        self.assertEqual(len(surprises), 1)

    def test_every_priority_miss_over_the_threshold_gets_a_card(self):
        # The post says it lists every miss over 14 days, so none may be cut off.
        predicted = date(2024, 1, 1)
        actual = date(2024, 3, 1)
        current = _FakeCurrentBulletin(
            [_FakeCutoff(vc, country, cutoff_date=actual) for vc, country, _ in PRIORITY_SERIES],
            publication_date=date(2024, 6, 1),
        )
        prediction = _FakePrediction(
            [_FakePredCutoff(vc, country, predicted) for vc, country, _ in PRIORITY_SERIES]
        )
        narrator = BulletinNarrator()
        narrator._get_previous_bulletin = lambda _d: None  # no DB
        surprises = narrator._analyze_surprises(current, prediction)
        self.assertEqual(len(surprises), len(PRIORITY_SERIES))


class _FakeIntervalCutoff:
    def __init__(self, visa_class, country, action_type="final_action"):
        self.visa_class = visa_class
        self.country = country
        self.action_type = action_type
        self.predicted_date = date(2024, 1, 1)
        self.confidence_low = date(2023, 12, 1)
        self.confidence_high = date(2024, 2, 1)


class TestCoverageCountsOnlyScoredSeries(unittest.TestCase):
    """The post says it scores EB-1/2/3 China, India and ROW, so its coverage counts those."""

    @staticmethod
    def _coverage(actuals, predicted):
        prediction = type("P", (), {"cutoffs": _FakeQS(predicted)})()
        return BulletinNarrator()._compute_ci_coverage(prediction, _FakeCurrentBulletin(actuals, date(2024, 2, 1)))

    def test_series_the_post_does_not_score_are_left_out(self):
        inside = date(2024, 1, 10)
        outside = date(2024, 6, 1)
        filing = _FakeCutoff("1st", 2, cutoff_date=inside)
        filing.action_type = "filing"
        got = self._coverage(
            [
                _FakeCutoff("1st", 2, cutoff_date=outside),
                filing,
                _FakeCutoff("4th", 1, cutoff_date=inside),
                _FakeCutoff("F1", 1, cutoff_date=inside),
                _FakeCutoff("1st", 4, cutoff_date=inside),
            ],
            [
                _FakeIntervalCutoff("1st", 2),
                _FakeIntervalCutoff("1st", 2, "filing"),
                _FakeIntervalCutoff("4th", 1),
                _FakeIntervalCutoff("F1", 1),
                _FakeIntervalCutoff("1st", 4),
            ],
        )
        self.assertEqual((got["hits"], got["total_with_ci"]), (0, 1))

    def test_every_scored_series_is_counted(self):
        got = self._coverage(
            [_FakeCutoff(vc, c, cutoff_date=date(2024, 1, 10)) for vc, c, _ in PRIORITY_SERIES],
            [_FakeIntervalCutoff(vc, c) for vc, c, _ in PRIORITY_SERIES],
        )
        self.assertEqual((got["hits"], got["total_with_ci"]), (len(PRIORITY_SERIES), len(PRIORITY_SERIES)))


if __name__ == "__main__":
    unittest.main()

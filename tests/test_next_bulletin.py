"""Tests for the "When does the next Visa Bulletin come out?" page + release projection."""

from datetime import UTC, date, datetime, timedelta

from tests.django_setup import setup_django_for_tests

setup_django_for_tests()

from django.test import TestCase

from lib.business.bulletin.release_schedule import (
    get_release_schedule,
    recent_live_releases,
    release_days_phrase,
    release_odds,
)
from models.bulletin import Bulletin


def _make_released(governing: date, released: date, source: str = "wayback") -> Bulletin:
    """Create a Bulletin with a backfilled ``released_on`` (the real release date)."""
    b = Bulletin.objects.create(publication_date=governing)
    Bulletin.objects.filter(pk=b.pk).update(
        released_on=released, released_on_source=source
    )
    return Bulletin.objects.get(pk=b.pk)


def _make_unreleased(governing: date, fetched: datetime) -> Bulletin:
    """A Bulletin with no recorded release date, ingested at ``fetched``.

    fetched_at is auto_now_add, so .create() stamps "now"; a queryset .update()
    bypasses auto_now_add.
    """
    b = Bulletin.objects.create(publication_date=governing)
    Bulletin.objects.filter(pk=b.pk).update(fetched_at=fetched)
    return Bulletin.objects.get(pk=b.pk)


def _dt(y: int, m: int, d: int) -> datetime:
    return datetime(y, m, d, 14, 0, tzinfo=UTC)


class TestReleaseSchedule(TestCase):
    def setUp(self):
        # Released ~mid the prior month (lead 15-17 days).
        _make_released(date(2025, 5, 1), date(2025, 4, 16), Bulletin.SOURCE_LIVE)  # lead 15
        _make_released(date(2025, 6, 1), date(2025, 5, 15), Bulletin.SOURCE_LIVE)  # lead 17
        _make_released(date(2025, 7, 1), date(2025, 6, 16), Bulletin.SOURCE_LIVE)  # lead 15

    def test_ingest_time_is_never_a_release_date(self):
        """Our own ingest time only bounds the release from above, and the bridge can
        lag it by a day or more (Sep 2026 read as a Saturday). A row with no recorded
        release stays out of the history the estimate is built from."""
        _make_unreleased(date(2025, 4, 1), _dt(2025, 3, 20))  # a plausible lead of 12
        govs = {r.governing_month for r in recent_live_releases()}
        self.assertNotIn(date(2025, 4, 1), govs)
        self.assertEqual(len(govs), 3)

    def test_projects_next_month_and_release_date(self):
        sched = get_release_schedule(today=date(2025, 6, 20))
        self.assertIsNotNone(sched)
        # Latest governing month is July 2025 -> next is August 2025.
        self.assertEqual(sched.latest_governing_month, date(2025, 7, 1))
        self.assertEqual(sched.next_governing_month, date(2025, 8, 1))
        # Next release posts in the month BEFORE the governing month (July 2025),
        # on the median observed release day (Apr 16, May 15, Jun 16 -> 16).
        self.assertEqual(sched.typical_release_dom, 16)
        self.assertEqual(sched.next_release_estimate, date(2025, 7, 16))
        lo, hi = sched.next_release_window
        self.assertEqual((lo.month, hi.month), (7, 7))
        self.assertLessEqual(lo, sched.next_release_estimate)
        self.assertGreaterEqual(hi, sched.next_release_estimate)

    def test_release_inside_min_lead_still_advances_the_next_month(self):
        # Released 2 days before its governing month: too close to trust as a release
        # date, but the bulletin is out, so the page must name the one after it.
        _make_released(date(2025, 8, 1), date(2025, 7, 30), Bulletin.SOURCE_LIVE)
        sched = get_release_schedule(today=date(2025, 7, 30))
        self.assertEqual(sched.latest_governing_month, date(2025, 8, 1))
        self.assertEqual(sched.latest_released_on, date(2025, 7, 30))
        self.assertEqual(sched.next_governing_month, date(2025, 9, 1))
        self.assertEqual(sched.next_release_estimate, date(2025, 8, 18))  # the 16th is a Saturday
        self.assertNotIn(date(2025, 8, 1), {r.governing_month for r in sched.recent_history})

    def test_newest_edition_without_a_release_date_names_none(self):
        """The newest edition still advances the projection, but its ingest time is
        not reported as the day it was released."""
        _make_unreleased(date(2025, 8, 1), _dt(2025, 7, 30))
        sched = get_release_schedule(today=date(2025, 7, 30))
        self.assertEqual(sched.next_governing_month, date(2025, 9, 1))
        self.assertIsNone(sched.latest_released_on)

    def test_none_when_no_release_history(self):
        Bulletin.objects.all().delete()
        _make_unreleased(date(2026, 3, 1), _dt(2026, 2, 16))
        self.assertIsNone(get_release_schedule(today=date(2026, 3, 8)))


class TestReleaseTimingPhrase(TestCase):
    """The days the predictions pages quote come from the observed releases."""

    def test_names_the_observed_spread_of_release_days(self):
        _make_released(date(2026, 12, 1), date(2026, 11, 27))
        _make_released(date(2026, 11, 1), date(2026, 10, 22))
        _make_released(date(2026, 10, 1), date(2026, 9, 12))
        self.assertEqual(
            release_days_phrase(get_release_schedule(today=date(2026, 12, 1))),
            "between the 12th and the 27th",
        )

    def test_one_observed_day_is_not_written_as_a_range(self):
        _make_released(date(2026, 12, 1), date(2026, 11, 16))
        self.assertEqual(
            release_days_phrase(get_release_schedule(today=date(2026, 12, 1))),
            "around the 16th",
        )

    def test_none_without_history(self):
        self.assertIsNone(release_days_phrase(None))


class TestNextBulletinView(TestCase):
    def setUp(self):
        _make_released(date(2025, 6, 1), date(2025, 5, 15), Bulletin.SOURCE_LIVE)
        _make_released(date(2025, 7, 1), date(2025, 6, 16), Bulletin.SOURCE_LIVE)

    def test_page_renders_with_projection_and_schema(self):
        resp = self.client.get("/when-is-the-next-visa-bulletin/")
        self.assertEqual(resp.status_code, 200)
        html = resp.content.decode()
        # Single H1 with the primary query.
        self.assertEqual(html.count("<h1"), 1)
        self.assertIn("When does the next Visa Bulletin come out?", html)
        # Projects the next governing month (August 2025) + FAQPage rich-result schema.
        self.assertIn("August 2025", html)
        self.assertIn('"@type": "FAQPage"', html)
        self.assertIn("when-is-the-next-visa-bulletin", html)  # canonical
        self.assertIn("was released on <strong>June 16, 2025</strong>", html)

    def test_page_omits_the_release_day_it_does_not_know(self):
        """No "was released on" claim — in prose or in the FAQ schema — for an
        edition whose release date was never recorded."""
        _make_unreleased(date(2025, 8, 1), _dt(2025, 7, 30))
        html = self.client.get("/when-is-the-next-visa-bulletin/").content.decode()
        self.assertIn("September 2025", html)
        self.assertNotIn("was released on", html)
        self.assertNotIn("July 30, 2025", html)

    def test_month_specific_targeting(self):
        """Title/H2/FAQ name the governing month so the page matches
        "visa bulletin <month> <year> when will it come out" (the highest-volume
        timing variant the generic homepage was consolidating). Regression for
        the 0-impressions diagnosis, 2026-06-23."""
        html = self.client.get("/when-is-the-next-visa-bulletin/").content.decode()
        # Month-specific <title> (rolls forward with the governing month).
        self.assertIn("When Will the August 2025 Visa Bulletin Come Out", html)
        # Visible month-specific H2 (backs the FAQ answer per Google's policy).
        self.assertIn("When will the August 2025 Visa Bulletin come out?", html)
        # Month-keyed FAQ question in the JSON-LD.
        self.assertIn("When will the August 2025 Visa Bulletin be released?", html)

    def test_internal_links_point_to_timing_page(self):
        """High-authority surfaces link to the dedicated timing page with timing
        anchor text, so Google prefers it over the homepage for the cluster
        (the consolidation fix, 2026-06-23)."""
        home = self.client.get("/").content.decode()
        self.assertIn("/when-is-the-next-visa-bulletin/", home)
        self.assertIn("When does the next Visa Bulletin come out?", home)
        archive = self.client.get("/predictions/").content.decode()
        self.assertIn("/when-is-the-next-visa-bulletin/", archive)


class TestReleasedOnPreferredOverFetchedAt(TestCase):
    """released_on is the real release date; fetched_at is only a fallback proxy."""

    def test_released_on_wins_over_fetched_at(self):
        b = Bulletin.objects.create(publication_date=date(2025, 7, 1))
        Bulletin.objects.filter(pk=b.pk).update(
            fetched_at=_dt(2025, 6, 20),      # our cron lagged
            released_on=date(2025, 6, 16),    # archive saw it earlier
            released_on_source="wayback",
        )
        (rec,) = recent_live_releases()
        self.assertEqual(rec.released_on, date(2025, 6, 16))
        self.assertEqual(rec.lead_days, 15)
        self.assertTrue(rec.is_upper_bound)  # wayback -> "on or before"

    def test_live_source_is_not_flagged_as_upper_bound(self):
        _make_released(date(2025, 7, 1), date(2025, 6, 16), source=Bulletin.SOURCE_LIVE)
        (rec,) = recent_live_releases()
        self.assertFalse(rec.is_upper_bound)

    def test_implausible_released_on_is_excluded(self):
        """A CMS-migration artifact (whole archive first captured on one day)
        must not become a release date. Regression for the 2017-12-03 cluster."""
        _make_released(date(2015, 8, 1), date(2017, 12, 3))  # lead is hugely negative
        _make_released(date(2020, 5, 1), date(2020, 5, 1))   # lead 0 — sparse crawl
        self.assertEqual(recent_live_releases(), [])


class TestEstimateIsAlwaysAPossibleReleaseDay(TestCase):
    """The hero of /when-is-the-next-visa-bulletin/ is this date, so it must never
    name a day a release cannot happen on: not one already past, not a weekend."""

    def setUp(self):
        # Release days 15, 16, 17 -> median 16. Next governing month is Aug 2025,
        # so the release month is July 2025 and the base estimate is Jul 16 (Wed).
        _make_released(date(2025, 5, 1), date(2025, 4, 16))
        _make_released(date(2025, 6, 1), date(2025, 5, 15))
        _make_released(date(2025, 7, 1), date(2025, 6, 17))

    def test_estimate_rolls_forward_once_the_typical_day_has_passed(self):
        """An edition running late must not leave the page naming a past date.
        Live on 2026-09-19: "Next expected release Wednesday, September 16" — three
        days gone, for the days the wait-window traffic peaks."""
        sched = get_release_schedule(today=date(2025, 7, 22))  # Tue, past Jul 16
        self.assertEqual(sched.next_release_estimate, date(2025, 7, 22))

    def test_estimate_skips_a_weekend(self):
        sched = get_release_schedule(today=date(2025, 7, 1))
        self.assertEqual(sched.typical_release_dom, 16)
        self.assertEqual(sched.next_release_estimate, date(2025, 7, 16))  # Wed, untouched

        # Shift the sample so the median lands on Sat Jul 12 -> expect Mon Jul 14.
        Bulletin.objects.all().delete()
        _make_released(date(2025, 5, 1), date(2025, 4, 11))
        _make_released(date(2025, 6, 1), date(2025, 5, 12))
        _make_released(date(2025, 7, 1), date(2025, 6, 13))
        sched = get_release_schedule(today=date(2025, 7, 1))
        self.assertEqual(sched.typical_release_dom, 12)
        self.assertEqual(sched.next_release_estimate.strftime("%a"), "Mon")
        self.assertEqual(sched.next_release_estimate, date(2025, 7, 14))

    def test_both_constraints_at_once(self):
        """A Saturday ``today`` past the typical day needs the clamp BEFORE the
        snap; snapping first leaves the estimate on the weekend."""
        sched = get_release_schedule(today=date(2025, 7, 19))  # Sat, past Jul 16
        self.assertEqual(sched.next_release_estimate, date(2025, 7, 21))  # Mon

    def test_holds_across_the_whole_cycle(self):
        """The two cases above are one class, so assert the class rather than the
        instances: no day of a cycle may produce a past or weekend estimate."""
        for offset in range(70):  # through the release month and past the drop
            today = date(2025, 6, 20) + timedelta(days=offset)
            estimate = get_release_schedule(today=today).next_release_estimate
            self.assertGreaterEqual(estimate, today, f"past estimate on {today}")
            self.assertLess(
                estimate.weekday(), 5, f"{estimate:%A} estimate on {today}"
            )

    def test_the_window_describes_history_and_does_not_roll(self):
        """The template renders the window as "typically the 15th-17th" — a claim
        about the observed spread, not a forecast, so today must not move it."""
        early = get_release_schedule(today=date(2025, 7, 1)).next_release_window
        late = get_release_schedule(today=date(2025, 7, 28)).next_release_window
        self.assertEqual(early, late)
        self.assertEqual(early, (date(2025, 7, 15), date(2025, 7, 17)))


class TestReleaseOdds(TestCase):
    """"X% of August bulletins were out by now" — the wait-time context line."""

    def setUp(self):
        # Five past August bulletins with leads 20, 18, 16, 12, 10 days.
        for year, lead_release in [
            (2021, date(2021, 7, 12)),  # lead 20
            (2022, date(2022, 7, 14)),  # lead 18
            (2023, date(2023, 7, 16)),  # lead 16
            (2024, date(2024, 7, 20)),  # lead 12
            (2025, date(2025, 7, 22)),  # lead 10
        ]:
            _make_released(date(year, 8, 1), lead_release)
        # A July bulletin must not leak into August's sample.
        _make_released(date(2025, 7, 1), date(2025, 6, 16))

    def test_counts_only_same_calendar_month(self):
        odds = release_odds(date(2026, 8, 1), as_of=date(2026, 7, 18))
        self.assertEqual(odds.n_total, 5)
        self.assertEqual(odds.month_name, "August")
        self.assertEqual(odds.years_covered, (2021, 2025))

    def test_percentage_by_day_of_month(self):
        # As of Jul 18 there are 14 days of runway left; the three bulletins with
        # lead >= 14 (20, 18, 16) had already posted by this point.
        odds = release_odds(date(2026, 8, 1), as_of=date(2026, 7, 18))
        self.assertEqual(odds.n_released_by_now, 3)
        self.assertEqual(odds.pct_released_by_now, 60)
        self.assertTrue(odds.is_late)

    def test_early_in_the_window_is_not_late(self):
        # Jul 10 -> 22 days of runway; none of the five had posted that early.
        odds = release_odds(date(2026, 8, 1), as_of=date(2026, 7, 10))
        self.assertEqual(odds.n_released_by_now, 0)
        self.assertEqual(odds.pct_released_by_now, 0)
        self.assertFalse(odds.is_late)

    def test_all_out_by_the_end_of_the_window(self):
        odds = release_odds(date(2026, 8, 1), as_of=date(2026, 7, 25))
        self.assertEqual(odds.pct_released_by_now, 100)

    def test_future_bulletins_excluded_from_own_sample(self):
        """The target month itself must never count toward its own odds."""
        _make_released(date(2026, 8, 1), date(2026, 7, 14))
        odds = release_odds(date(2026, 8, 1), as_of=date(2026, 7, 18))
        self.assertEqual(odds.n_total, 5)

    def test_lookback_window_bounds_the_sample(self):
        odds = release_odds(date(2026, 8, 1), as_of=date(2026, 7, 18), lookback_years=3)
        self.assertEqual(odds.years_covered, (2023, 2025))
        self.assertEqual(odds.n_total, 3)

    def test_none_when_no_history_for_that_month(self):
        self.assertIsNone(release_odds(date(2026, 2, 1), as_of=date(2026, 1, 18)))


class TestOddsOnPage(TestCase):
    def setUp(self):
        _make_released(date(2025, 7, 1), date(2025, 6, 16))  # latest -> next is Aug 2025
        _make_released(date(2023, 8, 1), date(2023, 7, 14))  # lead 18
        _make_released(date(2024, 8, 1), date(2024, 7, 20))  # lead 12

    def test_page_shows_share_already_published(self):
        html = self.client.get("/when-is-the-next-visa-bulletin/").content.decode()
        # As of the request date the page states how many past August bulletins
        # had landed by this point — the actual question a waiting visitor has.
        self.assertIn("of past August bulletins had already been published", html)
        self.assertIn("of 2", html)  # sample size is stated, never hidden

    def test_page_discloses_archive_provenance(self):
        """A wayback-derived date is "on or before" — the page must say so."""
        html = self.client.get("/when-is-the-next-visa-bulletin/").content.decode()
        self.assertIn("Internet Archive", html)
        self.assertIn("published on or before", html)


class TestFaqSchemaIsValidJson(TestCase):
    """The FAQPage block is hand-templated, and the odds entry is conditional —
    a stray comma there silently kills the rich result, so parse it for real."""

    def setUp(self):
        _make_released(date(2025, 7, 1), date(2025, 6, 16))
        _make_released(date(2023, 8, 1), date(2023, 7, 14))
        _make_released(date(2024, 8, 1), date(2024, 7, 20))

    def _faq_payload(self) -> dict:
        import json
        import re

        html = self.client.get("/when-is-the-next-visa-bulletin/").content.decode()
        blocks = re.findall(
            r'<script type="application/ld\+json">(.*?)</script>', html, re.DOTALL
        )
        for raw in blocks:
            payload = json.loads(raw)  # raises on malformed JSON — that is the test
            if payload.get("@type") == "FAQPage":
                return payload
        self.fail("no FAQPage JSON-LD block found")

    def test_faq_parses_and_carries_the_late_question(self):
        payload = self._faq_payload()
        names = [q["name"] for q in payload["mainEntity"]]
        self.assertIn("Is the August 2025 Visa Bulletin late?", names)
        # Every entry must be a complete Q&A pair.
        for q in payload["mainEntity"]:
            self.assertTrue(q["acceptedAnswer"]["text"].strip())

    def test_faq_still_parses_without_odds(self):
        """No history for the governing calendar month -> no odds entry, still valid."""
        Bulletin.objects.filter(publication_date__month=8).delete()
        payload = self._faq_payload()
        names = [q["name"] for q in payload["mainEntity"]]
        self.assertNotIn("Is the August 2025 Visa Bulletin late?", names)
        self.assertTrue(names)

from copy import deepcopy
from datetime import date, datetime, timedelta, timezone
import unittest

from novablock import streaks


class StreakTests(unittest.TestCase):
    today = date(2026, 12, 4)
    now = datetime(2026, 12, 4, 14, 30, tzinfo=timezone(timedelta(hours=1)))

    def event(self, day, days=4, recorded_at=None, **extra):
        return {"id": "example", "failure_date": day.isoformat(),
                "recorded_at": recorded_at or self.now.isoformat(),
                "previous_start_date": (day - timedelta(days=days)).isoformat(),
                "streak_days": days, **extra}

    def test_existing_installation_uses_install_day_without_writing(self):
        cfg = {"install_ts": datetime(2026, 11, 1, 12).timestamp(), "code_hash": "protected"}
        before = deepcopy(cfg)
        result = streaks.summary(cfg, today=self.today)
        self.assertEqual(result["start_date"], date(2026, 11, 1))
        self.assertEqual(result["current_days"], 33)
        self.assertEqual(result["best_days"], 33)
        self.assertEqual(result["history"], [])
        self.assertEqual(result["failures_last_year"], 0)
        self.assertEqual(cfg, before)

    def test_passage_of_days_never_records_or_resets_anything(self):
        cfg = {"streak_start_date": "2026-01-01", "failure_history": []}
        before = deepcopy(cfg)
        self.assertEqual(streaks.summary(cfg, today=date(2026, 1, 2))["current_days"], 1)
        self.assertEqual(streaks.summary(cfg, today=date(2027, 1, 2))["current_days"], 366)
        self.assertEqual(cfg, before)

    def test_confirmed_reset_today_starts_at_zero_and_preserves_every_other_setting(self):
        cfg = {"streak_start_date": "2026-11-24", "install_ts": 123,
               "friend_email": "primary@example.org", "backup_friend_email": "backup@example.org",
               "code_hash": "protected", "temp_unlock_until": 0, "uninstall_initiated_at": 0,
               "custom_popup_domains": ["example.org"], "unlock_requests": [1, 2]}
        before = deepcopy(cfg)
        updated = streaks.record_failure(cfg, self.today, recorded_at=self.now)
        self.assertEqual(cfg, before)
        self.assertEqual(streaks.summary(updated, today=self.today)["current_days"], 0)
        self.assertEqual(streaks.summary(updated, today=self.today)["best_days"], 10)
        for field in cfg.keys() - {"streak_start_date", "failure_history"}:
            self.assertEqual(updated[field], cfg[field])
        updated["custom_popup_domains"].append("another.example")
        self.assertEqual(cfg, before)

    def test_backdated_failure_uses_chosen_date_and_real_recording_time(self):
        cfg = {"streak_start_date": "2026-11-01"}
        updated = streaks.record_failure(cfg, date(2026, 12, 1), recorded_at=self.now)
        result = streaks.summary(updated, today=self.today)
        self.assertEqual(result["current_days"], 3)
        self.assertEqual(result["best_days"], 30)
        event = result["history"][0]
        self.assertEqual(event["failure_date"], date(2026, 12, 1))
        self.assertEqual(event["recorded_at"], self.now.isoformat())
        self.assertEqual(event["previous_start_date"], date(2026, 11, 1))

    def test_failure_before_previous_start_is_allowed_and_never_negative(self):
        updated = streaks.record_failure({"streak_start_date": "2026-12-03"},
                                        date(2026, 11, 1), recorded_at=self.now)
        self.assertEqual(updated["failure_history"][0]["streak_days"], 0)
        self.assertEqual(streaks.summary(updated, today=self.today)["current_days"], 33)

    def test_future_and_non_calendar_dates_are_rejected_without_mutation(self):
        cfg = {"streak_start_date": "2026-11-01", "failure_history": []}
        for invalid in [self.today + timedelta(days=1), "2026-12-04", self.now, None]:
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                streaks.record_failure(cfg, invalid, recorded_at=self.now)
        self.assertEqual(cfg["failure_history"], [])
        self.assertEqual(cfg["streak_start_date"], "2026-11-01")

    def test_successive_resets_append_unique_events_and_keep_best_streak(self):
        cfg = {"streak_start_date": "2026-11-01"}
        first = streaks.record_failure(cfg, date(2026, 11, 21), recorded_at=self.now)
        second = streaks.record_failure(first, date(2026, 11, 24), recorded_at=self.now)
        third = streaks.record_failure(second, self.today, recorded_at=self.now)
        self.assertEqual([entry["streak_days"] for entry in third["failure_history"]], [20, 3, 10])
        self.assertEqual(len({entry["id"] for entry in third["failure_history"]}), 3)
        self.assertEqual(streaks.summary(third, today=self.today)["best_days"], 20)
        self.assertEqual(len(first["failure_history"]), 1)
        self.assertEqual(len(second["failure_history"]), 2)

    def test_last_year_is_exactly_365_calendar_dates_inclusive(self):
        earliest = self.today - timedelta(days=364)
        cfg = {"failure_history": [self.event(earliest - timedelta(days=1)), self.event(earliest),
                                   self.event(self.today), self.event(self.today + timedelta(days=1))]}
        self.assertEqual(streaks.summary(cfg, today=self.today)["failures_last_year"], 2)

    def test_leap_day_counts_as_a_real_calendar_day(self):
        cfg = {"streak_start_date": "2024-02-28"}
        self.assertEqual(streaks.summary(cfg, today=date(2024, 3, 1))["current_days"], 2)
        cfg["failure_history"] = [self.event(date(2024, 2, 29))]
        self.assertEqual(streaks.summary(cfg, today=date(2025, 2, 27))["failures_last_year"], 1)
        self.assertEqual(streaks.summary(cfg, today=date(2025, 2, 28))["failures_last_year"], 0)

    def test_malformed_history_entries_are_ignored_and_preserved_in_source(self):
        good = self.event(date(2026, 12, 1), 8)
        cfg = {"failure_history": [None, "text", {}, good,
                                   dict(good, failure_date="2026-02-30"),
                                   dict(good, streak_days=-1), dict(good, streak_days=True),
                                   dict(good, recorded_at="wrong"), dict(good, recorded_at="2026-12-01")]}
        before = deepcopy(cfg)
        result = streaks.summary(cfg, today=self.today)
        self.assertEqual(len(result["history"]), 1)
        self.assertEqual(result["history"][0]["streak_days"], 8)
        result["history"][0]["streak_days"] = 100
        self.assertEqual(cfg, before)

    def test_missing_or_broken_config_defaults_to_today(self):
        for cfg in [{}, {"install_ts": 0}, {"install_ts": float("nan")},
                    {"install_ts": "bad", "streak_start_date": "2026-02-30"},
                    {"failure_history": {}}, {"install_ts": 10**1000}]:
            with self.subTest(cfg=cfg):
                result = streaks.summary(cfg, today=self.today)
                self.assertEqual(result["start_date"], self.today)
                self.assertEqual(result["current_days"], 0)
                self.assertEqual(result["years"], [2026])

    def test_current_counter_cannot_be_negative_after_clock_moves_back(self):
        self.assertEqual(streaks.summary({"streak_start_date": "2027-01-01"},
                                        today=self.today)["current_days"], 0)

    def test_french_day_and_month_do_not_depend_on_locale(self):
        self.assertEqual(streaks.format_french_date(date(2026, 12, 10)), "Jeudi 10 décembre 2026")
        self.assertEqual(streaks.format_french_date(date(2024, 2, 29)), "Jeudi 29 février 2024")
        self.assertEqual(streaks.format_french_date(date(2026, 8, 1)), "Samedi 1 août 2026")

    def test_calendar_years_separate_december_31_and_january_1(self):
        cfg = {"streak_start_date": "2025-12-01",
               "failure_history": [self.event(date(2025, 12, 31), 30),
                                   self.event(date(2026, 1, 1), 1), self.event(date(2026, 1, 1), 0),
                                   self.event(date(2026, 3, 10), 68)]}
        previous = streaks.yearly_summary(cfg, 2025, today=self.today)
        current = streaks.yearly_summary(cfg, 2026, today=self.today)
        self.assertEqual(previous["failure_count"], 1)
        self.assertEqual(previous["monthly_counts"], [0] * 11 + [1])
        self.assertEqual(current["failure_count"], 3)
        self.assertEqual(current["monthly_counts"], [2, 0, 1] + [0] * 9)
        self.assertEqual([entry["failure_date"] for entry in current["history"]],
                         [date(2026, 3, 10), date(2026, 1, 1), date(2026, 1, 1)])
        self.assertEqual(current["cumulative_points"],
                         [{"date": date(2026, 1, 1), "count": 2}, {"date": date(2026, 3, 10), "count": 3}])
        self.assertEqual(current["total"], 3)
        self.assertEqual(previous["best_days"], current["best_days"])

    def test_year_selector_contains_install_and_event_years_with_reasonable_bounds(self):
        cfg = {"install_ts": datetime(2024, 6, 1).timestamp(),
               "failure_history": [self.event(date(2023, 12, 31))]}
        self.assertEqual(streaks.summary(cfg, today=self.today)["years"], [2026, 2025, 2024, 2023])
        cfg["streak_start_date"] = "0001-01-01"
        self.assertEqual(len(streaks.summary(cfg, today=self.today)["years"]), 100)
        with self.assertRaises(ValueError):
            streaks.yearly_summary(cfg, 10000, today=self.today)

    def test_month_filter_applies_to_counts_history_and_curve(self):
        cfg = {"streak_start_date": "2026-11-24", "failure_history": [
            self.event(date(2025, 12, 31), 30), self.event(date(2026, 1, 1), 1),
            self.event(date(2026, 11, 30), 100), self.event(date(2026, 12, 1), 3),
            self.event(date(2026, 12, 1), 0), self.event(date(2026, 12, 3), 2)]}
        december = streaks.monthly_summary(cfg, 2026, 12, today=self.today)
        self.assertEqual(december["failure_count"], 3)
        self.assertEqual(december["total"], 3)
        self.assertEqual([event["failure_date"] for event in december["history"]],
                         [date(2026, 12, 3), date(2026, 12, 1), date(2026, 12, 1)])
        self.assertEqual(december["cumulative_points"],
                         [{"date": date(2026, 12, 1), "count": 2},
                          {"date": date(2026, 12, 3), "count": 3}])
        self.assertEqual(december["best_days"], 100)
        self.assertEqual(december["period_best_days"], 3)
        previous = streaks.monthly_summary(cfg, 2025, 12, today=self.today)
        self.assertEqual(previous["failure_count"], 1)
        self.assertEqual(previous["period_best_days"], 30)
        january = streaks.monthly_summary(cfg, 2026, 1, today=self.today)
        self.assertEqual(january["failure_count"], 1)
        self.assertEqual(january["period_best_days"], 0)

    def test_empty_past_period_has_no_curve_but_can_contain_an_ongoing_streak(self):
        cfg = {"streak_start_date": "2026-11-24"}
        monthly = streaks.monthly_summary(cfg, 2026, 11, today=self.today)
        yearly = streaks.yearly_summary(cfg, 2025, today=self.today)
        for result in [monthly, yearly]:
            self.assertEqual(result["failure_count"], 0)
            self.assertEqual(result["cumulative_points"], [])
            self.assertEqual(result["best_days"], 10)
        self.assertEqual(monthly["period_best_days"], 7)
        self.assertEqual(yearly["period_best_days"], 0)
        self.assertEqual(streaks.yearly_summary(cfg, 2026, today=self.today)["period_best_days"], 10)

    def test_period_record_clips_old_long_streaks_to_calendar_boundaries(self):
        cfg = {"streak_start_date": "2026-12-01", "failure_history": [
            self.event(date(2026, 12, 1), 400)]}
        january = streaks.monthly_summary(cfg, 2026, 1, today=self.today)
        february = streaks.monthly_summary(cfg, 2026, 2, today=self.today)
        november = streaks.monthly_summary(cfg, 2026, 11, today=self.today)
        december = streaks.monthly_summary(cfg, 2026, 12, today=self.today)
        self.assertEqual(january["period_best_days"], 31)
        self.assertEqual(february["period_best_days"], 28)
        self.assertEqual(november["period_best_days"], 30)
        self.assertEqual(december["period_best_days"], 3)
        self.assertEqual(december["best_days"], 400)
        self.assertEqual(streaks.yearly_summary(cfg, 2026, today=self.today)["period_best_days"], 334)

    def test_period_record_clips_ongoing_streak_and_handles_leap_month(self):
        cfg = {"streak_start_date": "2023-12-01"}
        february = streaks.monthly_summary(cfg, 2024, 2, today=date(2024, 3, 5))
        march = streaks.monthly_summary(cfg, 2024, 3, today=date(2024, 3, 5))
        self.assertEqual(february["period_best_days"], 29)
        self.assertEqual(march["period_best_days"], 4)
        self.assertEqual(streaks.monthly_summary(cfg, 2024, 4,
                                              today=date(2024, 3, 5))["period_best_days"], 0)

    def test_period_record_falls_back_to_recorded_duration_for_older_events(self):
        event = self.event(date(2026, 12, 1), 400)
        event.pop("previous_start_date")
        cfg = {"streak_start_date": "2026-12-01", "failure_history": [event]}
        self.assertEqual(streaks.monthly_summary(cfg, 2026, 11,
                                              today=self.today)["period_best_days"], 30)

    def test_invalid_calendar_months_are_rejected(self):
        for month in [0, 13, True, "12"]:
            with self.subTest(month=month), self.assertRaises(ValueError):
                streaks.monthly_summary({}, 2026, month, today=self.today)


if __name__ == "__main__":
    unittest.main()

"""Time windows (windows), pure with the clock passed in: whether a text asks for a window, a window's text read and its
length warned, a task's window length, and the solver's earliest, shortest conflict-free window within qa-rules.md's
time rules and the busy times the prechecks saw. Replaces the direct tests of precheck's window helpers."""

import unittest
from datetime import UTC, datetime, timedelta

import support  # noqa: F401  (puts lib/ on the path)

from qa_sdet import core, windows


class LiveEffectReading(unittest.TestCase):
    def test_a_task_created_and_run_during_the_run_is_a_live_effect(self):
        """A scheduled task the run creates and runs, or a command sent to a controller, is a live device effect: its
        window stays (found in real use: read as a saved-record change, the lint said to drop the window)."""
        for text in (
            "Create and run a scheduled task that sends a clock command to the controller",
            "Add and execute a schedule task on group A",
            "Send a clock command to the controller",
        ):
            self.assertTrue(windows.is_live_device_effect(text), text)
            self.assertFalse(windows.is_non_due_saved_record_change(text), text)
        for text in ("Create a scheduled task (not due during the run)", "Edit the schedule record", "Delete the rule"):
            self.assertTrue(windows.is_non_due_saved_record_change(text), text)

    def test_an_upload_download_or_command_with_its_object_named_is_a_live_effect(self):
        """A device upload, download or command is a live device effect however the sentence names what is sent (it was
        read only with the verb right before `to the device`): its window and its live checks stay asked for."""
        for text in (
            "Download the database to the controller",
            "Upload the saved configuration from the device",
            "Send program 3 to the controller",
            "Command the device to run program 3",
        ):
            self.assertTrue(windows.is_live_device_effect(text), text)
            self.assertFalse(windows.is_non_due_saved_record_change(text), text)
        for text in ("Download the report as CSV", "Send the summary to the tenant admin", "Edit the device's name"):
            self.assertFalse(windows.is_live_device_effect(text), text)

    def test_a_mode_or_program_the_device_is_put_into_is_a_live_effect(self):
        """Putting a device into a mode or a program changes what it does on the street: a live device effect, though
        the sentence names no command. A field of the device's record is no such thing."""
        for text in (
            "Set the controller to flash",
            "Put the device into manual operation",
            "Switch the controller to program 3",
        ):
            self.assertTrue(windows.is_live_device_effect(text), text)
            self.assertFalse(windows.is_non_due_saved_record_change(text), text)
        for text in (
            "Set the device's name to Device-101",
            "Put the device name in the search box",
            "Switch the controller in the device picker",
        ):
            self.assertFalse(windows.is_live_device_effect(text), text)

    def test_a_control_mode_the_device_is_set_to_is_a_live_effect_a_group_or_preference_is_not(self):
        """#177: the set/put/switch wording read any field set on a device, and any unit or `manual mode` label, as a
        live device effect, so the clock gate refused saved-record and preference changes. The device must be the
        verb's object and a control mode what it is set to; a mode's label edited is no mode change."""
        for text in (
            "Set the controller to flash mode",
            "Put the controller into manual mode",
            "Set the controller to flash",
            "Switch the controller to program 3",
            "Put the device into manual operation",
            "Enable manual mode on controller 5",
        ):
            self.assertTrue(windows.is_live_device_effect(text), text)
        for text in (
            "Switch the units to metric in user preferences",
            "Set units to imperial",
            "Put the device into the 'Maintenance' group",
            "Set the receiver to 'Group B' in its record",
            "Edit the manual mode description text",
        ):
            self.assertFalse(windows.is_live_device_effect(text), text)

    def test_window_parameters_and_inactive_tasks(self):
        """Bare `schedule`/`interval` are no window parameters, `schedule_window`/`time_interval` are; an inactive
        device with a task due during the window stays a live device effect, an inactive task's edit does not."""
        self.assertFalse(windows.is_window_param("schedule"))
        self.assertFalse(windows.is_window_param("interval"))
        self.assertTrue(windows.is_window_param("schedule_window"))
        self.assertTrue(windows.is_window_param("time_interval"))
        mixed = "Move inactive device; scheduled task due during the approved window"
        self.assertTrue(windows.is_live_device_effect(mixed))
        self.assertFalse(windows.is_non_due_saved_record_change(mixed))
        self.assertFalse(windows.is_live_device_effect("Edit inactive scheduled task"))
        self.assertTrue(windows.is_non_due_saved_record_change("Edit inactive scheduled task"))
        self.assertTrue(windows.is_non_due_saved_record_change("Delete saved scheduler task (not due during the run)"))

    def test_observed_text_that_names_a_busy_time(self):
        for said in ("Recurring task due 10:00-10:30 UTC", "Task due at 14:00", "all day", "2 tasks due in the window"):
            self.assertTrue(windows.names_busy_time(said), said)
        self.assertFalse(windows.names_busy_time("0 protocol B devices in Tenant-B"))


class TaskMinutes(unittest.TestCase):
    def test_a_single_quick_action_gets_5_min_and_a_longer_task_10(self):
        """5 min for one case's quick action; 10 for several cases, a 6-step workflow or a task due during the run."""
        self.assertEqual(windows.task_minutes(1, 1, "Run quick command on Device-101"), 5)
        self.assertEqual(windows.task_minutes(2, 1, "Run quick command on Device-101"), 10)
        self.assertEqual(windows.task_minutes(1, 6, "Multi-step live sequence"), 10)
        self.assertEqual(windows.task_minutes(1, 1, "Verify scheduled task fires during the approved window"), 10)
        self.assertEqual(windows.task_minutes(1, 1, "Scheduled task not due during the window"), 5)


class Solver(unittest.TestCase):
    def test_the_earliest_slot_after_the_busy_times_the_prechecks_saw(self):
        """A recorded busy range and one the observed text names: the window starts after both, 5 min by default."""
        now = datetime(2026, 12, 8, 10, 0, tzinfo=UTC)
        seen = [windows.Seen(busy=("2026-12-08 10:00-10:30 UTC",), observed="Recurring task due 10:00-10:30 UTC")]
        win, why = windows.compute_window(seen, "- Keep test windows at most 15 minutes.", now=now)
        self.assertEqual(win, "2026-12-08 10:30-10:35 UTC")
        self.assertIn("earliest 5-min conflict-free window", why)
        later = [windows.Seen(busy=(), observed="Task due at 10:40 UTC; another 10:45-11:00 UTC")]
        self.assertEqual(windows.compute_window(later, now=now, duration_min=40)[0], "2026-12-08 11:00-11:40 UTC")

    def test_an_always_due_task_leaves_no_window(self):
        now = datetime(2026, 12, 8, 10, 0, tzinfo=UTC)
        for seen in (
            windows.Seen(busy=("always",), observed="Recurring daily task targets Device-101 directly, all day"),
            windows.Seen(busy=(), observed="Task runs all day on Device-101"),
        ):
            win, why = windows.compute_window([seen], now=now)
            self.assertIsNone(win)
            self.assertTrue(why.startswith("no window possible: "), why)

    def test_the_window_moves_with_the_clock(self):
        """The window is the clock's: two minutes later the earliest slot is the next 5-minute mark (#162: so
        precheck-apply re-solves it and says when it moved)."""
        self.assertEqual(
            windows.compute_window([], now=datetime(2026, 12, 8, 10, 2, tzinfo=UTC))[0], "2026-12-08 10:05-10:10 UTC"
        )
        self.assertEqual(
            windows.compute_window([], now=datetime(2026, 12, 8, 10, 4, tzinfo=UTC))[0], "2026-12-08 10:10-10:15 UTC"
        )

    def test_compute_window_respects_project_time_rules(self):
        seen = [windows.Seen(busy=(), observed="busy")]
        # Allowed hours 08:00-17:00 + max 10 min -> 07:30 jumps to 08:00-08:10 (clamping a 15-min request)
        rules = "- Allowed testing window: 08:00 to 17:00.\n- Keep windows at most 10 minutes."
        win, why = windows.compute_window(seen, rules, now=datetime(2026, 12, 8, 7, 30, tzinfo=UTC), duration_min=15)
        self.assertEqual(win, "2026-12-08 08:00-08:10 UTC", why)
        # Blackout 12:00-13:00 -> 11:55 jumps to 13:00-13:10
        rules_blk = rules + "\n- No changes between 12:00 and 13:00."
        win2, _ = windows.compute_window(
            seen, rules_blk, now=datetime(2026, 12, 8, 11, 55, tzinfo=UTC), duration_min=15
        )
        self.assertEqual(win2, "2026-12-08 13:00-13:10 UTC")
        # Weekdays only: Saturday 2026-12-12 -> rolls to Monday 2026-12-14 08:00-08:10
        rules_wk = rules + "\n- Weekdays only."
        win3, _ = windows.compute_window(seen, rules_wk, now=datetime(2026, 12, 12, 10, 0, tzinfo=UTC), duration_min=15)
        self.assertEqual(win3, "2026-12-14 08:00-08:10 UTC")

    def test_hours_that_cross_midnight_keep_the_day_out(self):
        """Found by the audit: `only between 22:00 and 05:00` was dropped whole, so at 14:00 a 14:05 window was
        proposed; written as two limits it left no window at all."""
        at = lambda h, m: datetime(2026, 12, 9, h, m, tzinfo=UTC)
        for rules in (
            "- Live device commands only between 22:00 and 05:00.",
            "- No device commands before 22:00.\n- No device commands after 05:00.",
        ):
            with self.subTest(rules):
                win, why = windows.compute_window([], rules, now=at(14, 0))
                self.assertEqual(win, "2026-12-09 22:00-22:05 UTC", why)
                self.assertIn("respects qa-rules.md", why)
                self.assertEqual(windows.compute_window([], rules, now=at(2, 0))[0], "2026-12-09 02:05-02:10 UTC")
                self.assertEqual(windows.compute_window([], rules, now=at(4, 52))[0], "2026-12-09 04:55-05:00 UTC")
                self.assertEqual(windows.compute_window([], rules, now=at(4, 57))[0], "2026-12-09 22:00-22:05 UTC")
                self.assertEqual(  # a window over midnight is inside the night
                    windows.compute_window([], rules, now=at(23, 52), duration_min=10)[0],
                    "2026-12-09 23:55 to 2026-12-10 00:05 UTC",
                )

    def test_a_time_breaks_the_rules_as_the_solver_reads_them(self):
        """rule_conflict (the dispatch gate's clock) and compute_window read qa-rules.md alike: every window the solver
        proposes keeps to the rules, and a time it would skip breaks them."""
        from datetime import timedelta

        from qa_sdet import safety_rules

        for rules in (
            "- Live device commands only between 22:00 and 05:00.",
            "- Allowed hours 08:00-17:00; avoid 12:00-13:00\n- Weekdays only.",
            "- No device commands before 07:00.",
        ):
            wr = safety_rules.parse(rules).window
            for hours in range(0, 24 * 7, 5):
                now = datetime(2026, 12, 9, 0, 3, tzinfo=UTC) + timedelta(hours=hours)
                win, why = windows.compute_window([], rules, now=now)
                start, end = windows.parse_window(win, now)
                with self.subTest(rules=rules, now=now):
                    self.assertEqual(windows.rule_conflict(wr, start, end), "", win)
        wr = safety_rules.parse("- Allowed hours 08:00-17:00; avoid 12:00-13:00\n- Weekdays only.").window
        at = lambda d, h, m: datetime(2026, 12, d, h, m, tzinfo=UTC)
        for start, end, said in (
            (at(9, 7, 55), at(9, 8, 5), "before 08:00"),
            (at(9, 16, 58), at(9, 17, 3), "after 17:00"),
            (at(9, 11, 58), at(9, 12, 3), "inside the blocked time 12:00-13:00"),
            (at(12, 9, 0), at(12, 9, 5), "on a weekend (weekdays only)"),
            (at(9, 9, 0), at(9, 9, 5), ""),
        ):
            self.assertEqual(windows.rule_conflict(wr, start, end), said)

    def test_a_window_too_long_or_short_or_into_the_weekend_breaks_the_rules(self):
        """Found by the audit: rule_conflict read no length limit (a 5-hour window passed `at most 10 minutes`) and
        weekdays only by the start alone (Friday 23:55 to Saturday 00:05 passed). The solver keeps to both."""
        from qa_sdet import safety_rules

        at = lambda d, h, m: datetime(2026, 12, d, h, m, tzinfo=UTC)  # 2026-12-11 is a Friday
        wr = safety_rules.parse("- Keep windows at most 10 minutes.\n- Windows at least 5 minutes.").window
        self.assertEqual(windows.rule_conflict(wr, at(9, 10, 0), at(9, 15, 0)), "longer than 10 min")
        self.assertEqual(windows.rule_conflict(wr, at(9, 10, 0), at(9, 10, 3)), "shorter than 5 min")
        self.assertEqual(windows.rule_conflict(wr, at(9, 10, 0), at(9, 10, 10)), "")
        weekdays = "- Weekdays only."
        wr = safety_rules.parse(weekdays).window
        self.assertEqual(windows.rule_conflict(wr, at(11, 23, 55), at(12, 0, 5)), "on a weekend (weekdays only)")
        self.assertEqual(windows.rule_conflict(wr, at(11, 23, 50), at(12, 0, 0)), "")  # ends as Saturday begins
        self.assertEqual(windows.rule_conflict(wr, at(11, 9, 0), at(14, 9, 0)), "on a weekend (weekdays only)")
        # the solver proposes no window that runs into the weekend, and every window it proposes keeps to the rules
        win, why = windows.compute_window([], weekdays, now=at(11, 23, 52), duration_min=10)
        self.assertEqual(win, "2026-12-14 00:00-00:10 UTC", why)
        rules = "- Keep windows at most 10 minutes.\n- Weekdays only."
        for minutes in range(0, 60 * 24 * 3, 7):
            now = at(11, 0, 0) + timedelta(minutes=minutes)
            win, _ = windows.compute_window([], rules, now=now, duration_min=15)
            start, end = windows.parse_window(win, now)
            self.assertEqual(windows.rule_conflict(safety_rules.parse(rules).window, start, end), "", (now, win))

    def test_a_window_read_only_when_its_day_is_a_date(self):
        """Found by the audit: `tomorrow 14:00-14:10` and `12/10/2026 02:00-02:10` read as today's clock range; a window
        whose day is a relative word or a date in another form reads as none (the dispatch gate refuses it)."""
        ref = datetime(2026, 12, 9, 10, 0, tzinfo=UTC)
        for text in (
            "tomorrow 14:00-14:10",
            "Tonight 22:00-22:10 UTC",
            "Friday 22:00-22:10",
            "Fri 22:00-22:10",
            "next Monday 08:00-08:10",
            "12/10/2026 02:00-02:10",
            "10.12.2026 02:00-02:10",
            "Dec 10 02:00-02:10 UTC",
            "10 December 02:00-02:10",
            "2026-12-10 2:00 AM-2:10 AM",
            "2:00-2:10 pm",
        ):
            self.assertIsNone(windows.parse_window(text, ref), text)
        # a date-less clock range is today's, a dated one its date's, as before
        self.assertEqual(
            windows.parse_window("14:00-14:10 UTC", ref),
            (datetime(2026, 12, 9, 14, 0, tzinfo=UTC), datetime(2026, 12, 9, 14, 10, tzinfo=UTC)),
        )
        self.assertEqual(
            windows.parse_window("2026-12-10 02:00-02:10 UTC (America/Chicago)", ref),
            (datetime(2026, 12, 10, 2, 0, tzinfo=UTC), datetime(2026, 12, 10, 2, 10, tzinfo=UTC)),
        )
        # a busy time the precheck saw is still read as it was: the solver keeps clear of it
        seen = [windows.Seen(busy=("tomorrow 10:00-10:30",), observed="busy")]
        self.assertEqual(windows.compute_window(seen, now=ref)[0], "2026-12-09 10:30-10:35 UTC")

    def test_a_window_s_zone_is_read_or_the_window_is_none(self):
        """#174: a zone abbreviation (`EST`) was ignored and read in the agency zone, `UTC+1` read as UTC: the gate ran
        a timed action outside its window. A word after the clock range that is neither an IANA zone nor an offset
        makes the window unreadable; `UTC+N` and `GMT+N` are offsets."""
        from zoneinfo import ZoneInfo

        ref = datetime(2026, 12, 9, 12, 0, tzinfo=ZoneInfo("America/Chicago"))
        utc = lambda h, m, d=10: datetime(2026, 12, d, h, m, tzinfo=UTC)
        for text in (
            "2026-12-10 14:00-14:10 EST",
            "2026-12-10 14:00-14:10 CST",
            "2026-12-10 14:00-14:10 ET",
            "2026-12-10 14:00-14:10 Eastern",
            "2026-12-10 14:00-14:10 (Chicago time)",
            "2026-12-10 14:00-14:10 Not/A_Zone",
            "2026-12-10 14:00 to 2026-12-10 14:10 EST",
        ):
            self.assertIsNone(windows.parse_window(text, ref), text)
        for text, want in (
            ("2026-12-10 14:00-14:10 UTC+1", (utc(13, 0), utc(13, 10))),
            ("2026-12-10 14:00-14:10 GMT+1", (utc(13, 0), utc(13, 10))),
            ("2026-12-10 14:00-14:10 UTC+01:00", (utc(13, 0), utc(13, 10))),
            ("2026-12-10 14:00-14:10 UTC-5", (utc(19, 0), utc(19, 10))),
            ("2026-12-10 14:00-14:10 UTC +05:30", (utc(8, 30), utc(8, 40))),
            ("2026-12-10 14:00-14:10 GMT", (utc(14, 0), utc(14, 10))),
            ("2026-12-10 14:00-14:10 America/New_York", (utc(19, 0), utc(19, 10))),
            ("2026-12-10 14:00-14:10 (America/New_York)", (utc(19, 0), utc(19, 10))),
            ("2026-12-10 14:00-14:10", (utc(20, 0), utc(20, 10))),  # no zone: the agency's
            ("2026-12-10 14:00-14:10; approved by the user", (utc(20, 0), utc(20, 10))),
            ("2026-12-10 14:00 to 2026-12-10 14:10 UTC+1", (utc(13, 0), utc(13, 10))),
            ("14:00-14:10 UTC+1", (utc(13, 0, 9), utc(13, 10, 9))),
        ):
            self.assertEqual(windows.parse_window(text, ref), want, text)
        # the solver's own texts still read back
        win, _ = windows.compute_window([], now=ref, tz="Europe/London")
        self.assertEqual(win, "2026-12-09 18:05-18:10 UTC (Europe/London)")
        self.assertEqual(windows.parse_window(win, ref), (utc(18, 5, 9), utc(18, 10, 9)))

    def test_busy_times_in_any_form_keep_the_solver_clear(self):
        """#175: a busy time written with a 12-hour clock, as a dated single time, with a relative word or as recurring
        was read as another time, and the solver proposed a window on top of it. An undated busy time is busy on every
        day the solver considers; one it can't read is said in its reason."""
        from zoneinfo import ZoneInfo

        chi = ZoneInfo("America/Chicago")
        at = lambda h, m: datetime(2026, 12, 9, h, m, tzinfo=chi)
        seen = lambda *busy, observed="busy": [windows.Seen(busy=busy, observed=observed)]
        win, why = windows.compute_window(seen("2:00 PM-2:30 PM"), now=at(13, 58))
        self.assertEqual(win, "2026-12-09 14:30-14:35 -06:00 (America/Chicago)", why)
        rules = "- Live commands only between 14:00 and 14:30"
        for busy, observed, want in (
            (("2026-12-10 14:00",), "busy", "14:05-14:10"),
            (("tomorrow 14:00-14:20",), "busy", "14:20-14:25"),
            (("14:00-14:20 daily",), "busy", "14:20-14:25"),
            ((), "a scheduled task runs daily at 14:00", "14:05-14:10"),
            (("2:00 pm-2:20 pm",), "busy", "14:20-14:25"),
            (("2026-12-10 14:00-14:20",), "busy", "14:20-14:25"),
        ):
            with self.subTest(busy=busy, observed=observed):
                win, why = windows.compute_window(seen(*busy, observed=observed), rules, now=at(15, 0))
                self.assertEqual(win, f"2026-12-10 {want} -06:00 (America/Chicago)", why)
        win, why = windows.compute_window(seen("sometime after lunch"), now=at(9, 0))
        self.assertEqual(win, "2026-12-09 09:05-09:10 -06:00 (America/Chicago)")
        self.assertIn("could not read the busy time 'sometime after lunch'", why)

    def test_a_window_s_length_is_the_time_that_passes(self):
        """#179: a window's length was measured on the wall clock, so across a daylight-saving change the gate refused
        the solver's own window, and a 120-minute window passed `at most 60 minutes`."""
        from zoneinfo import ZoneInfo

        from qa_sdet import safety_rules

        rules = "- Live commands only between 08:00 and 04:15\n- Keep windows at least 5 minutes."
        london = ZoneInfo("Europe/London")
        now = datetime(2026, 10, 25, 0, 53, tzinfo=UTC)  # 01:53 BST, an hour before the clocks go back
        win, why = windows.compute_window([], rules, now=now, tz="Europe/London")
        start, end = windows.parse_window(win, now)
        self.assertEqual(end - start, timedelta(minutes=5), win)
        wr = safety_rules.parse(rules).window
        self.assertEqual(windows.rule_conflict(wr, start.astimezone(london), end.astimezone(london)), "", win)
        chi = ZoneInfo("America/Chicago")  # 2026-11-01 01:30 CDT to 02:30 CST: 120 minutes
        start, end = datetime(2026, 11, 1, 1, 30, tzinfo=chi), datetime(2026, 11, 1, 2, 30, tzinfo=chi)
        at_most = safety_rules.parse("- Keep windows at most 60 minutes.").window
        self.assertEqual(windows.rule_conflict(at_most, start, end), "longer than 60 min")

    def test_a_short_window_is_warned(self):
        """A rule-capped window under 5 min says it will likely run out; a 5-min one does not."""
        now = datetime(2026, 12, 8, 20, 0, tzinfo=UTC)
        win_short, why_short = windows.compute_window(
            [], "- Keep windows at most 3 minutes.", now=now, tz="America/Chicago"
        )
        self.assertEqual(win_short, "2026-12-08 14:05-14:08 -06:00 (America/Chicago)")
        self.assertIn("warning: 3 min is under the 5-min realistic explorer runtime", why_short)
        self.assertIn("will likely run out", windows.short_window_warning("2026-12-08 14:00-14:03 -06:00", now))
        self.assertEqual(windows.short_window_warning("2026-12-08 14:00-14:05 -06:00", now), "")
        self.assertEqual(windows.short_window_warning("as soon as possible", now), "")
        with self.assertRaises(core.BadInput):
            windows.compute_window([], now=now, tz="Not/A_Real_Zone")

    def test_window_math_overnight_blackouts_dst_iso_and_compound_rules(self):
        """Regression tests for overnight blackouts, DST fall-back/spring-forward, ISO parse_window ordering and
        reversed explicit dates (semicolon-separated rules and multiple blackouts per line: test_safety_rules)."""
        # 1. Overnight blackout (22:00-06:00) carried over from yesterday blocks 02:00 -> jumps to 06:00
        win_night, _ = windows.compute_window(
            [], "- Blackout 22:00-06:00.", now=datetime(2026, 12, 8, 2, 0, tzinfo=UTC)
        )
        self.assertEqual(win_night, "2026-12-08 06:00-06:05 UTC")
        # Overnight blackout starting same evening blocks 23:30 -> rolls to next day 06:00
        win_late, _ = windows.compute_window(
            [], "- Blackout 22:00-06:00.", now=datetime(2026, 12, 8, 23, 30, tzinfo=UTC)
        )
        self.assertEqual(win_late, "2026-12-09 06:00-06:05 UTC")

        # 2. DST fall-back (America/Chicago 2026-11-01): fold=1 (07:10 UTC = 01:10 CST -06:00) never emits expired -05:00
        fb_now = datetime(2026, 11, 1, 7, 10, tzinfo=UTC)
        win_fb, _ = windows.compute_window([], now=fb_now, tz="America/Chicago")
        self.assertEqual(win_fb, "2026-11-01 01:15-01:20 -06:00 (America/Chicago)")
        self.assertEqual(
            windows.parse_window(win_fb or "", fb_now),
            (datetime(2026, 11, 1, 7, 15, tzinfo=UTC), datetime(2026, 11, 1, 7, 20, tzinfo=UTC)),
        )
        # Fall-back straddling boundary (06:50 UTC = 01:50 CDT -05:00 -> 01:55 -05:00 to 01:10 -06:00) round-trips
        fb_straddle = datetime(2026, 11, 1, 6, 50, tzinfo=UTC)
        win_fbs, _ = windows.compute_window([], now=fb_straddle, duration_min=15, tz="America/Chicago")
        self.assertEqual(win_fbs, "2026-11-01T01:55-05:00 to 2026-11-01T01:10-06:00 (America/Chicago)")
        self.assertEqual(
            windows.parse_window(win_fbs or "", fb_straddle),
            (datetime(2026, 11, 1, 6, 55, tzinfo=UTC), datetime(2026, 11, 1, 7, 10, tzinfo=UTC)),
        )

        # 3. DST spring-forward (America/Chicago 2026-03-08): 02:00-02:59 does not exist -> never emitted
        sf_now = datetime(2026, 3, 8, 7, 56, tzinfo=UTC)  # 01:56 CST
        win_sf, _ = windows.compute_window([], now=sf_now, tz="America/Chicago")
        self.assertEqual(win_sf, "2026-03-08 03:00-03:05 -05:00 (America/Chicago)")
        self.assertEqual(
            windows.parse_window(win_sf or "", sf_now),
            (datetime(2026, 3, 8, 8, 0, tzinfo=UTC), datetime(2026, 3, 8, 8, 5, tzinfo=UTC)),
        )
        sf_straddle = datetime(2026, 3, 8, 7, 50, tzinfo=UTC)  # 01:50 CST -> 01:55 -06:00 to 03:10 -05:00
        win_sfs, _ = windows.compute_window([], now=sf_straddle, duration_min=15, tz="America/Chicago")
        self.assertEqual(win_sfs, "2026-03-08T01:55-06:00 to 2026-03-08T03:10-05:00 (America/Chicago)")
        self.assertEqual(
            windows.parse_window(win_sfs or "", sf_straddle),
            (datetime(2026, 3, 8, 7, 55, tzinfo=UTC), datetime(2026, 3, 8, 8, 10, tzinfo=UTC)),
        )

        # 4. parse_window: ISO without seconds parsed before the dated range; reversed explicit end date -> None
        ref = datetime(2026, 12, 8, 10, 0, tzinfo=UTC)
        self.assertEqual(
            windows.parse_window("2026-12-08T14:00-06:00 to 2026-12-08T14:15-06:00", ref),
            (datetime(2026, 12, 8, 20, 0, tzinfo=UTC), datetime(2026, 12, 8, 20, 15, tzinfo=UTC)),
        )
        self.assertIsNone(windows.parse_window("2026-12-09 14:00 to 2026-12-08 14:15 UTC", ref))
        self.assertIsNone(windows.parse_window("2026-12-08 14:00 to 2026-12-08 13:00 UTC", ref))

    def test_a_window_written_in_an_agency_zone_round_trips(self):
        now = datetime(2026, 12, 8, 20, 0, tzinfo=UTC)  # 14:00 CST (America/Chicago)
        win, _ = windows.compute_window([], now=now, tz="America/Chicago")
        self.assertEqual(win, "2026-12-08 14:05-14:10 -06:00 (America/Chicago)")
        self.assertEqual(
            windows.parse_window(win or "", now),
            (datetime(2026, 12, 8, 20, 5, tzinfo=UTC), datetime(2026, 12, 8, 20, 10, tzinfo=UTC)),
        )
        self.assertEqual(getattr(windows.load_zone("America/Chicago"), "key", None), "America/Chicago")
        for bad in ("", "Not/A_Real_Zone", "../etc/passwd"):
            self.assertIsNone(windows.load_zone(bad), bad)


if __name__ == "__main__":
    unittest.main()

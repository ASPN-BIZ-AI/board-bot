import unittest
from datetime import date, datetime, timedelta, timezone

from boardbot.planner import LANE
from boardbot.schedule import (CLOSE, DATES, Row, ScheduleFields, Update, effort_days, guess_task,
                               is_week_lane, plan_schedule, span, task_rules, week_of)

NOW = datetime(2026, 11, 30, 3, 0, tzinfo=timezone.utc)
FIELDS = ScheduleFields()
LANES = ["alice 2026", "2025년"]
RULES = task_rules([
    ("1.1 Platform", "키워드: PLT"),
    ("3.1 Tax · 공통", None),
    ("3.2 Tax · withholding", ""),
    ("4.1 Patent · 자동화 공통", "키워드: ipp, easy"),
    ("4.2 Patent · Acme", None),
    ("7.2 Misc", "Other"),
], {"3.2": ["wht"]})


def row(title="card", minutes_ago=10, kind="ISSUE", closed=True, **values):
    values.setdefault(FIELDS.owner, "alice")
    return Row("item", title, NOW - timedelta(minutes=minutes_ago), values, "issue", kind=kind, closed=closed)


def plan(*rows):
    return plan_schedule(rows, lanes=LANES, rules=RULES, fields=FIELDS, now=NOW,
                         settle=timedelta(minutes=2))


class SpanTest(unittest.TestCase):
    def test_starts_on_monday_and_runs_for_effort(self):
        self.assertEqual(span(date(2026, 11, 27), 2), ("2026-11-23", "2026-11-24"))

    def test_half_day_rounds_up_to_one_day(self):
        self.assertEqual(span(date(2026, 11, 27), 0.5), ("2026-11-23", "2026-11-23"))

    def test_unknown_effort_is_a_full_week(self):
        self.assertEqual(span(date(2026, 11, 27), None), ("2026-11-23", "2026-11-27"))

    def test_effort_is_capped_at_a_week(self):
        self.assertEqual(span(date(2026, 11, 27), 9), ("2026-11-23", "2026-11-27"))

    def test_thursday_lane_still_starts_on_monday(self):
        self.assertEqual(span(date(2025, 10, 2), 1)[0], "2025-09-29")


class ReadTest(unittest.TestCase):
    def test_effort_label_wins_over_number(self):
        self.assertEqual(effort_days(row(**{FIELDS.effort: "1.5일 · 30%", FIELDS.days: 4.0}), FIELDS), 1.5)

    def test_effort_falls_back_to_number(self):
        self.assertEqual(effort_days(row(**{FIELDS.days: 3.0}), FIELDS), 3.0)

    def test_week_ignores_non_date_lanes(self):
        self.assertIsNone(week_of(row(**{"alice 2026": "Pending"}), LANES))
        self.assertEqual(week_of(row(**{"2025년": "2025-12-05"}), LANES), date(2025, 12, 5))

    def test_lane_detection(self):
        self.assertTrue(is_week_lane("alice 2026", LANE))
        self.assertTrue(is_week_lane("2025년", LANE))
        self.assertTrue(is_week_lane("2026년 상반기", LANE))
        self.assertTrue(is_week_lane("2026년 하반기", LANE))
        self.assertFalse(is_week_lane("작성자", LANE))


class RulesTest(unittest.TestCase):
    def test_keywords_come_from_names_descriptions_and_aliases(self):
        rules = {rule.option: rule.keywords for rule in RULES}
        self.assertEqual(rules["1.1 Platform"], ("plt",))
        self.assertEqual(rules["3.1 Tax · 공통"], ())
        self.assertEqual(rules["3.2 Tax · withholding"], ("withholding", "wht"))
        self.assertEqual(rules["4.1 Patent · 자동화 공통"], ("ipp", "easy"))
        self.assertEqual(next(r for r in RULES if r.option == "3.1 Tax · 공통").broad, ("tax",))


class GuessTest(unittest.TestCase):
    def test_rules_without_keywords_are_ignored(self):
        self.assertNotIn("7.2 Misc", [rule.option for rule in RULES])

    def test_longest_keyword_wins(self):
        self.assertEqual(guess_task("[Tax] withholding upload", RULES), "3.2 Tax · withholding")

    def test_hyphen_separator_is_accepted(self):
        rules = task_rules([("3.9 세무 - 종합소득세", None), ("5.15 고객사 | 신규사", None)])
        self.assertEqual([r.keywords for r in rules], [("종합소득세",), ("신규사",)])

    def test_specific_keyword_beats_area_word(self):
        self.assertEqual(guess_task("[Tax] withholding upload", RULES), "3.2 Tax · withholding")

    def test_area_word_alone_picks_common_task(self):
        self.assertEqual(guess_task("[Tax] meeting", RULES), "3.1 Tax · 공통")

    def test_tag_beats_title_body(self):
        self.assertEqual(guess_task("[PLT] withholding reminder feature", RULES), "1.1 Platform")

    def test_alias_matches(self):
        self.assertEqual(guess_task("WHT upload", RULES), "3.2 Tax · withholding")

    def test_fewer_keywords_break_ties(self):
        self.assertEqual(guess_task("[Acme easy] fix", RULES), "4.2 Patent · Acme")

    def test_case_insensitive(self):
        self.assertEqual(guess_task("[plt] login", RULES), "1.1 Platform")

    def test_no_match(self):
        self.assertIsNone(guess_task("lunch", RULES))


class PlanTest(unittest.TestCase):
    def test_fills_dates_and_task(self):
        updates = plan(row("[Tax] return", **{"alice 2026": "2026-11-27", FIELDS.effort: "2일 · 40%"}))
        self.assertEqual(updates, [Update("item", DATES, "2026-11-23 2026-11-24", "issue"),
                                   Update("item", FIELDS.days, "2"),
                                   Update("item", FIELDS.task, "3.1 Tax · 공통")])

    def test_nothing_when_up_to_date(self):
        self.assertEqual(plan(row("[Tax] return", **{"alice 2026": "2026-11-27", FIELDS.effort: "2일 · 40%", FIELDS.days: 2.0,
                                                     FIELDS.start: "2026-11-23", FIELDS.end: "2026-11-24",
                                                     FIELDS.task: "3.2 Tax · withholding"})), [])

    def test_moving_a_card_moves_its_dates(self):
        updates = plan(row(**{"alice 2026": "2026-12-04", FIELDS.start: "2026-11-23", FIELDS.end: "2026-11-27",
                              FIELDS.task: "x"}))
        self.assertEqual(updates, [Update("item", DATES, "2026-11-30 2026-12-04", "issue")])

    def test_drafts_get_no_dates(self):
        self.assertEqual(plan(row(kind="DRAFT_ISSUE", **{"alice 2026": "2026-12-04", FIELDS.task: "x"})), [])

    def test_week_field_is_a_lane(self):
        updates = plan_schedule([row(**{FIELDS.week: "2026-12-04", FIELDS.task: "x"})], lanes=[FIELDS.week],
                                rules=RULES, fields=FIELDS, now=NOW, settle=timedelta(minutes=2))
        self.assertEqual(updates, [Update("item", DATES, "2026-11-30 2026-12-04", "issue")])

    def test_open_card_of_a_past_week_is_closed(self):
        done = {"alice 2026": "2026-11-27", FIELDS.task: "x", FIELDS.start: "2026-11-23", FIELDS.end: "2026-11-27"}
        self.assertEqual(plan(row(closed=False, **done)), [Update("item", CLOSE, "", "issue")])
        current = {**done, "alice 2026": "2026-12-04", FIELDS.start: "2026-11-30", FIELDS.end: "2026-12-04"}
        self.assertEqual(plan(row(closed=False, **current)), [])

    def test_only_member_repositories_are_closed(self):
        done = {"alice 2026": "2026-11-27", FIELDS.task: "x", FIELDS.start: "2026-11-23", FIELDS.end: "2026-11-27"}
        card = Row("item", "card", NOW - timedelta(hours=1), {FIELDS.owner: "alice", **done}, "issue",
                   kind="ISSUE", closed=False, repository="elsewhere")
        updates = plan_schedule([card], lanes=LANES, rules=RULES, fields=FIELDS, now=NOW,
                                settle=timedelta(minutes=2), closable=frozenset({"team-a"}))
        self.assertEqual(updates, [])

    def test_effort_number_follows_label(self):
        updates = plan(row(**{FIELDS.effort: "1.5일 · 30%", FIELDS.days: 1.0, FIELDS.task: "x"}))
        self.assertEqual(updates, [Update("item", FIELDS.days, "1.5")])

    def test_imported_effort_number_is_kept(self):
        card = row(**{FIELDS.effort: "1일 · 20%", FIELDS.days: 1.2, FIELDS.imported: "abc", FIELDS.task: "x"})
        self.assertEqual(plan(card), [])

    def test_imported_effort_number_is_filled_when_missing(self):
        card = row(**{FIELDS.effort: "1일 · 20%", FIELDS.imported: "abc", FIELDS.task: "x"})
        self.assertEqual(plan(card), [Update("item", FIELDS.days, "1")])

    def test_never_overwrites_a_chosen_task(self):
        updates = plan(row("[Tax]", **{FIELDS.task: "1.1 Platform"}))
        self.assertEqual(updates, [])

    def test_skips_cards_being_edited(self):
        self.assertEqual(plan(row("[Tax]", minutes_ago=1, **{"alice 2026": "2026-11-27"})), [])

    def test_skips_cards_without_author(self):
        card = Row("item", "[Tax]", NOW - timedelta(hours=1), {"alice 2026": "2026-11-27"})
        self.assertEqual(plan(card), [])


if __name__ == "__main__":
    unittest.main()

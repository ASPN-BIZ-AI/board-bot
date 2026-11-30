import unittest

from boardbot.classify import Suggestion, classify, fallback_task, learn_tags, next_name, tag_of
from boardbot.schedule import task_rules

OPTIONS = ["1.1 AAA · 플랫폼", "3.1 세무 · 공통", "3.2 세무 · 원천세", "5.1 고객사 · KCC", "7.2 사내 · 기타"]
RULES = task_rules([(name, None) for name in OPTIONS], {"1.1": ["AAA"]})


def run(titles, examples=(), advisor=None, options=OPTIONS):
    return classify(titles, rules=RULES, options=options, examples=examples, advisor=advisor)


class LayerTest(unittest.TestCase):
    def test_names_first(self):
        self.assertEqual(run(["[세무] 원천세 오류"]).tasks, {"[세무] 원천세 오류": "3.2 세무 · 원천세"})

    def test_learned_tag(self):
        examples = [("[모니터링] a", "1.1 AAA · 플랫폼"), ("[모니터링] b", "1.1 AAA · 플랫폼")]
        outcome = run(["[모니터링] c"], examples)
        self.assertEqual(outcome.tasks["[모니터링] c"], "1.1 AAA · 플랫폼")
        self.assertEqual(outcome.source["learned"], 1)

    def test_inconsistent_tags_are_not_learned(self):
        self.assertEqual(learn_tags([("[x] a", "A"), ("[x] b", "B")]), {})

    def test_model_picks_existing_task(self):
        advisor = lambda titles, options: {titles[0]: Suggestion(task="5.1 고객사 · KCC")}
        self.assertEqual(run(["케이씨씨 미팅"], advisor=advisor).tasks["케이씨씨 미팅"], "5.1 고객사 · KCC")

    def test_model_cannot_invent_existing_names(self):
        advisor = lambda titles, options: {titles[0]: Suggestion(task="9.9 없는 과제")}
        self.assertEqual(run(["뭔가"], advisor=advisor).tasks["뭔가"], "7.2 사내 · 기타")

    def test_broken_model_is_ignored(self):
        def advisor(titles, options):
            raise TimeoutError
        self.assertEqual(run(["fdf"], advisor=advisor).tasks["fdf"], "7.2 사내 · 기타")


class NewTaskTest(unittest.TestCase):
    def test_recurring_unknown_tag_becomes_a_task(self):
        outcome = run(["[삼성전자] 미팅", "[삼성전자] 요구사항"])
        [new] = outcome.new
        self.assertEqual((new.name, new.color), ("9.1 신규 - 삼성전자", "GRAY"))
        self.assertEqual(set(outcome.tasks.values()), {new.name})

    def test_model_places_and_names_new_work(self):
        advisor = lambda titles, options: {t: Suggestion(new_area=5, new_name="삼성전자") for t in titles}
        [new] = run(["[SEC] 미팅", "[SEC] 견적"], advisor=advisor).new
        self.assertEqual((new.name, new.color), ("5.2 고객사 - 삼성전자", "PURPLE"))

    def test_one_off_tag_goes_to_other(self):
        outcome = run(["[잡담] 한 번"])
        self.assertEqual((outcome.new, outcome.tasks["[잡담] 한 번"]), ([], "7.2 사내 · 기타"))

    def test_no_new_tasks_without_room(self):
        crowded = OPTIONS + [f"9.{i} 신규 - x{i}" for i in range(1, 44)]
        outcome = run(["[새일] a", "[새일] b"], options=crowded)
        self.assertEqual(outcome.new, [])
        self.assertEqual(outcome.source["no_room"], 2)


class HelpersTest(unittest.TestCase):
    def test_tag_of(self):
        self.assertEqual(tag_of("  [ AAA  admin ] x"), "aaa admin")
        self.assertIsNone(tag_of("no tag"))

    def test_next_name_continues_numbering(self):
        self.assertEqual(next_name(3, "종합소득세", OPTIONS), "3.3 세무 - 종합소득세")

    def test_fallback_task(self):
        self.assertEqual(fallback_task(OPTIONS), "7.2 사내 · 기타")
        self.assertIsNone(fallback_task(["1.1 AAA · 플랫폼"]))


if __name__ == "__main__":
    unittest.main()

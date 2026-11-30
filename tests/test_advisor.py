import io
import json
import unittest
from unittest import mock

from boardbot.advisor import GitHubModelsAdvisor


def reply(content):
    body = json.dumps({"choices": [{"message": {"content": json.dumps(content)}}]}).encode()
    response = io.BytesIO(body)
    response.__enter__ = lambda self=response: self
    response.__exit__ = lambda *args: False
    return mock.MagicMock(__enter__=lambda s: io.BytesIO(body), __exit__=lambda *a: False)


class AdvisorTest(unittest.TestCase):
    def test_parses_tasks_and_new_work(self):
        answer = {"0": {"task": "3.2 세무 · 원천세"}, "1": {"new": {"area": "5", "name": "삼성전자"}}, "9": {"task": "x"}}
        with mock.patch("urllib.request.urlopen", return_value=reply(answer)) as call:
            result = GitHubModelsAdvisor("t")(["원천세 오류", "[SEC] 미팅"], ["3.2 세무 · 원천세"])
        self.assertEqual(result["원천세 오류"].task, "3.2 세무 · 원천세")
        self.assertEqual((result["[SEC] 미팅"].new_area, result["[SEC] 미팅"].new_name), (5, "삼성전자"))
        self.assertEqual(len(result), 2)
        sent = json.loads(call.call_args[0][0].data)
        self.assertEqual(sent["model"], "openai/gpt-4.1-mini")


if __name__ == "__main__":
    unittest.main()

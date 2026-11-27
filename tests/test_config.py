import json
import unittest

from boardbot.config import ConfigError, load_settings, parse_members

MEMBERS = json.dumps({"alice": {"login": "alice-gh", "team": "AI", "repository": "team-a"}})


class ParseMembersTest(unittest.TestCase):
    def test_parses_entries(self):
        member = parse_members(MEMBERS)["alice"]
        self.assertEqual((member.login, member.team, member.repository),
                         ("alice-gh", "AI", "team-a"))

    def test_rejects_invalid_json(self):
        with self.assertRaises(ConfigError):
            parse_members("{not json")

    def test_rejects_incomplete_entry(self):
        with self.assertRaises(ConfigError):
            parse_members(json.dumps({"alice": {"login": "alice-gh"}}))


class LoadSettingsTest(unittest.TestCase):
    ENV = {
        "BOARD_TOKEN": "t",
        "BOARD_ORG": "example",
        "BOARD_PROJECT_NUMBER": "1",
        "BOARD_MEMBERS": MEMBERS,
    }

    def test_loads_required_values(self):
        settings = load_settings(self.ENV)
        self.assertEqual(settings.organization, "example")
        self.assertEqual(settings.project_number, 1)
        self.assertIsNone(settings.notice_repository)

    def test_missing_token_is_an_error(self):
        with self.assertRaisesRegex(ConfigError, "BOARD_TOKEN"):
            load_settings({**self.ENV, "BOARD_TOKEN": ""})

    def test_project_number_must_be_numeric(self):
        with self.assertRaises(ConfigError):
            load_settings({**self.ENV, "BOARD_PROJECT_NUMBER": "one"})


if __name__ == "__main__":
    unittest.main()

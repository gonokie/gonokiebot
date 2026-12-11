import unittest

import ask


def message(author, body=""):
    return {"user": {"login": author}, "body": body}


class AskTests(unittest.TestCase):
    def test_answers_only_when_you_spoke_last(self):
        issue = {**message("gonokie", "Why is CI red?"), "title": "CI"}
        self.assertEqual(ask.latest_author(issue, []), "gonokie")
        self.assertEqual(
            ask.latest_author(issue, [message("gonokiebot[bot]", "Because...")]), "gonokiebot[bot]"
        )
        self.assertEqual(
            ask.latest_author(issue, [message("gonokiebot[bot]"), message("gonokie")]), "gonokie"
        )

    def test_transcript_keeps_the_thread_in_order(self):
        issue = {**message("gonokie", "first"), "title": "Question"}
        text = ask.transcript(issue, [message("gonokiebot[bot]", "reply"), message("gonokie", "follow-up")])
        self.assertLess(text.index("first"), text.index("reply"))
        self.assertLess(text.index("reply"), text.index("follow-up"))


if __name__ == "__main__":
    unittest.main()

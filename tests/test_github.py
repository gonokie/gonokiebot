import unittest

from github import quiet_refs


class QuietRefsTests(unittest.TestCase):
    def test_links_go_through_the_redirect_domain(self):
        text = "[haystack](https://github.com/deepset-ai/haystack/pull/14203) and https://github.com/a/b/issues/2"
        self.assertEqual(
            quiet_refs(text),
            "[haystack](https://redirect.github.com/deepset-ai/haystack/pull/14203)"
            " and https://redirect.github.com/a/b/issues/2",
        )

    def test_references_become_code(self):
        self.assertEqual(quiet_refs("see astral-sh/ruff#31780."), "see `astral-sh/ruff#31780`.")
        self.assertEqual(quiet_refs("zed-industries/gpui#384"), "`zed-industries/gpui#384`")
        self.assertEqual(
            quiet_refs("[up/stream#1](https://github.com/up/stream/pull/1)"),
            "[`up/stream#1`](https://redirect.github.com/up/stream/pull/1)",
        )
        self.assertEqual(quiet_refs("[#384](https://github.com/z/gpui/pull/384)")[:9], "[`#384`](")

    def test_other_links_and_code_are_left_alone(self):
        for text in (
            "https://github.com/gonokie/app/commit/abc123",
            "https://github.com/gonokie/app",
            "`owner/repo#1` stays",
            "```\nhttps://github.com/a/b/pull/1 owner/repo#2\n```",
        ):
            self.assertEqual(quiet_refs(text), text)


if __name__ == "__main__":
    unittest.main()

import unittest
from unittest import mock

import replies

CONFIG = {
    "user": "me",
    "tracker": {"bot_accounts": ["CLAassistant"]},
    "agent": {"provider": "claude-code"},
    "replies": {"enabled": True, "max_per_run": 5},
}
PR = {
    "repo": "up/stream",
    "number": 7,
    "title": "Fix the cache",
    "url": "https://github.com/up/stream/pull/7",
}


def event(id, login, at, body="", kind="User", **extra):
    return {"id": id, "at": at, "user": {"login": login, "type": kind}, "body": body, **extra}


class WaitingTests(unittest.TestCase):
    def test_people_after_your_last_comment_are_waiting(self):
        events = [
            event(1, "maintainer", "2026-12-01", "Why a cache?"),
            event(2, "me", "2026-12-02", "Speed."),
            event(3, "codecov[bot]", "2026-12-03", "Coverage 90%", kind="Bot"),
            event(4, "CLAassistant", "2026-12-03", "Please sign"),
            event(5, "maintainer", "2026-12-04", "Add a test?"),
        ]
        self.assertEqual([e["id"] for e in replies.waiting(events, "me", CONFIG)], [5])

    def test_a_bare_approval_needs_no_reply(self):
        events = [
            event(1, "me", "2026-12-01", "Ready."),
            event(2, "maintainer", "2026-12-02", "", state="APPROVED"),
        ]
        self.assertEqual(replies.waiting(events, "me", CONFIG), [])

    def test_nobody_waits_after_your_reply(self):
        events = [event(1, "maintainer", "2026-12-01", "?"), event(2, "me", "2026-12-02", "Done.")]
        self.assertEqual(replies.waiting(events, "me", CONFIG), [])


class IssueBodyTests(unittest.TestCase):
    def setUp(self):
        self.new = [event(5, "maintainer", "2026-12-04", "@me see #12 ```code```", path="app.py", line=3)]

    def test_quotes_cannot_notify_or_link_anyone(self):
        answer = {"points": ["asks @me to follow #12"], "draft": "Added a test in #13."}
        body = replies.issue_body(CONFIG, PR, self.new, answer, points_only=False)
        self.assertIn("````text\n@me see #12 ```code```\n````", body)
        self.assertIn("asks `@me` to follow `#12`", body)
        self.assertIn("redirect.github.com/up/stream/pull/7", body)
        self.assertTrue(body.endswith("<!-- reply-draft https://github.com/up/stream/pull/7 5 -->"))
        self.assertIn("## Draft reply", body)

    def test_an_approval_without_text_has_no_empty_quote(self):
        approved = [event(6, "maintainer", "2026-12-05", "", state="APPROVED")]
        body = replies.issue_body(CONFIG, PR, approved, {"points": [], "draft": "Thanks!"}, points_only=False)
        self.assertIn("**maintainer** (approved)\n\n## What they're asking", body)

    def test_points_only_projects_get_no_draft(self):
        body = replies.issue_body(
            CONFIG, PR, self.new, {"points": ["wants a test"], "draft": ""}, points_only=True
        )
        self.assertNotIn("## Draft reply", body)
        self.assertIn("in your own words", body)


class FakeGitHub:
    def __init__(self, threads, drafts=()):
        self.threads = threads
        self.drafts = list(drafts)
        self.posted, self.patched = [], []

    def paginate(self, path, **params):
        if path.endswith("/issues") and params.get("labels") == "reply":
            return iter(self.drafts)
        number = path.split("/")[-2]
        kind = path.split("/")[-1]
        return iter(self.threads.get(number, {}).get(kind, []))

    def get(self, path, **params):
        return {"body": "Speeds up lookups."}

    def post(self, path, body):
        self.posted.append((path, body))
        return {"number": 40}

    def patch(self, path, body):
        self.patched.append((path, body))


def node(number, last_login):
    return {
        "number": number,
        "title": "Fix",
        "url": f"https://github.com/up/stream/pull/{number}",
        "repository": {"nameWithOwner": "up/stream"},
        "comments": {
            "nodes": [{"createdAt": "2026-12-04", "author": {"login": last_login, "__typename": "User"}}]
        },
        "reviews": {"nodes": []},
    }


def comment(id, login, at, body):
    return {"id": id, "created_at": at, "user": {"login": login, "type": "User"}, "body": body}


class RunTests(unittest.TestCase):
    def run_with(self, gh, nodes, answer=None):
        answer = answer or {"points": ["wants a test"], "draft": "Added one."}
        with (
            mock.patch.object(replies.tracker, "upstream_prs", return_value=nodes),
            mock.patch.object(replies, "notes_by_path", return_value={}),
            mock.patch.object(replies, "complete_json", return_value=answer) as agent,
            mock.patch("builtins.print"),
        ):
            replies.run(gh, CONFIG, "me/bot")
        return agent

    def test_opens_a_draft_and_closes_stale_ones(self):
        stale = {"number": 3, "body": "<!-- reply-draft https://github.com/up/stream/pull/9 1 -->"}
        gh = FakeGitHub({"7": {"comments": [comment(5, "maintainer", "2026-12-04", "Add a test?")]}}, [stale])
        self.run_with(gh, [node(7, "maintainer")])
        issue = next(body for path, body in gh.posted if path.endswith("/issues"))
        self.assertEqual(issue["labels"], ["reply"])
        self.assertIn("reply-draft https://github.com/up/stream/pull/7 5", issue["body"])
        self.assertEqual(
            gh.patched, [("/repos/me/bot/issues/3", {"state": "closed", "state_reason": "completed"})]
        )

    def test_known_comment_is_not_drafted_again(self):
        known = {"number": 4, "body": "<!-- reply-draft https://github.com/up/stream/pull/7 5 -->"}
        gh = FakeGitHub({"7": {"comments": [comment(5, "maintainer", "2026-12-04", "Add a test?")]}}, [known])
        agent = self.run_with(gh, [node(7, "maintainer")])
        agent.assert_not_called()
        self.assertEqual((gh.posted, gh.patched), ([], []))

    def test_your_own_last_word_needs_no_draft(self):
        gh = FakeGitHub({})
        agent = self.run_with(gh, [node(7, "me")])
        agent.assert_not_called()


if __name__ == "__main__":
    unittest.main()

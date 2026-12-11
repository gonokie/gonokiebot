import datetime as dt
import unittest

import tracker

NOW = dt.datetime(2026, 12, 11, 12, tzinfo=dt.UTC)


def pr(**overrides):
    base = {
        "number": 1,
        "title": "Fix a bug",
        "url": "https://github.com/up/stream/pull/1",
        "isDraft": False,
        "updatedAt": "2026-12-10T12:00:00Z",
        "mergeable": "MERGEABLE",
        "reviewDecision": None,
        "repository": {"nameWithOwner": "up/stream"},
        "commits": {"nodes": [{"commit": {"statusCheckRollup": {"state": "SUCCESS"}}}]},
        "comments": {"nodes": []},
        "reviews": {"nodes": []},
    }
    return {**base, **overrides}


def kinds(item):
    return [flag.kind for flag in tracker.pr_flags(item, "gonokie", NOW, quiet_days=14)]


class PrFlagTests(unittest.TestCase):
    def test_healthy_pull_request_has_no_flags(self):
        self.assertEqual(kinds(pr()), [])

    def test_failing_ci_conflict_and_requested_changes(self):
        item = pr(
            commits={"nodes": [{"commit": {"statusCheckRollup": {"state": "FAILURE"}}}]},
            mergeable="CONFLICTING",
            reviewDecision="CHANGES_REQUESTED",
        )
        self.assertEqual(kinds(item), ["ci", "conflict", "changes"])

    def test_reply_needed_only_when_a_person_spoke_last(self):
        person = {"login": "maintainer", "__typename": "User"}
        bot = {"login": "codspeed", "__typename": "Bot"}
        me = {"login": "gonokie", "__typename": "User"}
        waiting = pr(comments={"nodes": [{"createdAt": "2026-12-10T10:00:00Z", "author": person}]})
        self.assertEqual(kinds(waiting), ["reply"])
        answered = pr(
            comments={"nodes": [{"createdAt": "2026-12-10T11:00:00Z", "author": me}]},
            reviews={"nodes": [{"submittedAt": "2026-12-10T10:00:00Z", "author": person}]},
        )
        self.assertEqual(kinds(answered), [])
        bot_only = pr(comments={"nodes": [{"createdAt": "2026-12-10T10:00:00Z", "author": bot}]})
        self.assertEqual(kinds(bot_only), [])

    def test_quiet_after_the_configured_days(self):
        self.assertEqual(kinds(pr(updatedAt="2026-11-20T12:00:00Z")), ["quiet"])


class DashboardTests(unittest.TestCase):
    def test_state_round_trips_so_only_new_problems_notify(self):
        item = pr(mergeable="CONFLICTING")
        problems = {item["url"]: tracker.pr_flags(item, "gonokie", NOW, 14)}
        body, attention = tracker.render(NOW, [item], problems, [], {}, [])
        self.assertEqual(tracker.previous_keys({"body": body}), set(attention))
        self.assertIn("merge conflict", body)


class PushTests(unittest.TestCase):
    def test_commit_ci_summary(self):
        done = {"status": "completed", "conclusion": "success"}
        self.assertEqual(tracker.commit_ci([]), "none")
        self.assertEqual(tracker.commit_ci([done]), "success")
        self.assertEqual(tracker.commit_ci([done, {"status": "in_progress", "conclusion": None}]), "pending")
        self.assertEqual(
            tracker.commit_ci([done, {"status": "completed", "conclusion": "failure"}]), "failure"
        )

    def test_failing_push_needs_you(self):
        push = {"repo": "gonokie/app", "branch": "main", "sha": "abc1234def", "at": "2026-12-11T10:00:00Z"}
        body, attention = tracker.render(
            NOW, [], {}, [], {}, [], [{**push, "title": "Fix it", "ci": "failure"}]
        )
        self.assertIn("ci failing on your latest push", body)
        self.assertEqual(len(attention), 1)
        body, attention = tracker.render(
            NOW, [], {}, [], {}, [], [{**push, "title": "Fix it", "ci": "success"}]
        )
        self.assertEqual(attention, {})
        self.assertIn("gonokie/app:main", body)


if __name__ == "__main__":
    unittest.main()

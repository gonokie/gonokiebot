import datetime as dt
import json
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

    def test_maintainer_only_statuses_are_not_failures(self):
        vercel = {
            "__typename": "StatusContext",
            "state": "FAILURE",
            "description": "Authorization required to deploy.",
        }
        cla = {"__typename": "StatusContext", "state": "SUCCESS", "description": "CLA signed"}
        rollup = {"state": "FAILURE", "contexts": {"nodes": [vercel, cla]}}
        item = pr(commits={"nodes": [{"commit": {"statusCheckRollup": rollup}}]})
        self.assertEqual(tracker.ci_state(item), "waiting")
        self.assertEqual(kinds(item), [])
        tests = {"__typename": "CheckRun", "name": "tests", "status": "COMPLETED", "conclusion": "FAILURE"}
        rollup["contexts"]["nodes"].append(tests)
        self.assertEqual(tracker.ci_state(item), "failure")

    def test_bots_posting_as_users_are_not_waiting_on_you(self):
        comment = {
            "createdAt": "2026-12-11T08:58:00Z",
            "author": {"login": "CLAassistant", "__typename": "User"},
        }
        item = pr(comments={"nodes": [comment]})
        flags = tracker.pr_flags(item, "gonokie", NOW, 14, ["CLAassistant"])
        self.assertEqual([flag.kind for flag in flags], [])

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

    def test_one_row_per_item_with_every_reason(self):
        item = pr(mergeable="CONFLICTING", reviewDecision="CHANGES_REQUESTED")
        problems = {item["url"]: tracker.pr_flags(item, "gonokie", NOW, 14)}
        body, attention = tracker.render(NOW, [item], problems, [], {}, [])
        self.assertEqual(len(attention), 2)  # mentions stay per problem
        needs_you = body.split("## needs you")[1].split("##")[0]
        self.assertEqual(needs_you.count("](https://redirect.github.com/"), 1)
        self.assertIn("merge conflict<br>changes requested", needs_you)
        self.assertIn("**1 needs you**", body)

    def test_healthy_repositories_fold_into_one_line(self):
        repos = [
            {"full_name": f"gonokie/r{n}", "name": f"r{n}", "html_url": f"https://github.com/gonokie/r{n}"}
            for n in range(3)
        ]
        flags = {"gonokie/r1": [tracker.Flag("ci:CI", "CI workflow failing")]}
        body, _ = tracker.render(NOW, [], {}, repos, flags, [])
        self.assertIn("2 of 3 repositories healthy", body)
        state = json.loads(tracker.STATE.search(body).group(1))
        self.assertEqual(state["summary"]["healthy"], 2)
        self.assertEqual(state["summary"]["repos"], 3)
        self.assertIn("<summary>2 healthy", body)
        self.assertIn("| [gonokie/r1](https://github.com/gonokie/r1) | CI workflow failing |", body)


class BranchGitHub:
    def __init__(self, head, runs, missing=False):
        self.head, self.runs, self.missing = head, runs, missing

    def get(self, path, **params):
        if "/branches/" in path:
            if self.missing:
                raise tracker.GitHubError(404, "Branch not found")
            return {"commit": self.head}
        return {"check_runs": self.runs}


class PushTests(unittest.TestCase):
    def test_push_reports_the_branch_as_it_is_now(self):
        head = {
            "sha": "new1234",
            "commit": {"message": "Fix CI\n\nmore", "committer": {"date": "2026-12-10T20:18:00Z"}},
        }
        old = {"repo": "gonokie/app", "branch": "main", "sha": "old1234", "at": "2026-12-10T20:11:00Z"}
        passing = [{"status": "completed", "conclusion": "success"}]
        push = tracker.describe_push(BranchGitHub(head, passing), old)
        self.assertEqual((push["sha"], push["title"], push["ci"]), ("new1234", "Fix CI", "success"))
        self.assertEqual(push["at"], "2026-12-10T20:18:00Z")
        self.assertIsNone(tracker.describe_push(BranchGitHub(head, [], missing=True), old))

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
        self.assertIn("CI failing on your latest push", body)
        self.assertNotIn("1 healthy", body)
        self.assertEqual(len(attention), 1)
        body, attention = tracker.render(
            NOW, [], {}, [], {}, [], [{**push, "title": "Fix it", "ci": "success"}]
        )
        self.assertEqual(attention, {})
        self.assertIn("gonokie/app<br><sub>`main`</sub>", body)


class NudgeTests(unittest.TestCase):
    def quiet_text(self, item):
        flags = tracker.pr_flags(item, "gonokie", NOW, quiet_days=14)
        return next(f.text for f in flags if f.kind == "quiet")

    def test_quiet_pull_request_waiting_on_maintainers_gets_a_nudge(self):
        self.assertIn("suggested nudge", self.quiet_text(pr(updatedAt="2026-11-20T12:00:00Z")))

    def test_no_nudge_when_the_next_move_is_yours(self):
        old = "2026-11-20T12:00:00Z"
        for item in (
            pr(updatedAt=old, mergeable="CONFLICTING"),
            pr(updatedAt=old, reviewDecision="CHANGES_REQUESTED"),
            pr(updatedAt=old, isDraft=True),
        ):
            self.assertNotIn("nudge", self.quiet_text(item))


if __name__ == "__main__":
    unittest.main()

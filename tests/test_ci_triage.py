import unittest

import ci_triage
import tracker
from github import GitHubError


class FakeGitHub:
    """Commits on a branch, newest first, each with its check runs and statuses."""

    def __init__(self, commits):
        self.commits = commits
        self.calls = []

    def get(self, path, **params):
        self.calls.append(path)
        if path.endswith("/commits"):
            return [{"sha": sha} for sha, _, _ in self.commits[: params["per_page"]]]
        sha = path.split("/commits/")[1].split("/")[0]
        runs, statuses = next((r, s) for c, r, s in self.commits if c == sha)
        if path.endswith("/check-runs"):
            return {"check_runs": runs}
        return {"statuses": statuses}


def run(name, conclusion, status="completed"):
    return {"name": name, "status": status, "conclusion": conclusion}


def failing_pr(*names, branch="main"):
    contexts = [
        {"__typename": "CheckRun", "name": n, "status": "COMPLETED", "conclusion": "FAILURE"} for n in names
    ]
    contexts.append({"__typename": "CheckRun", "name": "ok", "status": "COMPLETED", "conclusion": "SUCCESS"})
    return {
        "baseRefName": branch,
        "repository": {"nameWithOwner": "up/stream"},
        "commits": {
            "nodes": [
                {"commit": {"statusCheckRollup": {"state": "FAILURE", "contexts": {"nodes": contexts}}}}
            ]
        },
    }


class BaseResultsTests(unittest.TestCase):
    def test_reads_each_check_from_the_newest_finished_run(self):
        gh = FakeGitHub(
            [
                ("c3", [run("test", None, status="in_progress"), run("lint", "success")], []),
                ("c2", [run("test", "failure")], [{"context": "ci/docs", "state": "error"}]),
                ("c1", [run("test", "success")], []),
            ]
        )
        results = ci_triage.base_results(gh, "up/stream", "main", ["test", "lint", "ci/docs", "e2e"])
        self.assertEqual(results, {"lint": "success", "test": "failure", "ci/docs": "failure"})

    def test_skipped_and_cancelled_runs_say_nothing(self):
        gh = FakeGitHub([("c2", [run("test", "cancelled")], []), ("c1", [run("test", "success")], [])])
        self.assertEqual(ci_triage.base_results(gh, "up/stream", "main", ["test"]), {"test": "success"})

    def test_stops_once_every_check_is_known(self):
        gh = FakeGitHub([("c2", [run("test", "success")], []), ("c1", [run("test", "failure")], [])])
        ci_triage.base_results(gh, "up/stream", "main", ["test"])
        self.assertFalse(any("/c1/" in call for call in gh.calls))


class DescribeTests(unittest.TestCase):
    def test_sorts_failures_by_their_result_on_the_base_branch(self):
        text = ci_triage.describe([("lint", "success"), ("test", "failure"), ("e2e", None)], "main")
        self.assertEqual(
            text,
            "CI failing · likely yours (passes on `main`): `lint` · also fails on `main`: `test`"
            " · not run on `main`: `e2e`",
        )

    def test_long_lists_are_shortened(self):
        text = ci_triage.describe([(f"t{n}", "failure") for n in range(5)], "dev")
        self.assertIn("`t0`, `t1`, `t2` and 2 more", text)

    def test_contributor_checks_are_named(self):
        problems, rest = ci_triage.paperwork(["license/cla", "DCO", "test", "EasyCLA"])
        self.assertEqual((problems, rest), (["CLA not signed", "DCO sign-off missing"], ["test"]))
        self.assertEqual(ci_triage.describe([], "main", problems), "CLA not signed · DCO sign-off missing")
        self.assertEqual(
            ci_triage.describe([("test", "failure")], "main", ["CLA not signed"]),
            "CLA not signed · CI failing · also fails on `main`: `test`",
        )
        self.assertEqual(ci_triage.describe(None, "main", ["CLA not signed"]), "CLA not signed · CI failing")

    def test_unreadable_base_branch_falls_back(self):
        self.assertEqual(ci_triage.describe(None, "main"), "CI failing")


class TrackerTriageTests(unittest.TestCase):
    def test_ci_flag_says_which_failures_are_yours(self):
        gh = FakeGitHub([("c1", [run("lint", "success"), run("test (3.11)", "failure")], [])])
        flags = [tracker.Flag("ci", "CI failing"), tracker.Flag("conflict", "merge conflict")]
        result = tracker.triage_ci(gh, failing_pr("lint", "test (3.11)"), flags)
        self.assertEqual([f.kind for f in result], ["ci", "conflict"])
        self.assertIn("likely yours (passes on `main`): `lint`", result[0].text)
        self.assertIn("also fails on `main`: `test (3.11)`", result[0].text)

    def test_api_errors_keep_the_plain_flag(self):
        class Broken:
            def get(self, path, **params):
                raise GitHubError(403, "Forbidden")

        result = tracker.triage_ci(Broken(), failing_pr("lint"), [tracker.Flag("ci", "CI failing")])
        self.assertEqual(result, [tracker.Flag("ci", "CI failing")])

    def test_no_calls_without_a_ci_flag(self):
        gh = FakeGitHub([])
        flags = [tracker.Flag("conflict", "merge conflict")]
        self.assertEqual(tracker.triage_ci(gh, failing_pr("lint"), flags), flags)
        self.assertEqual(gh.calls, [])

    def test_cla_failure_needs_no_base_branch_lookup(self):
        gh = FakeGitHub([])
        result = tracker.triage_ci(gh, failing_pr("license/cla"), [tracker.Flag("ci", "CI failing")])
        self.assertEqual(result, [tracker.Flag("ci", "CLA not signed")])
        self.assertEqual(gh.calls, [])

    def test_failing_checks_lists_only_failures(self):
        self.assertEqual(tracker.failing_checks(failing_pr("lint", "lint", "test")), ["lint", "test"])


if __name__ == "__main__":
    unittest.main()

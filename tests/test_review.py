import unittest

import review
import rules

CONFIG = {
    "user": "gonokie",
    "autonomy": {"post_as": "app", "act_threshold": 0.8, "skip_authors": [], "max_diff_chars": 1000},
    "ship": {"hold": ["prefix-dev/pixi"]},
}


def pr(author="gonokie"):
    return {"user": {"login": author}, "head": {"sha": "abc123"}}


def result(verdict="comment", confidence=0.9, comments=()):
    return {
        "summary": "Adds a cache.",
        "verdict": verdict,
        "confidence": confidence,
        "uncertain_about": "",
        "comments": list(comments),
    }


def comment(confidence):
    return {
        "path": "app.py",
        "line": 3,
        "severity": "blocker",
        "body": "Leaks a file handle.",
        "confidence": confidence,
    }


class DecideTests(unittest.TestCase):
    def test_confident_review_is_posted(self):
        action, reasons, payload = review.decide(
            result("request_changes", comments=[comment(0.95)]), pr(), CONFIG
        )
        self.assertEqual((action, reasons), ("act", []))
        self.assertEqual(payload["event"], "REQUEST_CHANGES")
        self.assertEqual(payload["comments"][0]["side"], "RIGHT")
        self.assertIn(review.marker("abc123"), payload["body"])

    def test_low_confidence_is_escalated(self):
        action, reasons, _ = review.decide(result(confidence=0.5), pr(), CONFIG)
        self.assertEqual(action, "escalate")
        self.assertIn("below", reasons[0])

    def test_unsure_comments_are_held_back(self):
        _, _, payload = review.decide(result(comments=[comment(0.95), comment(0.3)]), pr(), CONFIG)
        self.assertEqual(len(payload["comments"]), 1)
        self.assertIn("1 lower-confidence note", payload["body"])

    def test_never_approves_someone_elses_pull_request(self):
        action, reasons, _ = review.decide(result("approve"), pr(author="stranger"), CONFIG)
        self.assertEqual(action, "escalate")
        self.assertIn("stranger", reasons[0])

    def test_posting_as_you_turns_a_self_approval_into_a_comment(self):
        config = {**CONFIG, "autonomy": {**CONFIG["autonomy"], "post_as": "me"}}
        action, _, payload = review.decide(result("approve"), pr(), config)
        self.assertEqual((action, payload["event"]), ("act", "COMMENT"))


class ShipTests(unittest.TestCase):
    def test_confident_pass_ships_unless_held(self):
        passed = result("approve")
        self.assertTrue(review.should_ship("act", passed, "astral-sh/ruff", CONFIG))
        self.assertFalse(review.should_ship("act", passed, "prefix-dev/pixi", CONFIG))
        self.assertFalse(review.should_ship("escalate", passed, "astral-sh/ruff", CONFIG))
        self.assertFalse(review.should_ship("act", result("comment"), "astral-sh/ruff", CONFIG))
        self.assertFalse(review.should_ship("act", passed, None, CONFIG))

    def test_rule_findings_block_or_hold(self):
        passed = result("approve")
        blocked = review.apply_rules(passed, [rules.Finding("blocker", "sign your commits")])
        self.assertEqual(blocked["verdict"], "request_changes")
        self.assertIn("sign your commits", blocked["summary"])
        warned = review.apply_rules(passed, [rules.Finding("warning", "no linked issue")])
        self.assertEqual(warned["verdict"], "approve")
        hold = [rules.Finding("hold", "the project restricts AI use")]
        self.assertFalse(review.should_ship("act", passed, "astral-sh/ruff", CONFIG, hold))
        self.assertTrue(review.should_ship("act", warned, "astral-sh/ruff", CONFIG, []))

    def test_only_you_can_ask_to_ship(self):
        mine = {"user": {"login": "gonokie"}, "body": "/ship"}
        theirs = {"user": {"login": "stranger"}, "body": "/ship"}
        chatter = {"user": {"login": "gonokie"}, "body": "will /ship later"}
        self.assertTrue(review.ship_requested([theirs, mine], "gonokie"))
        self.assertFalse(review.ship_requested([theirs, chatter], "gonokie"))

    def test_slop_blocks_approval(self):
        blocker = {"path": "a.py", "line": 1, "severity": "blocker", "body": "SLOP004", "confidence": 1.0}
        changed = review.apply_slop(result("approve"), [blocker], ["description line 2: chat residue"])
        self.assertEqual(changed["verdict"], "request_changes")
        self.assertIn("own words", changed["summary"])
        self.assertIs(review.apply_slop(result("approve"), [], [])["verdict"], "approve")

    def test_staging_prompt_names_the_upstream_project(self):
        pr_data = {
            "base": {"repo": {"full_name": "gonokie/ruff"}},
            "title": "t",
            "user": {"login": "gonokie"},
        }
        prompt = review.build_prompt(pr_data, "(none)", "diff", upstream="astral-sh/ruff")
        self.assertIn("submitted to astral-sh/ruff", prompt)
        self.assertIn("Contributor notes for astral-sh/ruff", prompt)


STAGED = {"base": {"repo": {"full_name": "me/app"}}, "number": 3, "head": {"sha": "new"}}


class IncrementalTests(unittest.TestCase):
    class FakeGitHub:
        def __init__(self, status):
            self.status = status
            self.diffs = []

        def get(self, path, **params):
            return {"status": self.status}

        def get_text(self, path, accept, **params):
            self.diffs.append(path)
            return "diff"

    def test_only_new_commits_after_an_earlier_review(self):
        gh = self.FakeGitHub("ahead")
        _, earlier = review.review_diff(gh, STAGED, "me/app", ("old", "Needs a test."))
        self.assertEqual(earlier, ("old", "Needs a test."))
        self.assertEqual(gh.diffs, ["/repos/me/app/compare/old...new"])

    def test_rebased_pull_request_is_reviewed_whole(self):
        gh = self.FakeGitHub("diverged")
        _, earlier = review.review_diff(gh, STAGED, "me/app", ("old", "summary"))
        self.assertIsNone(earlier)
        self.assertEqual(gh.diffs, ["/repos/me/app/pulls/3"])

    def test_earlier_review_goes_in_the_prompt(self):
        pr_data = {"base": {"repo": {"full_name": "me/app"}}, "title": "t", "user": {"login": "gonokie"}}
        prompt = review.build_prompt(pr_data, "(none)", "diff", earlier=("abcdef123", "Needs a test."))
        self.assertIn("Your earlier review, at commit abcdef1", prompt)
        self.assertIn("Needs a test.", prompt)


if __name__ == "__main__":
    unittest.main()

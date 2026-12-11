import unittest

import review

CONFIG = {
    "user": "gonokie",
    "autonomy": {"post_as": "app", "act_threshold": 0.8, "skip_authors": [], "max_diff_chars": 1000},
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


if __name__ == "__main__":
    unittest.main()

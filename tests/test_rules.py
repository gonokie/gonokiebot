import unittest

import rules
from rules import Finding, Requirements

SIGNED = {"sha": "aaaaaaa1", "message": "Fix it\n\nSigned-off-by: Ada Lovelace <ada@example.com>"}
UNSIGNED = {"sha": "bbbbbbb2", "message": "Fix it"}
TEMPLATE = """## Summary

<!-- What does this change? -->

## Test plan

Fixes #
"""


def levels(findings):
    return [f.level for f in findings]


class RequirementsTests(unittest.TestCase):
    def test_reads_the_rules_from_the_notes(self):
        notes = {
            "CONTRIBUTING.md": "Every commit needs a DCO Signed-off-by line. Include screenshots for UI changes.",
            ".github/pull_request_template.md": TEMPLATE,
        }
        req = rules.requirements(notes)
        self.assertTrue(req.dco)
        self.assertTrue(req.screenshots)
        self.assertTrue(req.linked_issue)
        self.assertFalse(req.ai_policy)
        self.assertEqual(req.headings, ["Summary", "Test plan"])

    def test_dco_config_file_is_enough(self):
        self.assertTrue(rules.requirements({}, has_dco_config=True).dco)
        self.assertFalse(rules.requirements({}).dco)

    def test_ai_policy_comes_from_contributing_not_agents_md(self):
        policy = "Pull requests written by AI tools will be closed."
        self.assertTrue(rules.requirements({"CONTRIBUTING.md": policy}).ai_policy)
        self.assertFalse(rules.requirements({"AGENTS.md": "AI agents should run the tests first."}).ai_policy)
        self.assertTrue(rules.requirements({"CONTRIBUTING.md": "Disclose any AI-assisted work."}).ai_policy)
        template = {".github/pull_request_template.md": "An AI must not write, suggest or edit this section."}
        self.assertTrue(rules.requirements(template).ai_policy)
        link = "See https://github.com/deepset-ai/haystack/issues for contributions wanted."
        self.assertFalse(rules.requirements({"CONTRIBUTING.md": link}).ai_policy)

    def test_a_rule_against_sign_offs_is_not_a_dco_rule(self):
        self.assertFalse(rules.requirements({"AGENTS.md": "Kernel style. No `Signed-off-by` lines."}).dco)
        self.assertFalse(rules.requirements({"CONTRIBUTING.md": "Do not add screenshots."}).screenshots)
        self.assertTrue(rules.requirements({"CONTRIBUTING.md": "No exceptions: Signed-off-by on all."}).dco)

    def test_a_passing_mention_of_commit_s_is_not_a_dco_rule(self):
        squash = "Squash with `git reset --soft <base>` then `git commit -s`."
        self.assertFalse(rules.requirements({"CONTRIBUTING.md": squash}).dco)

    def test_ordinary_notes_ask_for_nothing(self):
        req = rules.requirements({"CONTRIBUTING.md": "Run the tests and keep pull requests small."})
        self.assertEqual(req, Requirements())


class CheckTests(unittest.TestCase):
    def test_unsigned_commits_block_when_dco_is_required(self):
        findings = rules.check(Requirements(dco=True), [SIGNED, UNSIGNED], [], "")
        self.assertEqual(levels(findings), ["blocker"])
        self.assertIn("bbbbbbb", findings[0].message)
        self.assertEqual(rules.check(Requirements(dco=True), [SIGNED], [], ""), [])
        self.assertEqual(rules.check(Requirements(), [UNSIGNED], [], ""), [])

    def test_ui_changes_need_images_when_asked(self):
        req = Requirements(screenshots=True)
        self.assertEqual(
            levels(rules.check(req, [], ["web/templates/settings.html"], "Fixes a label")), ["blocker"]
        )
        with_image = "Before/after:\n\n![before](https://github.com/user-attachments/assets/1)"
        self.assertEqual(rules.check(req, [], ["web/templates/settings.html"], with_image), [])
        self.assertEqual(rules.check(req, [], ["server.py"], "No UI here"), [])

    def test_linked_issue_and_template_sections_warn(self):
        req = Requirements(linked_issue=True, headings=["Summary", "Test plan"])
        findings = rules.check(req, [], [], "## Summary\n\nA fix.")
        self.assertEqual(levels(findings), ["warning", "warning"])
        self.assertIn('"Test plan"', findings[1].message)
        self.assertEqual(rules.check(req, [], [], "## Summary\nFixes #12\n## Test plan\nRan it."), [])

    def test_ai_policy_holds_for_you(self):
        self.assertEqual(levels(rules.check(Requirements(ai_policy=True), [], [], "")), ["hold"])

    def test_summary_lists_each_finding(self):
        text = rules.summary([Finding("blocker", "sign it"), Finding("hold", "yours to ship")])
        self.assertIn("**blocker:** sign it", text)
        self.assertIn("**held for you:** yours to ship", text)
        self.assertEqual(rules.summary([]), "")


if __name__ == "__main__":
    unittest.main()

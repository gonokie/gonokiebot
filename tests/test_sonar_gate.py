import unittest
from unittest import mock

import sonar_gate

ANALYSES = {"analyses": [{"key": "a2", "revision": "new"}, {"key": "a1", "revision": "old"}]}


def status(state, conditions=()):
    return {"projectStatus": {"status": state, "conditions": list(conditions)}}


class SonarGateTests(unittest.TestCase):
    def test_finds_the_analysis_of_the_revision(self):
        with mock.patch.object(sonar_gate, "fetch", return_value=ANALYSES) as fetch:
            self.assertEqual(sonar_gate.find_analysis("p", "old"), "a1")
            self.assertIsNone(sonar_gate.find_analysis("p", "missing"))
        fetch.assert_called_with("project_analyses/search", project="p", ps=20, branch="main")

    def test_pull_requests_use_their_own_analyses(self):
        with mock.patch.object(sonar_gate, "fetch", return_value=ANALYSES) as fetch:
            sonar_gate.find_analysis("p", "new", pull_request="7")
        fetch.assert_called_with("project_analyses/search", project="p", ps=20, pullRequest="7")

    def test_waits_until_the_analysis_appears(self):
        found = iter([None, None, "a3"])
        sleeps = []
        with mock.patch.object(sonar_gate, "find_analysis", side_effect=lambda *a: next(found)):
            analysis = sonar_gate.wait_for_analysis(
                "p", "r", None, timeout=60, interval=20, sleep=sleeps.append
            )
        self.assertEqual(analysis, "a3")
        self.assertEqual(sleeps, [20, 20])

    def test_gives_up_after_the_timeout(self):
        with mock.patch.object(sonar_gate, "find_analysis", return_value=None):
            analysis = sonar_gate.wait_for_analysis(
                "p", "r", None, timeout=40, interval=20, sleep=lambda s: None
            )
        self.assertIsNone(analysis)

    def test_reports_failed_conditions(self):
        failing = status(
            "ERROR",
            [
                {
                    "metricKey": "new_security_rating",
                    "status": "ERROR",
                    "actualValue": "3",
                    "comparator": "GT",
                    "errorThreshold": "1",
                },
                {"metricKey": "new_coverage", "status": "OK", "actualValue": "90"},
            ],
        )
        with mock.patch.object(sonar_gate, "fetch", return_value=failing):
            state, failed = sonar_gate.gate("a1")
        self.assertEqual(state, "ERROR")
        self.assertEqual(failed, ["new_security_rating: 3 (needs GT 1)"])

    def test_exit_status_follows_the_gate(self):
        config = {"sonarcloud": {"project": "p"}}
        for state, code in (("OK", 0), ("ERROR", 1)):
            with (
                mock.patch.object(sonar_gate, "load_config", return_value=config),
                mock.patch.object(sonar_gate, "wait_for_analysis", return_value="a1"),
                mock.patch.object(sonar_gate, "fetch", return_value=status(state)),
                mock.patch("builtins.print"),
            ):
                self.assertEqual(sonar_gate.main(["--revision", "abc1234"]), code)
        with (
            mock.patch.object(sonar_gate, "load_config", return_value=config),
            mock.patch.object(sonar_gate, "wait_for_analysis", return_value=None),
            mock.patch("builtins.print"),
        ):
            self.assertEqual(sonar_gate.main(["--revision", "abc1234"]), 1)

    def test_skipped_without_a_project(self):
        for config in ({}, {"sonarcloud": {"project": ""}}):
            with (
                mock.patch.object(sonar_gate, "load_config", return_value=config),
                mock.patch.object(sonar_gate, "wait_for_analysis") as wait,
                mock.patch("builtins.print"),
            ):
                self.assertEqual(sonar_gate.main(["--revision", "abc1234"]), 0)
            wait.assert_not_called()


if __name__ == "__main__":
    unittest.main()

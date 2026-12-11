import json
import unittest
from unittest import mock

import codegraph
import lookups


class FakeGraph(codegraph.CodeGraph):
    """A CodeGraph whose gortex answers come from a table."""

    def __init__(self, answers):
        super().__init__("gortex", "/nonexistent", 10)
        self.answers = answers
        self.calls = []

    def run(self, *args):
        self.calls.append(args)
        for prefix, answer in self.answers.items():
            if args[: len(prefix)] == prefix:
                return answer
        raise AssertionError(args)


SYMBOLS = json.dumps(
    {
        "results": [
            {"name": "load", "id": "repo/src/a.py::load", "file_path": "repo/src/a.py", "start_line": 3},
            {
                "name": "load_all",
                "id": "repo/src/a.py::load_all",
                "file_path": "repo/src/a.py",
                "start_line": 9,
            },
        ]
    }
)


class LookupTests(unittest.TestCase):
    def test_requests_are_recognised(self):
        self.assertTrue(codegraph.is_graph_request("callers:load"))
        self.assertFalse(codegraph.is_graph_request("me/app:src/a.py"))
        self.assertFalse(codegraph.is_graph_request("source:"))

    def test_symbol_matches_exact_names_only_and_drops_the_folder(self):
        graph = FakeGraph({("query", "symbol"): SYMBOLS})
        self.assertEqual(graph.lookup("symbol:load"), "src/a.py::load  src/a.py:3")

    def test_source_is_numbered_from_its_start_line(self):
        source = json.dumps(
            {"source": "def load():\n    return 1", "start_line": 3, "file_path": "repo/src/a.py"}
        )
        graph = FakeGraph({("query", "symbol"): SYMBOLS, ("call", "read"): source})
        out = graph.lookup("source:load")
        self.assertIn("--- src/a.py::load (src/a.py:3) ---", out)
        self.assertIn("     4|     return 1", out)

    def test_callers_leave_out_the_symbol_itself(self):
        listing = (
            "function     repo/src/a.py::load repo/src/a.py:3\n"
            "function     repo/src/b.py::main repo/src/b.py:20\n"
        )
        graph = FakeGraph({("query", "callers"): listing})
        out = graph.lookup("callers:src/a.py::load")
        self.assertEqual(out, "--- callers of src/a.py::load ---\nsrc/b.py::main src/b.py:20")

    def test_unknown_name(self):
        graph = FakeGraph({("query", "symbol"): json.dumps({"results": []})})
        self.assertIn("no symbol named 'nope'", graph.lookup("usages:nope"))

    def test_lookups_route_graph_requests_to_the_graph(self):
        graph = FakeGraph({("query", "symbol"): SYMBOLS})
        out = lookups.fetch(None, ["symbol:load"], graph=graph)
        self.assertEqual(out, "===== symbol:load =====\nsrc/a.py::load  src/a.py:3")

    def test_without_a_graph_they_are_not_understood(self):
        self.assertIn("[not understood", lookups.fetch(None, ["callers:load"]))


class OpenTests(unittest.TestCase):
    def test_disabled_or_missing_gortex_gives_none(self):
        config = {"enabled": False, "index_timeout": 10, "max_checkout_mb": 10}
        self.assertIsNone(codegraph.CodeGraph.open(None, "me/app", "abc", config))
        with mock.patch.object(codegraph.shutil, "which", return_value=None):
            self.assertIsNone(codegraph.CodeGraph.open(None, "me/app", "abc", {**config, "enabled": True}))


if __name__ == "__main__":
    unittest.main()

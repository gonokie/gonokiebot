import unittest
from unittest import mock

import lookups
from github import GitHubError


class FakeGitHub:
    def __init__(self, files=None):
        self.files = files or {}
        self.reads = []

    def get_text(self, path, accept, **params):
        self.reads.append((path, params.get("ref")))
        key = path.removeprefix("/repos/")
        if key not in self.files:
            raise GitHubError(404, "Not Found")
        return self.files[key]


class FetchTests(unittest.TestCase):
    def test_files_use_the_head_commit_by_default(self):
        gh = FakeGitHub({"me/app/contents/src/a.py": "print(1)"})
        out = lookups.fetch(gh, ["me/app:src/a.py"], default_refs={"me/app": "abc"})
        self.assertIn("===== me/app:src/a.py =====\nprint(1)", out)
        self.assertEqual(gh.reads, [("/repos/me/app/contents/src/a.py", "abc")])

    def test_explicit_ref_wins(self):
        gh = FakeGitHub({"me/app/contents/a.py": "x"})
        lookups.fetch(gh, ["me/app:a.py@v2"], default_refs={"me/app": "abc"})
        self.assertEqual(gh.reads, [("/repos/me/app/contents/a.py", "v2")])

    def test_folder_listing(self):
        class Folder(FakeGitHub):
            def get(self, path, **params):
                return [{"name": "src", "type": "dir"}, {"name": "README.md", "type": "file"}]

        self.assertIn("src/\nREADME.md", lookups.fetch(Folder(), ["me/app:docs/"]))

    def test_bad_and_missing_requests_are_explained(self):
        out = lookups.fetch(FakeGitHub(), ["what", "me/app:gone.py"])
        self.assertIn("[not understood", out)
        self.assertIn("[could not read it: 404]", out)

    def test_limits_are_stated_not_silent(self):
        gh = FakeGitHub({"me/app/contents/big.txt": "x" * (lookups.FILE_LIMIT + 5)})
        self.assertIn("continues for 5 more characters", lookups.fetch(gh, ["me/app:big.txt"]))
        many = [f"me/app:f{i}.py" for i in range(lookups.MAX_LOOKUPS + 1)]
        self.assertIn("only 12 lookups are allowed", lookups.fetch(FakeGitHub(), many))


class AnswerTests(unittest.TestCase):
    def test_one_lookup_round_then_final(self):
        answers = [{"answer": "draft", "lookups": ["me/app:a.py"]}, {"answer": "final", "lookups": []}]
        with mock.patch.object(lookups, "complete_json", side_effect=answers) as complete:
            result = lookups.answer_with_lookups(
                FakeGitHub({"me/app/contents/a.py": "A"}), {}, "sys", "q", {}
            )
        self.assertEqual(result["answer"], "final")
        first_part, follow_up = complete.call_args_list[1].args[2]
        self.assertEqual(first_part, "q")  # repeated unchanged, so it can come from the cache
        self.assertIn("===== me/app:a.py =====\nA", follow_up)

    def test_no_lookups_means_one_call(self):
        with mock.patch.object(
            lookups, "complete_json", return_value={"answer": "a", "lookups": []}
        ) as complete:
            lookups.answer_with_lookups(FakeGitHub(), {}, "sys", "q", {})
        self.assertEqual(complete.call_count, 1)


if __name__ == "__main__":
    unittest.main()

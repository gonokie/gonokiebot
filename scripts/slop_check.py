"""Flag slop: chat residue, placeholders, debug leftovers and similar, per GUIDELINES.md.

    python3 slop_check.py                 # every tracked file
    python3 slop_check.py --base origin/main   # only lines added since that ref

Errors fail the check; warnings are reported but pass. A line containing
"slop: allow" is skipped, and paths matching a glob in .slopignore are not
checked at all. Inside GitHub Actions, findings are printed as annotations so
they appear on the pull request's diff.
"""

import argparse
import fnmatch
import os
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import PurePosixPath

HASH_COMMENTS = {".py", ".sh", ".bash", ".rb", ".toml", ".yml", ".yaml", ".pl", ".r"}
SLASH_COMMENTS = {
    ".rs",
    ".go",
    ".js",
    ".jsx",
    ".ts",
    ".tsx",
    ".mjs",
    ".cjs",
    ".c",
    ".h",
    ".cc",
    ".cpp",
    ".hpp",
    ".java",
    ".kt",
    ".swift",
    ".cs",
    ".scala",
    ".zig",
}
CODE = HASH_COMMENTS | SLASH_COMMENTS
TEXT = CODE | {".md", ".rst", ".txt", ".html", ".css", ".json"}

STRAY_FILES = ["*.orig", "*.rej", "*.bak", "*~", "*.swp", ".DS_Store"]


@dataclass(frozen=True)
class Rule:
    id: str
    level: str  # "error" or "warning"
    message: str
    pattern: re.Pattern
    scope: str  # "text": any line; "code": lines of source files; "comment": comments only


def rule(id, level, message, pattern, scope):
    return Rule(id, level, message, re.compile(pattern, re.IGNORECASE), scope)


RULES = [
    rule(
        "SLOP001",
        "error",
        "chat residue: text written to a chat reader, not a code reader",
        r"\bas an ai\b|\bi hope this helps\b|\blet me know if you have any (?:other |further )?questions"
        r"|\bhere(?:'s| is) (?:the|your) (?:updated|revised|corrected|complete|modified|fixed)"
        r" (?:code|version|implementation|file)\b|\bcertainly!|\bgreat question\b",
        "text",
    ),
    rule(
        "SLOP002",
        "error",
        "placeholder left in place of real code or text",
        r"your (?:code|logic|implementation) (?:goes )?here|\btodo:? implement\b"
        r"|rest of (?:the )?(?:code|file|implementation) (?:remains|is|stays) (?:the same|unchanged)"
        r"|\.\.\.\s*(?:existing|rest of(?: the)?|previous|other) (?:code|implementation|logic)"
        r"|lorem ipsum",
        "text",
    ),
    rule(
        "SLOP003",
        "error",
        "attribution banner for generated code",
        r"\b(?:generated|written|created) (?:by|with|using) (?:chatgpt|gpt-?\d|claude|copilot|gemini"
        r"|an ai\b|ai assistant)",
        "text",
    ),
    rule(
        "SLOP004",
        "error",
        "debugging leftover",
        r"\bbreakpoint\(\)|\bimport pdb\b|\bpdb\.set_trace\(|^\s*debugger;?\s*$|\bdbg!\(",
        "code",
    ),
    rule(
        "SLOP005",
        "warning",
        "markdown code fence inside a source file",
        r"^\s*```",
        "code",
    ),
    rule(
        "SLOP006",
        "warning",
        "blanket suppression: name the rule and give a reason",
        r"#\s*noqa\s*$|#\s*type:\s*ignore\s*$|//\s*@ts-ignore|//\s*eslint-disable(?:-next-line)?\s*$"
        r"|^\s*except\s*:",
        "code",
    ),
    rule(
        "SLOP007",
        "warning",
        "narrating comment: explain why, not what the next line does",
        r"^\s*step \d+\s*[:.)-]",
        "comment",
    ),
    rule(
        "SLOP008",
        "warning",
        "emoji in a code comment",
        r"[\U0001F000-\U0001FAFF✅✨❌⭐⚠⚡]",
        "comment",
    ),
]


@dataclass(frozen=True)
class Finding:
    path: str
    line: int
    rule: str
    level: str
    message: str


def comment_text(suffix, line):
    """The comment part of a source line, or None. Approximate: ignores strings."""
    if suffix in HASH_COMMENTS:
        match = re.search(r"(?:^|\s)#++\s?+(.*)$", line)
    elif suffix in SLASH_COMMENTS:
        match = re.search(r"//++\s?+(.*)$|^\s*+/?+\*++\s?+(.*)$", line)
    else:
        return None
    if match is None:
        return None
    return next(group for group in match.groups() if group is not None)


def check_line(path, number, line):
    if "slop: allow" in line:
        return []
    suffix = PurePosixPath(path).suffix.lower()
    if suffix not in TEXT:
        return []
    findings = []
    comment = comment_text(suffix, line)
    for r in RULES:
        if r.scope == "code" and suffix not in CODE:
            continue
        target = comment if r.scope == "comment" else line
        if target is not None and r.pattern.search(target):
            findings.append(Finding(path, number, r.id, r.level, r.message))
    return findings


def check_path(path):
    name = PurePosixPath(path).name
    if any(fnmatch.fnmatch(name, glob) for glob in STRAY_FILES):
        return [Finding(path, 1, "SLOP009", "error", "stray backup or editor file")]
    return []


def read_ignore(root):
    try:
        with open(os.path.join(root, ".slopignore"), encoding="utf-8") as file:
            return [line.strip() for line in file if line.strip() and not line.startswith("#")]
    except FileNotFoundError:
        return []


def ignored(path, globs):
    return any(fnmatch.fnmatch(path, glob) for glob in globs)


def git(*args):
    return subprocess.run(["git", *args], check=True, capture_output=True, text=True).stdout


def parse_diff(diff):
    """Yield (path, line number, text) for each line a unified diff adds."""
    path = None
    number = 0
    for line in diff.splitlines():
        if line.startswith("+++ "):
            path = line[6:] if line.startswith("+++ b/") else None
        elif line.startswith("@@"):
            number = int(re.search(r"\+(\d+)", line).group(1))
        elif line.startswith("+") and path is not None:
            yield path, number, line[1:]
            number += 1
        elif line.startswith(" "):
            number += 1


def since(base):
    """The revision range from base to HEAD; base must be a plain branch or commit name."""
    if not re.fullmatch(r"[\w][\w./-]*+", base):
        raise ValueError(f"not a branch or commit name: {base!r}")
    return f"{base}...HEAD"


def added_lines(base):
    """Yield (path, line number, text) for each line added since base."""
    diff = git("diff", "--unified=0", "--no-color", "--diff-filter=AMR", "--end-of-options", since(base))
    yield from parse_diff(diff)


def check_diff(diff):
    """Findings for the files and lines a unified diff adds, such as a pull request's diff."""
    paths = re.findall(r"^\+\+\+ b/(.+)$", diff, re.MULTILINE)
    findings = [f for path in paths for f in check_path(path)]
    for path, number, text in parse_diff(diff):
        findings.extend(check_line(path, number, text))
    return findings


def check_text(name, text):
    """Findings for prose, such as a pull request's description; name should end in .md."""
    return [
        f for number, line in enumerate(text.splitlines(), start=1) for f in check_line(name, number, line)
    ]


def all_lines(paths):
    for path in paths:
        try:
            with open(path, encoding="utf-8") as file:
                for number, line in enumerate(file, start=1):
                    yield path, number, line.rstrip("\n")
        except (UnicodeDecodeError, IsADirectoryError, FileNotFoundError):
            continue


def run(base=None):
    globs = read_ignore(".")
    if base:
        paths = git("diff", "--name-only", "--diff-filter=AMR", "--end-of-options", since(base)).split()
        lines = added_lines(base)
    else:
        paths = git("ls-files").split()
        lines = all_lines(paths)
    findings = [f for path in paths if not ignored(path, globs) for f in check_path(path)]
    for path, number, text in lines:
        if not ignored(path, globs):
            findings.extend(check_line(path, number, text))
    return findings


def report(findings):
    in_actions = os.environ.get("GITHUB_ACTIONS") == "true"
    for f in findings:
        if in_actions:
            print(f"::{f.level} file={f.path},line={f.line},title={f.rule}::{f.message}")
        else:
            print(f"{f.path}:{f.line}: {f.level} {f.rule} {f.message}")
    errors = sum(f.level == "error" for f in findings)
    warnings = len(findings) - errors
    print(f"slop check: {errors} error(s), {warnings} warning(s)")
    return errors


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--base", help="only check lines added since this git ref")
    args = parser.parse_args(argv)
    return 1 if report(run(args.base)) else 0


if __name__ == "__main__":
    sys.exit(main())

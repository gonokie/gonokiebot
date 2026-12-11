"""Trim what the agent is sent, so a review spends tokens on the change, not its surroundings.

Measured on a typical pull request, the repository's file list was two thirds of
the prompt and whole changed files another quarter, while the diff itself was
under 3%. So the review is sent:

- the diff, minus noise files (lockfiles, snapshots, generated code), which are
  named in a note instead;
- each changed file whole when it is small, and otherwise as numbered excerpts
  around the changes;
- a short file list: the files beside the changed ones and the top-level
  entries, instead of every path.

Whatever is left out is said so, and the agent can look any of it up (see
lookups.py). Limits come from [budget] in config.toml.
"""

import fnmatch
import re
from pathlib import PurePosixPath

from github import GitHubError

DIFF_FILE = re.compile(r"^diff --git ", re.MULTILINE)
HUNK = re.compile(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@", re.MULTILINE)
SIBLING_LIMIT = 80


def is_noise(path, budget):
    name = PurePosixPath(path).name
    return any(fnmatch.fnmatch(path, glob) or fnmatch.fnmatch(name, glob) for glob in budget["skip"])


def split_diff(diff):
    """The diff as {path: that file's section}, in order. Deleted files keep their old path."""
    sections = {}
    for section in DIFF_FILE.split(diff):
        if not section.strip():
            continue
        match = re.search(r"^\+\+\+ b/(.+)$", section, re.MULTILINE) or re.search(
            r"^--- a/(.+)$", section, re.MULTILINE
        )
        path = match[1] if match else section.split()[0].removeprefix("a/")
        sections[path] = "diff --git " + section
    return sections


def slim_diff(diff, budget):
    """The diff without noise files, and the paths that were left out."""
    kept, skipped = [], []
    for path, section in split_diff(diff).items():
        (skipped if is_noise(path, budget) else kept).append((path, section))
    text = "".join(section for _, section in kept)
    if skipped:
        names = ", ".join(path for path, _ in skipped)
        text += f"\n[left out as lockfiles, snapshots or generated code: {names}]\n"
    return text, [path for path, _ in kept]


def changed_ranges(section):
    """Line ranges (start, end), 1-based and inclusive, that a file's diff section touches in the new file."""
    ranges = []
    for match in HUNK.finditer(section):
        start = int(match[1])
        length = int(match[2]) if match[2] is not None else 1
        ranges.append((start, start + max(length, 1) - 1))
    return ranges


def excerpt(text, ranges, around):
    """The parts of text within `around` lines of the ranges, numbered, with gaps marked."""
    lines = text.splitlines()
    windows = []
    for start, end in sorted(ranges):
        low, high = max(1, start - around), min(len(lines), end + around)
        if windows and low <= windows[-1][1] + 1:
            windows[-1] = (windows[-1][0], max(windows[-1][1], high))
        else:
            windows.append((low, high))
    parts = []
    shown = 0
    for low, high in windows:
        if low > 1 and not parts:
            parts.append(f"[lines 1-{low - 1} not shown]")
        elif parts:
            parts.append(f"[lines {shown + 1}-{low - 1} not shown]")
        parts += [f"{n:>6}| {lines[n - 1]}" for n in range(low, high + 1)]
        shown = high
    if shown < len(lines):
        parts.append(f"[lines {shown + 1}-{len(lines)} not shown]")
    return "\n".join(parts)


def numbered(text):
    return "\n".join(f"{n:>6}| {line}" for n, line in enumerate(text.splitlines(), start=1))


def changed_files(gh, repo, sha, diff, budget):
    """Each changed file: whole if small, otherwise excerpts around its changes; line-numbered."""
    sections = split_diff(diff)
    blocks = []
    for path, section in sections.items():
        if is_noise(path, budget) or "+++ /dev/null" in section:
            continue
        try:
            text = gh.get_text(f"/repos/{repo}/contents/{path}", "application/vnd.github.raw", ref=sha)
        except GitHubError as error:
            blocks.append(f"===== {path} =====\n[could not read it: {error.status}]")
            continue
        if len(text) <= budget["full_file_chars"]:
            body = numbered(text)
        else:
            body = excerpt(text, changed_ranges(section), budget["excerpt_lines"])
            body += f"\n[excerpts only: look up {repo}:{path} for the whole file]"
        blocks.append(f"===== {path} =====\n{body}")
    return "\n\n".join(blocks) or "(none)"


def file_list(gh, repo, sha, changed):
    """Top-level entries plus the files beside each changed file, instead of every path."""
    try:
        tree = gh.get(f"/repos/{repo}/git/trees/{sha}", recursive=1)["tree"]
    except GitHubError as error:
        return f"[could not list files: {error.status}]"
    top = sorted({entry["path"].split("/")[0] + ("/" if "/" in entry["path"] else "") for entry in tree})
    lines = ["top level: " + ", ".join(top)]
    for folder in sorted({str(PurePosixPath(path).parent) for path in changed}):
        prefix = "" if folder == "." else folder + "/"
        siblings = [
            entry["path"][len(prefix) :]
            for entry in tree
            if entry["path"].startswith(prefix) and "/" not in entry["path"][len(prefix) :]
        ]
        shown = ", ".join(siblings[:SIBLING_LIMIT])
        more = f" … and {len(siblings) - SIBLING_LIMIT} more" if len(siblings) > SIBLING_LIMIT else ""
        lines.append(f"{prefix or './'}: {shown}{more}")
    lines.append(f"[look up {repo}:some/folder/ to list any other folder]")
    return "\n".join(lines)


def limit(text, chars, what):
    if len(text) <= chars:
        return text
    return text[:chars] + f"\n[{what} cut at {chars} characters; look it up for the rest]"

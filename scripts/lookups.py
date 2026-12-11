"""Let the agent read more of GitHub before it answers.

An agent asks for lookups as strings in its JSON answer:

    owner/repo:path/to/file          a file (at the pull request's head commit for its own repository)
    owner/repo:path/to/file@ref      a file at a branch, tag or commit
    owner/repo#123                   an issue or pull request, with its latest comments

The caller fetches them, appends them to the prompt and asks again, once. Each
file and the total are capped; anything cut or skipped is said so in the text
the agent sees, so it never mistakes a partial view for the whole.
"""

import re

from agents import complete_json
from github import GitHubError

MAX_LOOKUPS = 12
FILE_LIMIT = 60000
TOTAL_LIMIT = 250000
TREE_LIMIT = 4000
COMMENT_LIMIT = 10

REF = re.compile(r"(?P<repo>[\w.-]+/[\w.-]+)(?:#(?P<number>\d+)|:(?P<path>[^@\s]+)(?:@(?P<ref>[\w./-]+))?)")

LOOKUP_HELP = """You may ask to read more before answering, by listing up to {max} lookups:
"owner/repo:path" for a file, "owner/repo:path@ref" for a file at a branch, tag
or commit, and "owner/repo#123" for an issue or pull request. Ask only for what
would change your answer. If you list lookups, give your best answer anyway;
you will be asked again with the results, once."""


def read_file(gh, repo, path, ref=None):
    params = {"ref": ref} if ref else {}
    text = gh.get_text(f"/repos/{repo}/contents/{path}", "application/vnd.github.raw", **params)
    if len(text) > FILE_LIMIT:
        return (
            text[:FILE_LIMIT] + f"\n\n[cut: the file continues for {len(text) - FILE_LIMIT} more characters]"
        )
    return text


def read_thread(gh, repo, number):
    issue = gh.get(f"/repos/{repo}/issues/{number}")
    kind = "pull request" if issue.get("pull_request") else "issue"
    comments = gh.get(f"/repos/{repo}/issues/{number}/comments", per_page=100)[-COMMENT_LIMIT:]
    parts = [
        f"{kind} by {issue['user']['login']}, {issue['state']}: {issue['title']}",
        issue.get("body") or "(no description)",
    ]
    parts += [f"--- {c['user']['login']} ({c['created_at'][:10]}):\n{c.get('body') or ''}" for c in comments]
    if kind == "pull request":
        files = [f["filename"] for f in gh.get(f"/repos/{repo}/pulls/{number}/files", per_page=100)]
        parts.append("changed files: " + ", ".join(files))
    return "\n\n".join(parts)


def fetch(gh, requests, default_refs=None):
    """The lookups' contents as one markdown block, within the size limits."""
    default_refs = default_refs or {}
    blocks = []
    used = 0
    for index, request in enumerate(requests):
        request = request.strip()
        if index >= MAX_LOOKUPS:
            blocks.append(f"===== {request} =====\n[skipped: only {MAX_LOOKUPS} lookups are allowed]")
            continue
        match = REF.fullmatch(request)
        if match is None:
            blocks.append(
                f"===== {request} =====\n[not understood: use owner/repo:path or owner/repo#number]"
            )
            continue
        repo = match["repo"]
        try:
            if match["number"]:
                text = read_thread(gh, repo, match["number"])
            else:
                text = read_file(gh, repo, match["path"], match["ref"] or default_refs.get(repo))
        except GitHubError as error:
            text = f"[could not read it: {error.status}]"
        if used + len(text) > TOTAL_LIMIT:
            text = "[skipped: the lookups' total size limit was reached]"
        used += len(text)
        blocks.append(f"===== {request} =====\n{text}")
    return "\n\n".join(blocks)


def file_tree(gh, repo, sha):
    """The repository's file paths at a commit, as text, for the agent to choose lookups from."""
    try:
        tree = gh.get(f"/repos/{repo}/git/trees/{sha}", recursive=1)
    except GitHubError as error:
        return f"[could not list files: {error.status}]"
    paths = [entry["path"] for entry in tree["tree"] if entry["type"] == "blob"]
    text = "\n".join(paths[:TREE_LIMIT])
    if len(paths) > TREE_LIMIT or tree.get("truncated"):
        text += "\n[the list is cut; more files exist]"
    return text


def changed_files(gh, pr):
    """The new version of every file the pull request changes, as lookup results."""
    repo = pr["base"]["repo"]["full_name"]
    head = pr["head"]["repo"]["full_name"] if pr["head"]["repo"] else repo
    files = gh.paginate(f"/repos/{repo}/pulls/{pr['number']}/files")
    requests = [f"{head}:{f['filename']}@{pr['head']['sha']}" for f in files if f["status"] != "removed"]
    # Changed files are not counted against the agent's own lookups.
    blocks = []
    used = 0
    for request in requests:
        match = REF.fullmatch(request)
        try:
            text = read_file(gh, match["repo"], match["path"], match["ref"])
        except GitHubError as error:
            text = f"[could not read it: {error.status}]"
        if used + len(text) > TOTAL_LIMIT:
            text = "[skipped: the changed files' total size limit was reached]"
        used += len(text)
        blocks.append(f"===== {match['path']} =====\n{text}")
    return "\n\n".join(blocks) or "(none)"


def answer_with_lookups(gh, agent, system, prompt, schema, default_refs=None):
    """Ask the agent; if it lists lookups, fetch them and ask once more with the results."""
    result = complete_json(agent, system, prompt, schema)
    if not result.get("lookups"):
        return result
    found = fetch(gh, result["lookups"], default_refs)
    prompt += (
        f"\n\n# Lookups you asked for\n\n{found}\n\n"
        "This is the last round: give your final answer, and leave lookups empty."
    )
    return complete_json(agent, system, prompt, schema)

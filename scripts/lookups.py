"""Let the agent read more of GitHub before it answers.

An agent asks for lookups as strings in its JSON answer:

    owner/repo:path/to/file          a file (at the pull request's head commit for its own repository)
    owner/repo:path/to/file@ref      a file at a branch, tag or commit
    owner/repo:path/to/folder/       a folder's entries
    owner/repo#123                   an issue or pull request, with its latest comments

The caller fetches them, appends them to the prompt and asks again, once. Each
file and the total are capped; anything cut or skipped is said so in the text
the agent sees, so it never mistakes a partial view for the whole.
"""

import re

import codegraph
from agents import complete_json
from github import GitHubError

MAX_LOOKUPS = 12
FILE_LIMIT = 60000
TOTAL_LIMIT = 250000
COMMENT_LIMIT = 10

REF = re.compile(r"(?P<repo>[\w.-]+/[\w.-]+)(?:#(?P<number>\d+)|:(?P<path>[^@\s]+)(?:@(?P<ref>[\w./-]+))?)")

LOOKUP_HELP = """You may ask to read more before answering, by listing up to {max} lookups:
"owner/repo:path" for a file, "owner/repo:path@ref" for a file at a branch, tag
or commit, "owner/repo:folder/" to list a folder, and "owner/repo#123" for an
issue or pull request. Ask only for what
would change your answer. If you list lookups, give your best answer anyway;
you will be asked again with the results, once."""


def read_file(gh, repo, path, ref=None):
    params = {"ref": ref} if ref else {}
    if path.endswith("/"):
        entries = gh.get(f"/repos/{repo}/contents/{path.rstrip('/')}", **params)
        return "\n".join(e["name"] + ("/" if e["type"] == "dir" else "") for e in entries)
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


def fetch(gh, requests, default_refs=None, graph=None):
    """The lookups' contents as one markdown block, within the size limits."""
    default_refs = default_refs or {}
    blocks = []
    used = 0
    for index, request in enumerate(requests):
        request = request.strip()
        if index >= MAX_LOOKUPS:
            blocks.append(f"===== {request} =====\n[skipped: only {MAX_LOOKUPS} lookups are allowed]")
            continue
        if graph and codegraph.is_graph_request(request):
            text = graph.lookup(request)
            if used + len(text) > TOTAL_LIMIT:
                text = "[skipped: the lookups' total size limit was reached]"
            used += len(text)
            blocks.append(f"===== {request} =====\n{text}")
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


def answer_with_lookups(gh, agent, system, prompt, schema, default_refs=None, graph=None):
    """Ask the agent; if it lists lookups, fetch them and ask once more with the results."""
    result = complete_json(agent, system, prompt, schema)
    if not result.get("lookups"):
        return result
    found = fetch(gh, result["lookups"], default_refs, graph)
    # The first prompt goes again as its own part, so it can be read from the cache.
    follow_up = (
        f"# Lookups you asked for\n\n{found}\n\n"
        "This is the last round: give your final answer, and leave lookups empty."
    )
    return complete_json(agent, system, [prompt, follow_up], schema)

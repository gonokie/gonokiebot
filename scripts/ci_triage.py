"""Tell a pull request's CI failures apart by how the same checks fare on its base branch.

A check that also fails on the base branch was broken before the change; one
that passes there most likely fails because of the change; one that never runs
there (many checks run only on pull requests) cannot be told either way. Only
results are compared, so nothing is run and no AI is asked.
"""

import re

from github import GitHubError

FAILED_CONCLUSIONS = {"failure", "timed_out", "startup_failure"}
IGNORED_CONCLUSIONS = {"skipped", "cancelled", "neutral", "stale", "action_required", None}
FAILED_STATES = {"failure", "error"}
# Checks that are about the contributor, not the code: they never run on the base branch.
PAPERWORK = [
    (re.compile(r"\bcla\b|contributor license|easycla", re.IGNORECASE), "CLA not signed"),
    (re.compile(r"\bdco\b", re.IGNORECASE), "DCO sign-off missing"),
]
BASE_COMMITS = 5
NAMES_SHOWN = 3


def base_results(gh, repo, branch, names, commits=BASE_COMMITS):
    """Each named check's latest finished result on branch, "failure" or "success".

    Walks back over the branch's newest commits, so a check still running on
    the newest one is read from the commit before. Checks never seen are left out.
    """
    wanted = set(names)
    results = {}
    for commit in gh.get(f"/repos/{repo}/commits", sha=branch, per_page=commits):
        sha = commit["sha"]
        for run in gh.get(f"/repos/{repo}/commits/{sha}/check-runs", per_page=100)["check_runs"]:
            name, conclusion = run["name"], run["conclusion"]
            finished = run["status"] == "completed" and conclusion not in IGNORED_CONCLUSIONS
            if name in wanted and name not in results and finished:
                results[name] = "failure" if conclusion in FAILED_CONCLUSIONS else "success"
        for status in gh.get(f"/repos/{repo}/commits/{sha}/status")["statuses"]:
            name = status["context"]
            if name in wanted and name not in results and status["state"] != "pending":
                results[name] = "failure" if status["state"] in FAILED_STATES else "success"
        if wanted <= results.keys():
            break
    return results


def paperwork(names):
    """(the problems named by contributor checks such as a CLA, the remaining check names)."""
    problems, rest = [], []
    for name in names:
        problem = next((text for pattern, text in PAPERWORK if pattern.search(name)), None)
        if problem is None:
            rest.append(name)
        elif problem not in problems:
            problems.append(problem)
    return problems, rest


def triage(gh, repo, branch, names):
    """[(check name, "failure" | "success" | None)] for the base branch, or None if it cannot be read."""
    try:
        results = base_results(gh, repo, branch, names)
    except GitHubError:
        return None
    return [(name, results.get(name)) for name in names]


def codes(names):
    shown = ", ".join(f"`{name}`" for name in names[:NAMES_SHOWN])
    extra = len(names) - NAMES_SHOWN
    return shown + (f" and {extra} more" if extra > 0 else "")


def describe(triaged, branch, problems=()):
    """One line for the dashboard: which failures are likely the change's and which are not."""
    if triaged == []:
        return " · ".join(problems) or "CI failing"
    if triaged is None:
        return " · ".join([*problems, "CI failing"])
    yours = [name for name, result in triaged if result == "success"]
    before = [name for name, result in triaged if result == "failure"]
    unknown = [name for name, result in triaged if result is None]
    parts = []
    if yours:
        parts.append(f"likely yours (passes on `{branch}`): {codes(yours)}")
    if before:
        parts.append(f"also fails on `{branch}`: {codes(before)}")
    if unknown:
        parts.append(f"not run on `{branch}`: {codes(unknown)}")
    return " · ".join([*problems, "CI failing", *parts])

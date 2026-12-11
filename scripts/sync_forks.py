"""Bring your forks' default branches up to date with their upstream repositories.

    python3 sync_forks.py --dry-run    # list the forks it would sync

Every fork the app can reach is synced, except those listed under
[fork_sync] exclude in config.toml. A fork whose default branch has diverged
from upstream is reported and left alone.
"""

import argparse
import os
import sys

from github import GitHub, GitHubError, load_config


def forks(gh, config):
    exclude = set(config["fork_sync"]["exclude"])
    return [
        repo
        for repo in gh.own_repos(config["user"])
        if repo["fork"] and not repo["archived"] and repo["full_name"] not in exclude
    ]


def sync(gh, repo):
    """Returns a short result such as "fast-forward", "up to date" or "conflict"."""
    try:
        result = gh.post(f"/repos/{repo['full_name']}/merge-upstream", {"branch": repo["default_branch"]})
    except GitHubError as error:
        if error.status == 409:
            return "conflict: the fork has diverged from upstream"
        return f"failed: {error}"
    return "up to date" if result["merge_type"] == "none" else result["merge_type"]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--dry-run", action="store_true", help="list forks without syncing")
    args = parser.parse_args(argv)

    gh = GitHub()
    rows = []
    for repo in forks(gh, load_config()):
        outcome = "would sync" if args.dry_run else sync(gh, repo)
        if outcome.startswith(("conflict", "failed")):
            print(f"::warning::{repo['full_name']}: {outcome}")
        rows.append(f"| {repo['full_name']} | {outcome} |")
    report = "\n".join(["| fork | result |", "| --- | --- |", *rows])
    print(report)
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as file:
            file.write(f"## fork sync\n\n{report}\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())

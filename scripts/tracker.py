"""Keep the dashboard issue up to date with everything that needs your attention.

    python3 tracker.py --dry-run    # print the dashboard instead of writing it

The dashboard covers your open pull requests on other people's projects (CI,
reviews, conflicts, replies waiting on you), CI failures and security alerts on
your own repositories, and the bot's open "needs you" issues. It is one issue
in the bot repository, rewritten on every run. When something new needs you,
the bot also comments on it and mentions you, so GitHub notifies you. Upstream
projects are only read, never written to.
"""

import argparse
import datetime as dt
import json
import os
import re
import sys
from collections import Counter
from dataclasses import dataclass

from github import GitHub, GitHubError, load_config

DASHBOARD = "dashboard"
PUSH_LIMIT = 10
FAILED = {"failure", "timed_out", "startup_failure", "action_required"}
STATE = re.compile(r"<!-- gonokie-bot-state (.*?) -->", re.DOTALL)

PR_QUERY = """
query($q: String!) {
  search(query: $q, type: ISSUE, first: 50) {
    nodes {
      ... on PullRequest {
        number title url isDraft updatedAt mergeable reviewDecision
        repository { nameWithOwner }
        commits(last: 1) { nodes { commit { statusCheckRollup { state } } } }
        comments(last: 1) { nodes { createdAt author { login __typename } } }
        reviews(last: 1) { nodes { submittedAt author { login __typename } } }
      }
    }
  }
}
"""


@dataclass(frozen=True)
class Flag:
    kind: str  # stable, used to tell new problems from known ones
    text: str


def parse_time(value):
    return dt.datetime.fromisoformat(value)


def ci_state(pr):
    commits = pr["commits"]["nodes"]
    rollup = commits[0]["commit"]["statusCheckRollup"] if commits else None
    return rollup["state"].lower() if rollup else "none"


def last_activity(pr):
    """The newest comment or review, as (time, author node), or None."""
    events = [(c["createdAt"], c["author"]) for c in pr["comments"]["nodes"]]
    events += [(r["submittedAt"], r["author"]) for r in pr["reviews"]["nodes"] if r["submittedAt"]]
    return max(events, key=lambda event: event[0], default=None)


def pr_flags(pr, user, now, quiet_days):
    flags = []
    if ci_state(pr) in ("failure", "error"):
        flags.append(Flag("ci", "ci failing"))
    if pr["mergeable"] == "CONFLICTING":
        flags.append(Flag("conflict", "merge conflict"))
    if pr["reviewDecision"] == "CHANGES_REQUESTED":
        flags.append(Flag("changes", "changes requested"))
    last = last_activity(pr)
    if last and last[1] and last[1]["__typename"] != "Bot" and last[1]["login"] != user:
        flags.append(Flag("reply", f"{last[1]['login']} is waiting on you"))
    idle = (now - parse_time(pr["updatedAt"])).days
    if idle >= quiet_days:
        flags.append(Flag("quiet", f"quiet for {idle} days"))
    return flags


def upstream_prs(gh, user):
    query = f"author:{user} is:pr is:open archived:false -user:{user}"
    return [node for node in gh.graphql(PR_QUERY, q=query)["search"]["nodes"] if node]


def failing_workflows(gh, repo):
    runs = gh.get(
        f"/repos/{repo['full_name']}/actions/runs",
        branch=repo["default_branch"],
        per_page=30,
        exclude_pull_requests="true",
    )["workflow_runs"]
    latest = {}
    for run in runs:  # newest first
        latest.setdefault(run["workflow_id"], run)
    return [
        run for run in latest.values() if run["conclusion"] in ("failure", "timed_out", "startup_failure")
    ]


def alert_counts(gh, full_name):
    """Open security alerts by kind, as text like "dependabot: 2 (1 high)"; skips kinds that are off."""
    kinds = {
        "dependabot": lambda a: a["security_advisory"]["severity"],
        "code scanning": lambda a: a["rule"].get("security_severity_level") or a["rule"].get("severity"),
        "secret scanning": lambda a: "secret",
    }
    paths = {
        "dependabot": "dependabot",
        "code scanning": "code-scanning",
        "secret scanning": "secret-scanning",
    }
    found = []
    for kind, severity in kinds.items():
        try:
            alerts = list(gh.paginate(f"/repos/{full_name}/{paths[kind]}/alerts", state="open"))
        except GitHubError:
            continue  # the feature is off for this repository, or the app cannot read it
        if alerts:
            levels = Counter(severity(alert) for alert in alerts)
            serious = sum(levels[level] for level in ("critical", "high", "error", "secret"))
            found.append(f"{kind}: {len(alerts)}" + (f" ({serious} serious)" if serious else ""))
    return found


def needs_you_issues(gh, bot_repo):
    if not bot_repo:
        return []
    return list(gh.paginate(f"/repos/{bot_repo}/issues", state="open", labels="needs-you"))


def recent_pushes(gh, user, limit=PUSH_LIMIT):
    """Your latest public push to each branch, newest first, from your public events."""
    seen = set()
    pushes = []
    for event in gh.get(f"/users/{user}/events/public", per_page=100):
        if event["type"] != "PushEvent":
            continue
        repo = event["repo"]["name"]
        branch = event["payload"]["ref"].removeprefix("refs/heads/")
        if (repo, branch) in seen:
            continue
        seen.add((repo, branch))
        pushes.append(
            {"repo": repo, "branch": branch, "sha": event["payload"]["head"], "at": event["created_at"]}
        )
        if len(pushes) == limit:
            break
    return pushes


def commit_ci(check_runs):
    """One word for a commit's checks: failure, pending, success or none."""
    if not check_runs:
        return "none"
    if any(run["conclusion"] in FAILED for run in check_runs):
        return "failure"
    if any(run["status"] != "completed" for run in check_runs):
        return "pending"
    return "success"


def describe_push(gh, push):
    """Adds the commit's first line and its CI result to a push."""
    try:
        commit = gh.get(f"/repos/{push['repo']}/commits/{push['sha']}")
        runs = gh.get(f"/repos/{push['repo']}/commits/{push['sha']}/check-runs", per_page=100)["check_runs"]
    except GitHubError:
        return {**push, "title": "(commit no longer available)", "ci": "unknown"}
    return {**push, "title": commit["commit"]["message"].splitlines()[0], "ci": commit_ci(runs)}


def link(text, url):
    return f"[{text}]({url})"


def render(now, prs, pr_problems, repos, repo_problems, needs_you, pushes=()):
    attention = []
    for push in pushes:
        if push["ci"] == "failure":
            where = f"{push['repo']}:{push['branch']}"
            url = f"https://github.com/{push['repo']}/commit/{push['sha']}"
            attention.append(
                (f"push:{where}|{push['sha']}", link(where, url), "ci failing on your latest push")
            )
    for pr in prs:
        for flag in pr_problems[pr["url"]]:
            ref = f"{pr['repository']['nameWithOwner']}#{pr['number']}"
            attention.append((f"{pr['url']}|{flag.kind}", link(ref, pr["url"]), flag.text))
    for name, flags in repo_problems.items():
        for flag in flags:
            attention.append((f"{name}|{flag.kind}", link(name, f"https://github.com/{name}"), flag.text))
    for issue in needs_you:
        attention.append(
            (
                f"{issue['html_url']}|needs-you",
                link(issue["title"], issue["html_url"]),
                "decision held for you",
            )
        )

    lines = [
        f"_updated {now:%Y-%m-%d %H:%M} utc · refreshed every hour_",
        "",
        f"## needs you ({len(attention)})",
        "",
    ]
    if attention:
        lines += ["| where | what |", "| --- | --- |"]
        lines += [f"| {where} | {what} |" for _, where, what in attention]
    else:
        lines.append("nothing right now.")

    lines += ["", f"## open pull requests upstream ({len(prs)})", ""]
    if prs:
        lines += ["| pull request | ci | review | updated |", "| --- | --- | --- | --- |"]
        for pr in sorted(prs, key=lambda p: p["updatedAt"], reverse=True):
            ref = f"{pr['repository']['nameWithOwner']}#{pr['number']}"
            title = pr["title"].replace("|", "\\|")
            review = (pr["reviewDecision"] or "none").lower().replace("_", " ")
            draft = " (draft)" if pr["isDraft"] else ""
            lines.append(
                f"| {link(ref, pr['url'])}{draft}<br>{title} | {ci_state(pr)} | {review} | {pr['updatedAt'][:10]} |"
            )

    lines += ["", f"## recent pushes ({len(pushes)})", ""]
    if pushes:
        lines += ["| when | branch | latest commit | ci |", "| --- | --- | --- | --- |"]
        for push in pushes:
            url = f"https://github.com/{push['repo']}/commit/{push['sha']}"
            title = push["title"].replace("|", "\\|")
            when = push["at"][5:16].replace("T", " ")
            lines.append(
                f"| {when} | {push['repo']}:{push['branch']} | {link(push['sha'][:7], url)} {title} | {push['ci']} |"
            )
    else:
        lines.append("no public pushes recently.")

    lines += ["", f"## my repositories ({len(repos)})", ""]
    lines += ["| repository | status |", "| --- | --- |"]
    for repo in repos:
        flags = repo_problems.get(repo["full_name"], [])
        status = "; ".join(flag.text for flag in flags) or "ok"
        lines.append(f"| {link(repo['full_name'], repo['html_url'])} | {status} |")

    keys = sorted(key for key, _, _ in attention)
    lines += ["", f"<!-- gonokie-bot-state {json.dumps({'attention': keys})} -->"]
    return "\n".join(lines), {key: (where, what) for key, where, what in attention}


def collect(gh, config, now, bot_repo):
    user = config["user"]
    quiet = config["tracker"]["quiet_days"]
    prs = upstream_prs(gh, user)
    pr_problems = {pr["url"]: pr_flags(pr, user, now, quiet) for pr in prs}

    skip = set(config["tracker"]["skip_repos"])
    repos = [
        r
        for r in gh.own_repos(user)
        if r["owner"]["login"] == user and not r["fork"] and not r["archived"] and r["full_name"] not in skip
    ]
    repos.sort(key=lambda r: r["pushed_at"] or "", reverse=True)
    repo_problems = {}
    for repo in repos:
        flags = [Flag(f"ci:{run['name']}", f"{run['name']} failing") for run in failing_workflows(gh, repo)]
        flags += [Flag(f"alerts:{text.split(':')[0]}", text) for text in alert_counts(gh, repo["full_name"])]
        if flags:
            repo_problems[repo["full_name"]] = flags
    pushes = sorted(
        (describe_push(gh, push) for push in recent_pushes(gh, user)), key=lambda p: p["at"], reverse=True
    )
    return render(now, prs, pr_problems, repos, repo_problems, needs_you_issues(gh, bot_repo), pushes)


def find_dashboard(gh, bot_repo):
    issues = list(gh.paginate(f"/repos/{bot_repo}/issues", state="open", labels=DASHBOARD))
    return issues[0] if issues else None


def previous_keys(issue):
    match = STATE.search(issue["body"] or "") if issue else None
    return set(json.loads(match.group(1))["attention"]) if match else set()


def write_dashboard(gh, bot_repo, user, body, attention):
    issue = find_dashboard(gh, bot_repo)
    new = sorted(set(attention) - previous_keys(issue))
    if issue is None:
        try:
            gh.post(f"/repos/{bot_repo}/labels", {"name": DASHBOARD, "color": "b4befe"})
        except GitHubError:
            pass  # the label already exists
        issue = gh.post(
            f"/repos/{bot_repo}/issues", {"title": "dashboard", "body": body, "labels": [DASHBOARD]}
        )
        try:
            gh.graphql(
                "mutation($id: ID!) { pinIssue(input: {issueId: $id}) { issue { id } } }", id=issue["node_id"]
            )
        except GitHubError:
            pass  # pinning is a nicety
    else:
        gh.patch(f"/repos/{bot_repo}/issues/{issue['number']}", {"body": body})
    if new:
        items = "\n".join(f"- {attention[key][0]}: {attention[key][1]}" for key in new)
        gh.post(
            f"/repos/{bot_repo}/issues/{issue['number']}/comments",
            {"body": f"@{user} {len(new)} new thing(s) need you:\n\n{items}"},
        )
    print(f"dashboard #{issue['number']}: {len(attention)} item(s), {len(new)} new")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--dry-run", action="store_true", help="print the dashboard instead of writing it")
    args = parser.parse_args(argv)

    config = load_config()
    gh = GitHub()
    bot_repo = os.environ.get("GITHUB_REPOSITORY")
    now = dt.datetime.now(dt.UTC)
    body, attention = collect(gh, config, now, bot_repo)
    if args.dry_run or not bot_repo:
        print(body)
        return 0
    write_dashboard(gh, bot_repo, config["user"], body, attention)
    return 0


if __name__ == "__main__":
    sys.exit(main())

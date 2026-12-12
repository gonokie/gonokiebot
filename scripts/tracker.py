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
from collections import Counter
from dataclasses import dataclass

import ci_triage
from github import GitHub, GitHubError, load_config, quiet_refs

DASHBOARD = "dashboard"
PUSH_LIMIT = 10
FAILED = {"failure", "timed_out", "startup_failure", "action_required"}
STATE = re.compile(r"<!-- gonokie-bot-state (.*?) -->", re.DOTALL)

PR_QUERY = """
query($q: String!) {
  search(query: $q, type: ISSUE, first: 50) {
    nodes {
      ... on PullRequest {
        number title url isDraft updatedAt mergeable reviewDecision baseRefName
        repository { nameWithOwner }
        commits(last: 1) { nodes { commit { statusCheckRollup {
          state
          contexts(first: 100) { nodes {
            __typename
            ... on StatusContext { context state description }
            ... on CheckRun { name status conclusion }
          } }
        } } } }
        comments(last: 1) { nodes { createdAt author { login __typename } } }
        reviews(last: 1) { nodes { submittedAt author { login __typename } } }
      }
    }
  }
}
"""


NUDGE = "Friendly ping on this one when someone has a moment. Happy to make any changes it needs."


@dataclass(frozen=True)
class Flag:
    kind: str  # stable, used to tell new problems from known ones
    text: str


def parse_time(value):
    return dt.datetime.fromisoformat(value)


# A status that only a maintainer can clear, such as a preview deployment that
# needs a team member to authorise it, is not a failure of the change itself.
MAINTAINER_ONLY = re.compile(r"authori[sz]|approv", re.IGNORECASE)


def check_state(context):
    """failure, pending, waiting (on maintainers) or success, for one status or check run."""
    if context["__typename"] == "StatusContext":
        state = context["state"]
        if state in ("FAILURE", "ERROR"):
            return "waiting" if MAINTAINER_ONLY.search(context.get("description") or "") else "failure"
        return "pending" if state in ("PENDING", "EXPECTED") else "success"
    if context.get("conclusion") == "ACTION_REQUIRED":
        return "waiting"  # e.g. workflows waiting for a maintainer to approve a first-time contributor
    if context.get("conclusion") in ("FAILURE", "TIMED_OUT", "STARTUP_FAILURE"):
        return "failure"
    return "pending" if context.get("status") not in (None, "COMPLETED") else "success"


def ci_state(pr):
    """failure, pending, waiting, success or none for a pull request's latest commit."""
    commits = pr["commits"]["nodes"]
    rollup = commits[0]["commit"]["statusCheckRollup"] if commits else None
    if not rollup:
        return "none"
    contexts = (rollup.get("contexts") or {}).get("nodes")
    if not contexts:
        return rollup["state"].lower()
    states = {check_state(context) for context in contexts if context}
    return next((state for state in ("failure", "pending", "waiting") if state in states), "success")


def failing_checks(pr):
    """Names of the checks and statuses failing on a pull request's latest commit."""
    commits = pr["commits"]["nodes"]
    rollup = commits[0]["commit"]["statusCheckRollup"] if commits else None
    contexts = ((rollup or {}).get("contexts") or {}).get("nodes") or []
    names = [c.get("name") or c.get("context") for c in contexts if c and check_state(c) == "failure"]
    return list(dict.fromkeys(name for name in names if name))


def triage_ci(gh, pr, flags):
    """flags with the CI flag's text saying which failures also happen on the base branch."""
    names = failing_checks(pr)
    if not names or not any(flag.kind == "ci" for flag in flags):
        return flags
    branch = pr["baseRefName"]
    problems, names = ci_triage.paperwork(names)
    triaged = ci_triage.triage(gh, pr["repository"]["nameWithOwner"], branch, names) if names else []
    text = ci_triage.describe(triaged, branch, problems)
    return [Flag("ci", text) if flag.kind == "ci" else flag for flag in flags]


def is_bot(author, bot_accounts):
    """Apps, and the automated accounts that post as ordinary users (CLA checkers and the like)."""
    login = author["login"].lower()
    return (
        author["__typename"] == "Bot"
        or login.endswith(("bot", "[bot]"))
        or login in {name.lower() for name in bot_accounts}
    )


def last_activity(pr):
    """The newest comment or review, as (time, author node), or None."""
    events = [(c["createdAt"], c["author"]) for c in pr["comments"]["nodes"]]
    events += [(r["submittedAt"], r["author"]) for r in pr["reviews"]["nodes"] if r["submittedAt"]]
    return max(events, key=lambda event: event[0], default=None)


def pr_flags(pr, user, now, quiet_days, bot_accounts=()):
    flags = []
    if ci_state(pr) in ("failure", "error"):
        flags.append(Flag("ci", "CI failing"))
    if pr["mergeable"] == "CONFLICTING":
        flags.append(Flag("conflict", "merge conflict"))
    if pr["reviewDecision"] == "CHANGES_REQUESTED":
        flags.append(Flag("changes", "changes requested"))
    last = last_activity(pr)
    if last and last[1] and not is_bot(last[1], bot_accounts) and last[1]["login"] != user:
        flags.append(Flag("reply", f"{last[1]['login']} is waiting on you"))
    idle = (now - parse_time(pr["updatedAt"])).days
    if idle >= quiet_days:
        # Suggest a nudge only when the next move is the maintainers'.
        text = f"quiet for {idle} days"
        if not flags and not pr["isDraft"]:
            text += f"; <details><summary>suggested nudge</summary>{NUDGE}</details>"
        flags.append(Flag("quiet", text))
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
    """The branch as it is now: its latest commit's first line and CI result.

    The public events feed lags and skips pushes, so its commit may be out of
    date; the branch itself says what is there now. A deleted branch gives None.
    """
    try:
        head = gh.get(f"/repos/{push['repo']}/branches/{push['branch']}")["commit"]
    except GitHubError:
        return None
    sha = head["sha"]
    try:
        runs = gh.get(f"/repos/{push['repo']}/commits/{sha}/check-runs", per_page=100)["check_runs"]
    except GitHubError:
        runs = []
    pushed = max(push["at"], head["commit"]["committer"]["date"])
    title = head["commit"]["message"].splitlines()[0]
    return {**push, "sha": sha, "at": pushed, "title": title, "ci": commit_ci(runs)}


CI_WORDS = {
    "success": "passing",
    "failure": "**failing**",
    "error": "**failing**",
    "pending": "running",
    "expected": "running",
    "waiting": "awaiting maintainers",
    "none": "–",
}
REVIEW_WORDS = {
    "APPROVED": "approved",
    "CHANGES_REQUESTED": "**changes requested**",
    "REVIEW_REQUIRED": "awaiting review",
    None: "–",
}
TITLE_LIMIT = 72


def link(text, url):
    return f"[{text}]({url})"


def short(text, limit=TITLE_LIMIT):
    text = text.replace("|", "\\|").replace("<", "&lt;")
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def ago(now, value):
    seconds = (now - parse_time(value.replace("Z", "+00:00"))).total_seconds()
    if seconds < 3600:
        return f"{max(1, int(seconds // 60))}m ago"
    if seconds < 86400:
        return f"{int(seconds // 3600)}h ago"
    return f"{int(seconds // 86400)}d ago"


def render(now, prs, pr_problems, repos, repo_problems, needs_you, pushes=()):
    # Each entry: (state key, where, what). Keys stay one per problem so that the
    # bot mentions you only for new problems; rows group them per item.
    attention = []
    rows = {}

    def add(key, kind, where, detail, what):
        attention.append((key, where, what))
        row = rows.setdefault(where, {"detail": detail, "reasons": []})
        row["reasons"].append(what)

    for push in pushes:
        if push["ci"] == "failure":
            where = f"{push['repo']}:{push['branch']}"
            url = f"https://github.com/{push['repo']}/commit/{push['sha']}"
            add(
                f"push:{where}|{push['sha']}",
                "push",
                link(where, url),
                short(push["title"], 60),
                "CI failing on your latest push",
            )
    for pr in prs:
        ref = f"{pr['repository']['nameWithOwner']}#{pr['number']}"
        for flag in pr_problems[pr["url"]]:
            add(
                f"{pr['url']}|{flag.kind}", flag.kind, link(ref, pr["url"]), short(pr["title"], 60), flag.text
            )
    for name, flags in repo_problems.items():
        for flag in flags:
            add(f"{name}|{flag.kind}", flag.kind, link(name, f"https://github.com/{name}"), "", flag.text)
    for issue in needs_you:
        add(
            f"{issue['html_url']}|needs-you",
            "needs-you",
            link(issue["title"], issue["html_url"]),
            "",
            "a decision is waiting for you",
        )

    # A failing latest push marks its repository too (already listed under needs you).
    failing_pushes = {}
    for push in pushes:
        if push["ci"] == "failure":
            failing_pushes.setdefault(push["repo"], []).append(f"CI failing on `{push['branch']}`")
    unhealthy = set(repo_problems) | set(failing_pushes)
    healthy = [r for r in repos if r["full_name"] not in unhealthy]
    drafts = sum(1 for pr in prs if pr["isDraft"])
    summary = [
        f"**{len(rows)} need{'s' if len(rows) == 1 else ''} you**" if rows else "**all clear**",
        f"{len(prs)} open pull request{'s' * (len(prs) != 1)}" + (f" ({drafts} draft)" if drafts else ""),
        f"{len(healthy)} of {len(repos)} repositories healthy",
    ]
    lines = [
        "> [!IMPORTANT]" if rows else "> [!TIP]",
        "> " + " · ".join(summary),
        "",
        (
            f"<sub>updated {now:%Y-%m-%d %H:%M} UTC · refreshed every 15 minutes · "
            "ask the bot anything by opening an issue here</sub>"
        ),
        "",
        "## needs you",
        "",
    ]
    if rows:
        lines += ["| where | what |", "| --- | --- |"]
        for where, row in rows.items():
            detail = f"<br><sub>{row['detail']}</sub>" if row["detail"] else ""
            lines.append(f"| {where}{detail} | {'<br>'.join(row['reasons'])} |")
    else:
        lines.append("Nothing right now.")

    lines += ["", f"## open pull requests · {len(prs)}", ""]
    if prs:
        lines += ["| project | pull request | CI | review | updated |", "| --- | --- | --- | --- | --- |"]
        by_project = {}
        for pr in sorted(prs, key=lambda p: p["updatedAt"], reverse=True):
            by_project.setdefault(pr["repository"]["nameWithOwner"], []).append(pr)
        for project, items in by_project.items():
            for index, pr in enumerate(sorted(items, key=lambda p: p["number"], reverse=True)):
                name = f"**{project}**" if index == 0 else ""
                draft = " `draft`" if pr["isDraft"] else ""
                review = REVIEW_WORDS.get(pr["reviewDecision"], pr["reviewDecision"] or "–")
                lines.append(
                    f"| {name} | {link('#' + str(pr['number']), pr['url'])}{draft} {short(pr['title'])} "
                    f"| {CI_WORDS.get(ci_state(pr), ci_state(pr))} | {review} | {ago(now, pr['updatedAt'])} |"
                )
    else:
        lines.append("None open.")

    lines += ["", "## recent pushes", ""]
    if pushes:
        lines += ["| where | latest commit | CI | when |", "| --- | --- | --- | --- |"]
        for push in pushes:
            url = f"https://github.com/{push['repo']}/commit/{push['sha']}"
            lines.append(
                f"| {push['repo']}<br><sub>`{push['branch']}`</sub> "
                f"| {short(push['title'], 64)} {link('`' + push['sha'][:7] + '`', url)} "
                f"| {CI_WORDS.get(push['ci'], '–')} | {ago(now, push['at'])} |"
            )
    else:
        lines.append("No public pushes recently.")

    lines += ["", f"## my repositories · {len(repos)}", ""]
    problem_repos = [r for r in repos if r["full_name"] in unhealthy]
    if problem_repos:
        lines += ["| repository | problem |", "| --- | --- |"]
        for repo in problem_repos:
            flags = repo_problems.get(repo["full_name"], [])
            reasons = [flag.text for flag in flags]
            what = "<br>".join(reasons + failing_pushes.get(repo["full_name"], []))
            lines.append(f"| {link(repo['full_name'], repo['html_url'])} | {what} |")
        lines.append("")
    if healthy:
        names = " · ".join(link(r["name"], r["html_url"]) for r in healthy)
        lines += [
            "<details>",
            f"<summary>{len(healthy)} healthy: CI passing, no open security alerts</summary>",
            "",
            names,
            "",
            "</details>",
        ]

    keys = sorted(key for key, _, _ in attention)
    # The counts are also read by the profile README (gonokie/gonokie, scripts/live.py).
    summary = {
        "needs_you": len(rows),
        "open_prs": len(prs),
        "drafts": drafts,
        "healthy": len(healthy),
        "repos": len(repos),
        "updated": f"{now:%Y-%m-%dT%H:%MZ}",
    }
    # The state marker keeps its keys exactly as before, so known problems stay known.
    state = json.dumps({"attention": keys, "summary": summary})
    body = quiet_refs("\n".join(lines)) + f"\n\n<!-- gonokie-bot-state {state} -->"
    return body, {key: (where, what) for key, where, what in attention}


def collect(gh, config, now, bot_repo):
    user = config["user"]
    quiet = config["tracker"]["quiet_days"]
    prs = upstream_prs(gh, user)
    bots = config["tracker"].get("bot_accounts", [])
    pr_problems = {pr["url"]: triage_ci(gh, pr, pr_flags(pr, user, now, quiet, bots)) for pr in prs}

    skip = set(config["tracker"]["skip_repos"])
    repos = [
        r
        for r in gh.own_repos(user)
        if r["owner"]["login"] == user and not r["fork"] and not r["archived"] and r["full_name"] not in skip
    ]
    repos.sort(key=lambda r: r["pushed_at"] or "", reverse=True)
    repo_problems = {}
    for repo in repos:
        flags = [
            Flag(f"ci:{run['name']}", f"{run['name']} workflow failing")
            for run in failing_workflows(gh, repo)
        ]
        flags += [Flag(f"alerts:{text.split(':')[0]}", text) for text in alert_counts(gh, repo["full_name"])]
        if flags:
            repo_problems[repo["full_name"]] = flags
    described = (describe_push(gh, push) for push in recent_pushes(gh, user))
    pushes = sorted((push for push in described if push), key=lambda p: p["at"], reverse=True)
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
            {"body": quiet_refs(f"@{user} {len(new)} new thing(s) need you:\n\n{items}")},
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
    else:
        write_dashboard(gh, bot_repo, config["user"], body, attention)


if __name__ == "__main__":
    main()

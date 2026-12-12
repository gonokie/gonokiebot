"""Wait for SonarCloud's analysis of a commit and fail when its quality gate fails.

    python3 sonar_gate.py --revision SHA [--pull-request NUMBER]

SonarCloud's automatic analysis runs on its own servers after a push, so this
polls its public API until an analysis of the commit appears, then reads that
analysis's quality gate. The project must be public, so no token is needed.
The project key comes from [sonarcloud] project in config.toml; without one the
check is skipped.
"""

import argparse
import json
import os
import sys
import time
import urllib.parse
import urllib.request

from github import load_config

API = "https://sonarcloud.io/api"


def fetch(path, **params):
    url = f"{API}/{path}?{urllib.parse.urlencode(params)}"
    with urllib.request.urlopen(url, timeout=30) as response:
        return json.load(response)


def find_analysis(project, revision, pull_request=None, branch="main"):
    """The key of SonarCloud's analysis of revision, or None if there is none yet."""
    scope = {"pullRequest": pull_request} if pull_request else {"branch": branch}
    analyses = fetch("project_analyses/search", project=project, ps=20, **scope)["analyses"]
    return next((a["key"] for a in analyses if a.get("revision") == revision), None)


def gate(analysis):
    """(status, failed conditions) of an analysis's quality gate."""
    status = fetch("qualitygates/project_status", analysisId=analysis)["projectStatus"]
    failed = [
        f"{c['metricKey']}: {c.get('actualValue')} (needs {c.get('comparator')} {c.get('errorThreshold')})"
        for c in status.get("conditions", [])
        if c["status"] == "ERROR"
    ]
    return status["status"], failed


def wait_for_analysis(project, revision, pull_request, timeout, interval, sleep=time.sleep):
    waited = 0
    while True:
        analysis = find_analysis(project, revision, pull_request)
        if analysis or waited >= timeout:
            return analysis
        sleep(interval)
        waited += interval


def report(lines):
    print("\n".join(lines))
    summary = os.environ.get("GITHUB_STEP_SUMMARY")
    if summary:
        with open(summary, "a", encoding="utf-8") as file:
            file.write("## SonarCloud\n\n" + "\n".join(f"- {line}" for line in lines) + "\n")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--revision", required=True, help="the commit SonarCloud analysed")
    parser.add_argument("--pull-request", help="the pull request number, for a pull request's analysis")
    parser.add_argument("--timeout", type=int, default=900, help="seconds to wait for the analysis")
    parser.add_argument("--interval", type=int, default=20, help="seconds between checks")
    args = parser.parse_args(argv)

    project = load_config().get("sonarcloud", {}).get("project")
    if not project:
        print("no [sonarcloud] project in config.toml; skipping")
        return 0
    dashboard = f"https://sonarcloud.io/dashboard?id={project}"
    if args.pull_request:
        dashboard += f"&pullRequest={args.pull_request}"

    analysis = wait_for_analysis(project, args.revision, args.pull_request, args.timeout, args.interval)
    if analysis is None:
        report([f"no SonarCloud analysis of {args.revision[:7]} after {args.timeout}s", dashboard])
        return 1
    status, failed = gate(analysis)
    report([f"quality gate {status} for {args.revision[:7]}", *failed, dashboard])
    return 1 if status == "ERROR" else 0


if __name__ == "__main__":
    sys.exit(main())

"""Create the bot's GitHub App in one click and store its credentials in your copy.

    python3 scripts/create_app.py [--repo you/your-bot] [--name your-app-name]

Uses GitHub's app manifest flow: a page on this machine sends GitHub the app's
settings and permissions, you press "Create GitHub App" once, and GitHub
returns the new app's client ID and private key here. They go straight into
the repository's BOT_CLIENT_ID variable and BOT_PRIVATE_KEY secret through the
gh command line tool; the key is never printed or written to disk. Then you
install the app on your account from the link it prints.

Needs gh signed in with access to the repository's settings.
"""

import argparse
import html
import http.server
import json
import secrets
import subprocess
import sys
import threading
import urllib.parse
import urllib.request
import webbrowser

PERMISSIONS = {
    "actions": "read",
    "checks": "read",
    "contents": "write",
    "workflows": "write",
    "issues": "write",
    "pull_requests": "write",
    "vulnerability_alerts": "read",
    "security_events": "read",
    "secret_scanning_alerts": "read",
    "metadata": "read",
}
TIMEOUT = 600


def manifest(name, repo, redirect_url):
    """The app's settings, as GitHub's manifest flow expects them."""
    url = f"https://github.com/{repo}"
    return {
        "name": name,
        "url": url,
        "description": f"A personal GitHub assistant, run from {repo}",
        "hook_attributes": {"url": url, "active": False},
        "redirect_url": redirect_url,
        "public": False,
        "default_permissions": PERMISSIONS,
        "default_events": [],
    }


def form_page(app_manifest, state, org=None):
    """A page that sends the manifest to GitHub as soon as it opens."""
    where = f"organizations/{org}/settings/apps/new" if org else "settings/apps/new"
    action = f"https://github.com/{where}?state={state}"
    value = html.escape(json.dumps(app_manifest), quote=True)
    return f"""<!DOCTYPE html>
<html><head><meta charset="utf-8"><title>Create the bot's GitHub App</title></head>
<body onload="document.forms[0].submit()">
<form method="post" action="{html.escape(action, quote=True)}">
<input type="hidden" name="manifest" value="{value}">
<p>Sending you to GitHub to create the app. If nothing happens, press
<button type="submit">Continue to GitHub</button></p>
</form></body></html>"""


def convert(code):
    """Exchange the code GitHub returns for the new app's details, private key included."""
    request = urllib.request.Request(
        f"https://api.github.com/app-manifests/{urllib.parse.quote(code)}/conversions",
        method="POST",
        headers={"Accept": "application/vnd.github+json", "User-Agent": "gonokiebot-setup"},
    )
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.load(response)


def store(repo, app, run=subprocess.run):
    """Save the client ID as a variable and the private key as a secret of repo."""
    run(["gh", "variable", "set", "BOT_CLIENT_ID", "-R", repo, "--body", app["client_id"]], check=True)
    run(["gh", "secret", "set", "BOT_PRIVATE_KEY", "-R", repo], input=app["pem"], text=True, check=True)


def current_repo(run=subprocess.run):
    result = run(
        ["gh", "repo", "view", "--json", "nameWithOwner", "-q", ".nameWithOwner"],
        capture_output=True,
        text=True,
        check=True,
    )
    return result.stdout.strip()


class Flow:
    """Serves the manifest page and waits for GitHub to come back with a code."""

    def __init__(self, name, repo, org=None):
        self.name, self.repo, self.org = name, repo, org
        self.state = secrets.token_urlsafe(16)
        self.code = None
        self.done = threading.Event()
        flow = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                url = urllib.parse.urlsplit(self.path)
                query = urllib.parse.parse_qs(url.query)
                if url.path == "/":
                    flow.reply(self, 200, flow.page())
                elif url.path == "/callback" and query.get("state") == [flow.state] and query.get("code"):
                    flow.code = query["code"][0]
                    flow.reply(
                        self, 200, "<p>App created. You can close this tab and return to the terminal.</p>"
                    )
                    flow.done.set()
                else:
                    flow.reply(self, 400, "<p>Unexpected request.</p>")

            def log_message(self, *args):
                pass

        self.server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]

    def page(self):
        redirect = f"http://127.0.0.1:{self.port}/callback"
        return form_page(manifest(self.name, self.repo, redirect), self.state, self.org)

    @staticmethod
    def reply(handler, status, body):
        data = body.encode()
        handler.send_response(status)
        handler.send_header("Content-Type", "text/html; charset=utf-8")
        handler.send_header("Content-Length", str(len(data)))
        handler.end_headers()
        handler.wfile.write(data)

    def wait(self, timeout=TIMEOUT):
        thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        thread.start()
        try:
            self.done.wait(timeout)
        finally:
            self.server.shutdown()
        return self.code


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--repo", help="your copy of the bot, as owner/name (default: this checkout's)")
    parser.add_argument("--name", help="the app's name, unique across GitHub (default: <owner>-bot)")
    parser.add_argument("--org", help="create the app under this organization instead of your account")
    args = parser.parse_args(argv)

    repo = args.repo or current_repo()
    owner = repo.split("/")[0]
    flow = Flow(args.name or f"{owner}-bot", repo, args.org)
    start = f"http://127.0.0.1:{flow.port}/"
    print(f"Opening {start} to create the app on GitHub. Press 'Create GitHub App' there.")
    webbrowser.open(start)
    code = flow.wait()
    if not code:
        print(f"No answer from GitHub within {TIMEOUT // 60} minutes; run this again.", file=sys.stderr)
        return 1
    app = convert(code)
    store(repo, app)
    print(f"Created the app {app['slug']} and saved BOT_CLIENT_ID and BOT_PRIVATE_KEY to {repo}.")
    print(f"Now install it on your account, choosing All repositories: {app['html_url']}/installations/new")
    print(f'Then set user = "{owner}" in config.toml if you have not, and add your agent\'s secret.')
    return 0


if __name__ == "__main__":
    sys.exit(main())

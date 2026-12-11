"""A small GitHub API client for the bot's scripts, using only the standard library.

The token comes from GH_TOKEN. In Actions that is a GitHub App installation
token; locally it can be any token that can read the same data.
"""

import json
import os
import tomllib
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

API = "https://api.github.com"
CONFIG = Path(__file__).resolve().parent.parent / "config.toml"


class GitHubError(Exception):
    """A request that GitHub answered with an error status."""

    def __init__(self, status, message):
        super().__init__(f"{status}: {message}")
        self.status = status


class GitHub:
    def __init__(self, token=None):
        self.token = token or os.environ["GH_TOKEN"]

    def request(self, method, path, body=None, accept="application/vnd.github+json", **params):
        url = path if path.startswith("https://") else API + path
        if params:
            url += ("&" if "?" in url else "?") + urllib.parse.urlencode(params)
        data = None if body is None else json.dumps(body).encode()
        request = urllib.request.Request(
            url,
            data=data,
            method=method,
            headers={
                "Authorization": f"Bearer {self.token}",
                "Accept": accept,
                "X-GitHub-Api-Version": "2022-11-28",
                "User-Agent": "gonokie-bot",
            },
        )
        try:
            with urllib.request.urlopen(request, timeout=30) as response:
                raw = response.read()
        except urllib.error.HTTPError as error:
            message = error.read().decode(errors="replace")[:300]
            raise GitHubError(error.code, message) from None
        if accept != "application/vnd.github+json":
            return raw.decode(errors="replace")
        return json.loads(raw) if raw else None

    def get(self, path, **params):
        return self.request("GET", path, **params)

    def get_text(self, path, accept, **params):
        """A response in another media type, such as a pull request's diff."""
        return self.request("GET", path, accept=accept, **params)

    def post(self, path, body):
        return self.request("POST", path, body)

    def patch(self, path, body):
        return self.request("PATCH", path, body)

    def paginate(self, path, key=None, **params):
        """Yield every item of a paginated list; key names the list in a wrapped response."""
        params.setdefault("per_page", 100)
        page = 1
        while True:
            data = self.get(path, page=page, **params)
            items = data[key] if key else data
            yield from items
            if len(items) < params["per_page"]:
                return
            page += 1

    def graphql(self, query, **variables):
        data = self.post("/graphql", {"query": query, "variables": variables})
        if data.get("errors"):
            raise GitHubError(200, json.dumps(data["errors"])[:300])
        return data["data"]

    def own_repos(self, user):
        """The repositories the bot looks after.

        With an installation token, that is every repository the app is
        installed on. Any other token falls back to the user's own public
        repositories, which is enough for a local dry run.
        """
        try:
            return list(self.paginate("/installation/repositories", key="repositories"))
        except GitHubError as error:
            if error.status not in (401, 403, 404):
                raise
            return list(self.paginate(f"/users/{user}/repos", type="owner"))


def load_config():
    with open(CONFIG, "rb") as file:
        return tomllib.load(file)

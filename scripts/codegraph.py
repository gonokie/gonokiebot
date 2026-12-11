"""Code-graph lookups through gortex (https://github.com/zzet/gortex).

During a review, the pull request's head commit is checked out and indexed, and
the agent can ask for a symbol's definitions, one function's source, its
callers or its usages, instead of reading whole files:

    symbol:Name     where Name is defined
    source:Name     the source of Name only
    callers:Name    what calls Name
    usages:Name     everywhere Name is used

Name is a plain name such as try_call_dunder_get, or a full id from an earlier
answer, such as src/app.rs::Type.method.

gortex runs with its own home folder and store, so nothing outside the
temporary folder is read or written. If gortex is not installed, or indexing
fails or takes too long, reviews go on without it.
"""

import base64
import json
import os
import shutil
import subprocess
import tempfile
import time
from pathlib import Path

KINDS = ("symbol", "source", "callers", "usages")
PREFIX = "repo/"  # gortex names a repository by its folder, and the checkout is always "repo"
MATCH_LIMIT = 5
LIST_LIMIT = 40
SOURCE_LIMIT = 20000

HELP = """
Code-graph lookups also work on the pull request's head commit:

    symbol:Name      where Name is defined
    source:Name      just that function's or type's source, not the whole file
    callers:Name     what calls Name
    usages:Name      everywhere Name is used

Name is a plain name (try_call_dunder_get) or a full id from an earlier answer
(src/types.rs::Type.try_call_dunder_get). Prefer source: and callers: over
reading whole files: they cost far fewer tokens.
"""


def is_graph_request(request):
    kind, _, name = request.partition(":")
    return kind in KINDS and bool(name.strip()) and "/" not in kind


class CodeGraph:
    """One gortex daemon, with one pull request's checkout indexed."""

    def __init__(self, binary, folder, timeout):
        self.binary = binary
        self.folder = Path(folder)
        self.checkout = self.folder / "repo"
        self.timeout = timeout
        # Only what gortex needs: none of the run's tokens reach it.
        self.env = {"PATH": os.environ.get("PATH", ""), "HOME": str(self.folder / "home")}

    @classmethod
    def open(cls, gh_token, repo, sha, config):
        """Check out repo at sha and index it, or return None (and say why) if that fails."""
        binary = shutil.which("gortex")
        if not config.get("enabled") or not binary:
            return None
        graph = cls(binary, tempfile.mkdtemp(prefix="codegraph-"), config["index_timeout"])
        try:
            graph.fetch(gh_token, repo, sha, config["max_checkout_mb"])
            graph.run("daemon", "start", "--detach", "--backend-path", str(graph.folder / "store.sqlite"))
            graph.track()
        except (OSError, subprocess.SubprocessError, ValueError) as error:
            print(f"::warning::code graph unavailable for {repo}: {str(error)[:300]}")
            graph.close()
            return None
        return graph

    def fetch(self, gh_token, repo, sha, max_mb):
        self.checkout.mkdir(parents=True)
        auth = []
        if gh_token:
            # The token goes in a header for this one command, never into the checkout's config.
            basic = base64.b64encode(f"x-access-token:{gh_token}".encode()).decode()
            auth = ["-c", f"http.extraHeader=Authorization: Basic {basic}"]
        git = ["git", "-C", str(self.checkout)]
        subprocess.run([*git, "init", "-q"], check=True, timeout=60)
        subprocess.run(
            [*git, *auth, "fetch", "-q", "--depth", "1", f"https://github.com/{repo}.git", sha],
            check=True,
            timeout=600,
            capture_output=True,
        )
        subprocess.run([*git, "checkout", "-q", "FETCH_HEAD"], check=True, timeout=300)
        size = sum(f.stat().st_size for f in self.checkout.rglob("*") if f.is_file()) / 1e6
        if size > max_mb:
            raise ValueError(f"checkout is {size:.0f} MB, over the {max_mb} MB limit")

    def track(self):
        """Index the checkout. A daemon that has just started refuses until it is ready, so retry."""
        deadline = time.monotonic() + self.timeout
        while True:
            try:
                self.run("track", str(self.checkout), "--loading-wait", f"{self.timeout}s")
                return
            except subprocess.SubprocessError as error:
                if "retry shortly" not in str(error) or time.monotonic() > deadline:
                    raise
                time.sleep(5)

    def run(self, *args):
        completed = subprocess.run(
            [self.binary, *args],
            check=False,
            capture_output=True,
            text=True,
            timeout=self.timeout + 60,
            cwd=self.checkout,
            env=self.env,
        )
        if completed.returncode != 0:
            raise subprocess.SubprocessError((completed.stderr or completed.stdout).strip()[-300:])
        return completed.stdout

    def close(self):
        try:
            self.run("daemon", "stop")
        except (OSError, subprocess.SubprocessError):
            pass
        shutil.rmtree(self.folder, ignore_errors=True)

    def matches(self, name):
        """Symbols whose name is exactly name (or the one with this full id)."""
        if "::" in name:
            return [{"id": PREFIX + name.removeprefix(PREFIX)}]
        results = json.loads(self.run("query", "symbol", name, "--limit", "50", "--format", "json"))[
            "results"
        ]
        return [r for r in results if r["name"] == name][:MATCH_LIMIT]

    def lookup(self, request):
        kind, _, name = request.partition(":")
        name = name.strip()
        try:
            found = self.matches(name)
            if not found:
                return f"no symbol named {name!r} in the pull request's head commit"
            if kind == "symbol":
                return "\n".join(
                    f"{plain(r['id'])}  {plain(r['file_path'])}:{r['start_line']}" for r in found
                )
            return "\n\n".join(getattr(self, kind)(r["id"]) for r in found)
        except (OSError, subprocess.SubprocessError, ValueError, KeyError) as error:
            return f"[code graph lookup failed: {str(error)[:200]}]"

    def source(self, symbol_id):
        out = json.loads(
            self.run(
                "call",
                "read",
                "--arg",
                "operation=source",
                "--arg",
                "target=" + json.dumps({"symbol": symbol_id}),
                "--arg",
                'context={"context_lines":0}',
            )
        )
        lines = out["source"].splitlines()
        body = "\n".join(f"{n:>6}| {line}" for n, line in enumerate(lines, start=out["start_line"]))
        if len(body) > SOURCE_LIMIT:
            body = body[:SOURCE_LIMIT] + f"\n[cut at {SOURCE_LIMIT} characters]"
        return f"--- {plain(symbol_id)} ({plain(out['file_path'])}:{out['start_line']}) ---\n{body}"

    def callers(self, symbol_id):
        return self.listing("callers", symbol_id)

    def usages(self, symbol_id):
        return self.listing("usages", symbol_id)

    def listing(self, query, symbol_id):
        out = self.run("query", query, symbol_id, "--depth", "1", "--limit", str(LIST_LIMIT + 1))
        rows = [row for row in out.splitlines() if row.strip()]
        lines = [plain(" ".join(row.split()[1:])) for row in rows if symbol_id not in row.split()[1:2]]
        more = f"\n[only the first {LIST_LIMIT} shown]" if len(lines) > LIST_LIMIT else ""
        return f"--- {query} of {plain(symbol_id)} ---\n" + ("\n".join(lines[:LIST_LIMIT]) or "(none)") + more


def plain(text):
    """gortex ids and paths without the checkout's folder name."""
    return " ".join(word.removeprefix(PREFIX) for word in text.split(" "))

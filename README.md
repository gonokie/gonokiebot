# gonokie-bot

A bot for [@gonokie](https://github.com/gonokie). It runs on scheduled GitHub
Actions and acts through a GitHub App, so everything it does shows up as
`gonokie-bot[bot]` (or as you, if you choose).

| job | when | what it does |
| --- | --- | --- |
| [tracker](.github/workflows/tracker.yml) | hourly | Rewrites the pinned **dashboard** issue: your open pull requests upstream (CI, reviews, conflicts, replies waiting on you), CI failures and security alerts on your repositories, and decisions held for you. Mentions you when something new needs you. |
| [review](.github/workflows/review.yml) | every 15 min | Reviews open pull requests on your repositories with the configured AI agent, against [GUIDELINES.md](GUIDELINES.md). Posts the review itself when confident; otherwise opens a **needs you** issue with its draft. |
| [fork sync](.github/workflows/fork-sync.yml) | hourly | Brings your forks' default branches up to date with upstream. |
| [checks](.github/workflows/checks.yml) | on each pull request, in repositories that opt in | Lint, format, unit tests with coverage, the slop check, and security scans: zizmor (workflows), gitleaks (leaked secrets), osv-scanner (vulnerable dependencies). |

## How it decides

The agent rates its confidence in every review. At or above
`act_threshold` in [config.toml](config.toml) the bot acts like you would;
below it, it asks you instead. It also always asks you before:

- approving a pull request someone else wrote, and
- reviewing a diff too large to read whole.

The bot only writes to your own repositories. Upstream projects are read for
the dashboard and never commented on: several of them (astral-sh, prefix-dev)
do not accept AI-written comments or pull requests, so replies there stay
yours.

## Switching the AI agent

Edit `[agent]` in config.toml:

```toml
[agent]
provider = "openai"   # or "claude", "gemini"
model = "<a model that provider offers>"
```

and add that provider's key as a repository secret: `ANTHROPIC_API_KEY`,
`OPENAI_API_KEY` or `GEMINI_API_KEY`. Each provider is a small adapter in
[scripts/agents.py](scripts/agents.py) using that provider's official SDK;
adding another provider means adding one function there.

## Setup

1. **Create the GitHub App** at Settings → Developer settings → GitHub Apps →
   New GitHub App. Name it `gonokie-bot`, turn the webhook off, allow
   installation on this account only, and grant these repository permissions:

   | permission | access | used by |
   | --- | --- | --- |
   | Actions | read | tracker (CI runs) |
   | Contents | read and write | fork sync, review |
   | Workflows | read and write | fork sync (upstream workflow changes) |
   | Issues | read and write | dashboard, needs-you issues |
   | Pull requests | read and write | review |
   | Dependabot alerts | read | tracker |
   | Code scanning alerts | read | tracker |
   | Secret scanning alerts | read | tracker |

2. **Generate a private key** on the app's page, and **install the app** on
   all your repositories.
3. In this repository's settings, add the variable `GONOKIE_BOT_CLIENT_ID`
   (the app's client ID) and the secrets `GONOKIE_BOT_PRIVATE_KEY` (the key
   file's contents) and `ANTHROPIC_API_KEY`.
4. To have reviews appear as you rather than the app, set `post_as = "me"` and
   add a fine-grained token with pull request and issue write access as the
   `GONOKIE_TOKEN` secret.
5. To run the checks in another repository, copy
   [templates/bot.yml](templates/bot.yml) to its `.github/workflows/`, and
   [templates/zizmor.yml](templates/zizmor.yml) to its root. For deeper
   security analysis, also turn on CodeQL's default setup in that repository's
   Settings → Code security; its alerts appear on the dashboard.

## Running locally

Everything reads `GH_TOKEN`, and has a mode that writes nothing:

```console
GH_TOKEN=$(gh auth token) python3 scripts/tracker.py --dry-run
GH_TOKEN=$(gh auth token) python3 scripts/sync_forks.py --dry-run
GH_TOKEN=$(gh auth token) python3 scripts/review.py --list
python3 scripts/slop_check.py --base origin/main
python3 -m unittest discover -s tests -t .
```

# gonokiebot

A personal GitHub assistant for open-source contributors: it watches your
pull requests upstream, reviews pull requests on your own repositories with an
AI agent, answers questions, and keeps your forks in sync. It runs entirely on
GitHub Actions in a repository of your own and acts through a GitHub App you
create, so everything it does shows up as `<your-app>[bot]` (or as you, if you
choose). No server to run.

It is open source under the [MIT license](LICENSE): anyone can run their own
copy with their own config. This copy is [@gonokie](https://github.com/gonokie)'s;
to run yours, see [Make it yours](#make-it-yours).

| job | when | what it does |
| --- | --- | --- |
| [tracker](.github/workflows/tracker.yml) | every 15 min | Rewrites the pinned **dashboard** issue: your open pull requests upstream (CI, reviews, conflicts, replies waiting on you), your recent pushes with their CI results, CI failures and security alerts on your repositories, and decisions held for you. When CI fails on one of your pull requests, it says which failing checks also fail on the project's base branch (not your fault) and which pass there (likely yours), and names an unsigned CLA or missing DCO sign-off. A pull request that has gone quiet while waiting on maintainers gets a suggested nudge for you to post. Mentions you when something new needs you. If you have a profile README repository (`<you>/<you>`) with a workflow listening for a `refresh` dispatch, it pings that too. |
| [review](.github/workflows/review.yml) | every 15 min | Reviews open pull requests on your repositories with the configured AI agent, against [GUIDELINES.md](GUIDELINES.md). Posts the review itself when confident; otherwise opens a **needs you** issue with its draft. Also reviews contributions you stage in your forks, and ships them upstream once they pass. When someone is waiting on you in one of your upstream pull requests, it drafts a reply into a **reply** issue here for you to edit and post (projects with AI rules get the points to answer instead); it never comments upstream. |
| [ask](.github/workflows/ask.yml) | when you open or reply to an issue here | Answers your question with the AI. It sees the thread and your dashboard, and can read files, issues and pull requests on GitHub first. It only answers, and only answers you. |
| [fork sync](.github/workflows/fork-sync.yml) | daily | Brings your forks' default branches up to date with upstream. |
| [checks](.github/workflows/checks.yml) | on each pull request, in repositories that opt in | Lint, format, unit tests with coverage, the slop check, and security scans: zizmor (workflows), gitleaks (leaked secrets), osv-scanner (vulnerable dependencies). |

Everything about you lives in [config.toml](config.toml): whose activity to
track, which AI provider to use, how confident a review must be before the bot
acts, which projects to hold back, and token budgets.

## How it decides

The agent rates its confidence in every review. At or above
`act_threshold` in [config.toml](config.toml) the bot acts like you would;
below it, it asks you instead. It also always asks you before:

- approving a pull request someone else wrote, and
- reviewing a diff too large to read whole.

The bot only writes to your own repositories. Upstream projects are read for
the dashboard and never commented on: many projects do not accept AI-written
comments or pull requests, so replies there stay yours.

## Checking your contributions before they go upstream

Stage each contribution in your fork before it reaches the upstream project:

1. Push your branch to your fork (say `<you>/ruff`) and open a pull request
   **inside the fork**, from your branch into the fork's default branch. Fork
   sync keeps that branch level with upstream, so the diff is exactly your
   change. Write the title and description as you want them upstream.
2. Within 15 minutes the bot reviews it against GUIDELINES.md and the upstream
   project's own contributor notes (`AGENTS.md`, `CONTRIBUTING.md`, its pull
   request template), and runs the slop check on the diff and the description.
   It also checks the project's rules by pattern, the same way every time: a
   missing DCO sign-off or missing screenshots for a UI change block shipping;
   a missing linked issue or dropped template sections are flagged; and a
   project that restricts or asks about AI use waits for your `/ship`.
   The review is posted on the staging pull request, in your fork. Push fixes and
   it reviews again.
3. It ships when the review passes confidently, or when you comment `/ship` on
   the staging pull request. Shipping opens the upstream pull request as you,
   with your title and description unchanged, and closes the staging one with a
   link. Projects under `[ship] hold` in config.toml (for projects that want a
   maintainer's agreement before a pull request is opened) only ship on `/ship`. Only your own `/ship`
   counts.

Opening a pull request on someone else's repository as you needs a classic
personal access token with `public_repo` scope, saved as the
`SHIP_TOKEN` secret. Without it, the bot posts a link that opens the
upstream pull request page for you instead.

## Keeping token use down

[scripts/context.py](scripts/context.py) trims what each review sends. On a
typical pull request it cut the prompt by 82%, with the same findings:

- **The diff without noise.** Lockfiles, snapshots and generated code are named
  in a note instead of being sent.
- **Excerpts, not whole files.** Changed files are sent whole only when small;
  larger ones go as line-numbered excerpts around each change.
- **A short file list.** Top-level entries and the files beside each change,
  instead of every path in the repository.
- **Incremental re-reviews.** After a push, only the commits since the last
  review are sent, with that review's summary.
- **Caching.** A lookup round reuses the first round from the cache: Claude Code
  resumes its session, and the Claude API caches the opening of the request.

- **A code graph.** Each pull request's head commit is indexed with
  [gortex](https://github.com/zzet/gortex), so the agent can ask for one
  function's source (`source:Name`), its callers (`callers:Name`), its usages
  (`usages:Name`) or where it is defined (`symbol:Name`) instead of whole files.
  On the same pull request this cut the lookup round from about 24K tokens to
  about 9K. Indexing takes a minute or two on a large repository; set
  `enabled = false` under `[codegraph]` to turn it off.

The agent can look up anything left out. Limits live under `[budget]` in
config.toml, and every run's token use is printed in its log and job summary.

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

## Make it yours

### 1. Copy the repository

Press **Use this template → Create a new repository** at the top of
[this repository](https://github.com/gonokie/gonokiebot). Your copy starts with
fresh history and its own issues, which is where your dashboard will live.
(A fork works too, but scheduled workflows start switched off in a fork: open
its **Actions** tab and enable them.)

Then edit [config.toml](config.toml):

- `user`: your GitHub login.
- `[ship] hold`: upstream projects whose pull requests should wait for your
  `/ship`; start with `[]`.
- `[sonarcloud] project`: your SonarCloud project key, or empty if you don't
  use SonarCloud.
- `[agent]`: the AI provider and model (see [Switching the AI agent](#switching-the-ai-agent)).

[GUIDELINES.md](GUIDELINES.md) holds the review standards; change them to
yours.

### 2. Create the GitHub App

The quick way, from a clone of your copy with [gh](https://cli.github.com)
signed in:

```console
python3 scripts/create_app.py
```

It opens GitHub with the app's name and permissions filled in; press **Create
GitHub App**. The client ID and private key go straight into your repository's
`BOT_CLIENT_ID` variable and `BOT_PRIVATE_KEY` secret, and it prints the link to
install the app: choose **All repositories**. Then skip to step 5 for the
remaining secrets.

<details>
<summary>Or create it by hand</summary>

Go to <https://github.com/settings/apps/new> and fill in:

- **GitHub App name:** anything free, such as `<you>-bot` (names are global).
  This is the name the bot's comments appear under.
- **Homepage URL:** your copy of this repository
- **Webhook:** untick **Active**; the bot runs on a schedule and needs no webhook
- **Repository permissions:**

  | permission | access | used by |
  | --- | --- | --- |
  | Actions | read | tracker (CI runs) |
  | Checks | read | tracker (CI on your pushes) |
  | Contents | read and write | fork sync; reading files for reviews and answers |
  | Workflows | read and write | fork sync (upstream workflow changes) |
  | Issues | read and write | dashboard, needs-you issues, answers |
  | Pull requests | read and write | reviews |
  | Dependabot alerts | read | tracker |
  | Code scanning alerts | read | tracker |
  | Secret scanning alerts | read | tracker |

  Metadata: read is added automatically. Leave everything else at no access.
- **Where can this GitHub App be installed?** Only on this account

Then press **Create GitHub App**.

#### 3. Note the client ID and make a private key

On the app's settings page:

- Under **About**, copy the **Client ID** (it starts with `Iv`). Not the App ID.
- Under **Private keys**, press **Generate a private key**. A `.pem` file downloads.

#### 4. Install the app

In the app's left sidebar choose **Install App**, then **Install** next to your
account, and pick **All repositories** (so new repositories and forks are
covered too).

</details>

### 5. Add the variable and secrets

In your copy of the repository, open **Settings → Secrets and variables →
Actions**. The names below are what the workflows read; keep them as they are.

| name | tab | value |
| --- | --- | --- |
| `BOT_CLIENT_ID` | **Variables** → New repository variable | the client ID from step 3 (set for you by `create_app.py`) |
| `BOT_PRIVATE_KEY` | **Secrets** → New repository secret | set for you by `create_app.py`; by hand, the whole `.pem` file, from `-----BEGIN` to `-----END ... KEY-----` |
| `CLAUDE_CODE_OAUTH_TOKEN` | **Secrets** | for the default `claude-code` provider: run `claude setup-token` and paste the token it prints. Uses your Claude Pro or Max subscription, so no API credits are needed. |
| `ANTHROPIC_API_KEY`, `OPENAI_API_KEY` or `GEMINI_API_KEY` | **Secrets** (only for that provider) | an API key from the provider, billed per use |
| `SHIP_TOKEN` | **Secrets** (optional) | a classic token for shipping contributions, below |

Or from a terminal, which keeps the values out of your clipboard history
(replace `<you>/<repo>` with your copy):

```console
gh variable set BOT_CLIENT_ID -R <you>/<repo>
gh secret set BOT_PRIVATE_KEY -R <you>/<repo> < ~/Downloads/<app-name>.*.private-key.pem
gh secret set CLAUDE_CODE_OAUTH_TOKEN -R <you>/<repo>
```

Delete the downloaded `.pem` file afterwards; GitHub keeps only its public half,
and you can always generate a new key.

**SHIP_TOKEN** lets the bot open upstream pull requests as you. Create
it at <https://github.com/settings/tokens/new> (Tokens (classic)) with an
expiration such as 90 days and only the **public_repo** scope. Without it the
bot posts a link for you to open the pull request yourself.

### 6. Optional

- **Reviews as you:** set `post_as = "me"` in config.toml and add a fine-grained
  token with pull request and issue write access as the `POST_AS_ME_TOKEN` secret.
- **Checks in your other repositories:** copy [templates/bot.yml](templates/bot.yml)
  to their `.github/workflows/`, and [templates/zizmor.yml](templates/zizmor.yml)
  to their root. Point the `uses:` line in bot.yml, the `repository:` line in
  [checks.yml](.github/workflows/checks.yml) and the `"gonokie/*"` policy in
  zizmor.yml at your account and copy.
- **CodeQL:** turn on its default setup in each repository's Settings → Code
  security; its alerts appear on the dashboard.

To check it works, run the **tracker** workflow from the Actions tab: it opens
the dashboard issue in your repository. You can delete
`.github/workflows/schedule-canary.yml` from your copy; it only runs here.

## License

[MIT](LICENSE).

## Running locally

Everything reads `GH_TOKEN`, and has a mode that writes nothing:

```console
GH_TOKEN=$(gh auth token) python3 scripts/tracker.py --dry-run
GH_TOKEN=$(gh auth token) python3 scripts/sync_forks.py --dry-run
GH_TOKEN=$(gh auth token) python3 scripts/review.py --list
python3 scripts/slop_check.py --base origin/main
python3 -m unittest discover -s tests -t .
```

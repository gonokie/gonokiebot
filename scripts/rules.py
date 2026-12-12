"""Check a contribution against the upstream project's own rules before it ships.

The rules come from the project's contributor notes (CONTRIBUTING.md, its pull
request template) and a few telltale files, and are checked by pattern, not by
the AI, so a pass here means the same thing every time:

- DCO: every commit carries a Signed-off-by trailer.
- Screenshots: a change to UI files shows images in its description.
- Linked issue: the description refers to an issue.
- Template: the description keeps the pull request template's headings.
- AI policy: the project restricts or asks about AI use, so you decide whether
  it ships, not the bot.

Blockers stop a contribution from shipping; warnings are reported alongside.
"""

import re
from dataclasses import dataclass, field

DCO_HINT = re.compile(r"signed-off-by|developer certificate of origin|\bDCO\b|--signoff", re.IGNORECASE)
SCREENSHOT_HINT = re.compile(
    r"screenshots?\b|screen recording|before\W{1,3}(?:and\W{1,3})?after", re.IGNORECASE
)
ISSUE_HINT = re.compile(
    r"\b(?:fixes|closes|resolves)\s+#|\blink(?:ed)?\s+(?:to\s+)?(?:an?\s+|the\s+)?issue|related issues?",
    re.IGNORECASE,
)
# "AI" and "LLM" match only in capitals, so "ai" inside names and URLs does not count.
AI_HINT = re.compile(
    r"(?:\b(?-i:AI|LLMs?)\b|\b(?:ChatGPT|Copilot|Claude|generative)\b)[^.\n]{0,60}"
    r"\b(?:generat\w*|writ\w*|edit\w*|suggest\w*|assist\w*|tools?|disclos\w*|contribut\w*|polic\w*)\b",
    re.IGNORECASE,
)
NEGATION = re.compile(r"\b(?:no|not|don't|do not|never|without)[\s`'\"*]+(?:\w+[\s`'\"*]+)?$", re.IGNORECASE)
SIGN_OFF = re.compile(r"^Signed-off-by: .+ <[^>]+>\s*$", re.MULTILINE)
IMAGE = re.compile(
    r"!\[[^\]]*\]\(|<img\b|github\.com/user-attachments/|\.(?:png|jpe?g|gif|webp)\b", re.IGNORECASE
)
ISSUE_REF = re.compile(r"(?<![\w&])#\d+\b|github\.com/[\w.-]+/[\w.-]+/issues/\d+")
HEADING = re.compile(r"^#{1,6}\s+(.+?)\s*#*$", re.MULTILINE)
UI_SUFFIXES = (
    ".html",
    ".htm",
    ".css",
    ".scss",
    ".sass",
    ".less",
    ".vue",
    ".svelte",
    ".tsx",
    ".jsx",
    ".jinja",
    ".j2",
)
TEMPLATE = ".github/pull_request_template.md"
# AGENTS.md is written for AI agents, so it mentions AI without restricting it.
POLICY_FILES = ("CONTRIBUTING.md", ".github/CONTRIBUTING.md", TEMPLATE)


def mentions(pattern, text):
    """Whether text asks for what pattern names: a match right after "no", "never" and the like does not count."""
    return any(not NEGATION.search(text[max(0, m.start() - 30) : m.start()]) for m in pattern.finditer(text))


@dataclass
class Requirements:
    dco: bool = False
    screenshots: bool = False
    linked_issue: bool = False
    ai_policy: bool = False
    headings: list = field(default_factory=list)


@dataclass(frozen=True)
class Finding:
    level: str  # "blocker", "hold" or "warning"
    message: str


def requirements(notes, has_dco_config=False):
    """What a project asks of contributions, from its notes: {path: text}."""
    text = "\n".join(notes.values())
    policy = "\n".join(notes.get(path, "") for path in POLICY_FILES)
    template = notes.get(TEMPLATE, "")
    return Requirements(
        dco=has_dco_config or mentions(DCO_HINT, text),
        screenshots=mentions(SCREENSHOT_HINT, text),
        linked_issue=mentions(ISSUE_HINT, template),
        ai_policy=bool(AI_HINT.search(policy)),
        headings=[h for h in HEADING.findall(template) if h.strip()],
    )


def check(req, commits, paths, description):
    """Findings for a contribution: its commits' messages, changed paths and description."""
    findings = []
    unsigned = [c["sha"][:7] for c in commits if not SIGN_OFF.search(c["message"])]
    if req.dco and unsigned:
        findings.append(
            Finding(
                "blocker",
                f"the project requires a DCO sign-off; {len(unsigned)} commit(s) lack a Signed-off-by "
                f"line ({', '.join(unsigned[:5])}): amend with `git commit -s`",
            )
        )
    ui = [p for p in paths if p.lower().endswith(UI_SUFFIXES)]
    if req.screenshots and ui and not IMAGE.search(description):
        findings.append(
            Finding(
                "blocker",
                f"the project asks for screenshots of UI changes ({ui[0]}); add them to the description",
            )
        )
    if req.linked_issue and not ISSUE_REF.search(description):
        findings.append(
            Finding("warning", "the project's template asks for a linked issue; none is referenced")
        )
    lowered = description.lower()
    missing = [h for h in req.headings if h.lower() not in lowered]
    if missing:
        names = ", ".join(f'"{h}"' for h in missing[:4])
        findings.append(Finding("warning", f"the description drops the template's sections: {names}"))
    if req.ai_policy:
        findings.append(
            Finding(
                "hold",
                "the project restricts or asks about AI use; ship it yourself with /ship once it's yours",
            )
        )
    return findings


def summary(findings):
    """A block for the review body, or an empty string."""
    if not findings:
        return ""
    marks = {"blocker": "blocker", "hold": "held for you", "warning": "warning"}
    lines = [f"- **{marks[f.level]}:** {f.message}" for f in findings]
    return "\n\n**Upstream rules**\n\n" + "\n".join(lines)

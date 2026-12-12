"""Swappable AI agents: config.toml's [agent] table picks the provider and model.

Every adapter takes the same input (a system prompt, a user prompt and a JSON
schema) and returns the parsed JSON object the model produced, so the rest of
the bot never knows which provider answered. Each adapter uses its provider's
official SDK and imports it only when called; `python3 agents.py --requirement`
prints the hash-locked requirements file the configured provider needs (under
requirements/, regenerated from its .in file with `uv pip compile
--generate-hashes`), so a workflow installs just that one. API keys come from each SDK's usual environment variable:
ANTHROPIC_API_KEY, OPENAI_API_KEY or GEMINI_API_KEY.

The "claude-code" provider needs no API credits: it runs the Claude Code CLI
non-interactively, with every tool switched off, signed in with a Claude
Pro or Max subscription through CLAUDE_CODE_OAUTH_TOKEN (made with
`claude setup-token`). Its usage counts against that subscription's limits.
"""

import hashlib
import json
import os
import subprocess
import sys
import tempfile

from github import load_config

# Python packages each provider needs; claude-code needs the Claude Code CLI instead.
REQUIREMENTS = {
    "claude-code": "",
    "claude": "requirements/claude.txt",
    "openai": "requirements/openai.txt",
    "gemini": "requirements/gemini.txt",
}


class AgentError(Exception):
    """The agent gave no usable answer: it declined, ran out of room, or returned bad JSON."""


# Claude Code sessions by their opening prompt, so a follow-up resumes the session
# and Claude Code reuses the cached opening instead of sending it again.
SESSIONS = {}

# One entry per agent call in this process: provider and token counts, for the usage report.
USAGE = []


def record(provider, input_tokens=0, output_tokens=0, cached_tokens=0):
    USAGE.append(
        {
            "provider": provider,
            "input": input_tokens or 0,
            "output": output_tokens or 0,
            "cached": cached_tokens or 0,
        }
    )


def usage_report():
    """One line per call and a total, or "" when no agent was called."""
    if not USAGE:
        return ""
    lines = [
        f"call {n}: {u['provider']} {u['input']:,} in ({u['cached']:,} from cache), {u['output']:,} out"
        for n, u in enumerate(USAGE, start=1)
    ]
    total_in = sum(u["input"] for u in USAGE)
    total_cached = sum(u["cached"] for u in USAGE)
    total_out = sum(u["output"] for u in USAGE)
    lines.append(f"total: {total_in:,} tokens in ({total_cached:,} from cache), {total_out:,} out")
    return "\n".join(lines)


def complete_json(agent, system, prompt, schema):
    """Ask the configured agent for a JSON object matching schema.

    prompt is a string, or a list of strings sent as separate parts so that a
    follow-up which repeats the earlier parts can reuse them from the cache.
    """
    adapters = {"claude-code": _claude_code, "claude": _claude, "openai": _openai, "gemini": _gemini}
    provider = agent["provider"]
    if provider not in adapters:
        raise AgentError(f"unknown agent provider {provider!r}; expected one of {sorted(adapters)}")
    parts = [prompt] if isinstance(prompt, str) else list(prompt)
    text = adapters[provider](agent, system, parts, schema)
    try:
        return json.loads(text)
    except json.JSONDecodeError as error:
        raise AgentError(f"{provider} returned invalid JSON: {error}") from None


def _claude_code(agent, system, parts, schema):
    command = [
        "claude",
        "--print",
        "--system-prompt", system,
        "--tools", "",
        "--json-schema", json.dumps(schema),
        "--output-format", "json",
        "--model", agent["model"],
    ]  # fmt: skip
    if agent.get("effort"):
        command += ["--effort", agent["effort"]]
    opening = hashlib.sha256((agent["model"] + system + parts[0]).encode()).hexdigest()
    if len(parts) > 1 and opening in SESSIONS:
        command += ["--resume", SESSIONS[opening]]
        message = "\n\n".join(parts[1:])
    else:
        message = "\n\n".join(parts)
    # An API key would take precedence over the subscription token, so leave keys out.
    env = {k: v for k, v in os.environ.items() if k not in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN")}
    # Run outside the checkout so no project settings or instructions are picked up.
    try:
        completed = subprocess.run(
            command,
            check=False,
            input=message,
            capture_output=True,
            text=True,
            timeout=1800,
            cwd=tempfile.gettempdir(),
            env=env,
        )
    except (FileNotFoundError, subprocess.TimeoutExpired) as error:
        raise AgentError(f"claude-code did not run: {error}") from None
    try:
        output = json.loads(completed.stdout)
    except json.JSONDecodeError:
        raise AgentError(f"claude-code failed: {(completed.stderr or completed.stdout)[-300:]}") from None
    usage = output.get("usage") or {}
    record(
        "claude-code",
        usage.get("input_tokens", 0)
        + usage.get("cache_read_input_tokens", 0)
        + usage.get("cache_creation_input_tokens", 0),
        usage.get("output_tokens", 0),
        usage.get("cache_read_input_tokens", 0),
    )
    if len(parts) == 1 and output.get("session_id"):
        SESSIONS[opening] = output["session_id"]
    if output.get("is_error") or "structured_output" not in output:
        raise AgentError(f"claude-code gave no answer: {str(output.get('result'))[:300]}")
    return json.dumps(output["structured_output"])


def _claude(agent, system, parts, schema):
    import anthropic

    options = {}
    if agent.get("fallbacks"):
        # On a policy decline the API reruns the request on a fallback model.
        options = {"betas": ["server-side-fallback-2026-07-01"], "fallbacks": agent["fallbacks"]}
    client = anthropic.Anthropic()
    with client.beta.messages.stream(
        model=agent["model"],
        max_tokens=64000,
        system=system,
        messages=[{"role": "user", "content": [{"type": "text", "text": part} for part in parts]}],
        # Caches the request up to its last part; a lookup round that repeats the
        # earlier parts then reads them from the cache.
        cache_control={"type": "ephemeral"},
        output_config={
            "effort": agent.get("effort", "high"),
            "format": {"type": "json_schema", "schema": schema},
        },
        **options,
    ) as stream:
        message = stream.get_final_message()
    usage = message.usage
    cached = usage.cache_read_input_tokens or 0
    record(
        "claude",
        usage.input_tokens + cached + (usage.cache_creation_input_tokens or 0),
        usage.output_tokens,
        cached,
    )
    if message.stop_reason == "refusal":
        raise AgentError("claude declined to answer")
    if message.stop_reason == "max_tokens":
        raise AgentError("claude ran out of output tokens")
    return next(block.text for block in message.content if block.type == "text")


def _openai(agent, system, parts, schema):
    import openai

    client = openai.OpenAI()
    response = client.responses.create(
        model=agent["model"],
        instructions=system,
        input="\n\n".join(parts),
        text={"format": {"type": "json_schema", "name": "answer", "schema": schema, "strict": True}},
    )
    usage = response.usage
    details = getattr(usage, "input_tokens_details", None)
    record("openai", usage.input_tokens, usage.output_tokens, getattr(details, "cached_tokens", 0))
    return response.output_text


def _gemini(agent, system, parts, schema):
    from google import genai
    from google.genai import types

    client = genai.Client()
    response = client.models.generate_content(
        model=agent["model"],
        contents="\n\n".join(parts),
        config=types.GenerateContentConfig(
            system_instruction=system,
            response_mime_type="application/json",
            response_json_schema=schema,
        ),
    )
    usage = response.usage_metadata
    record(
        "gemini",
        usage.prompt_token_count,
        usage.candidates_token_count,
        getattr(usage, "cached_content_token_count", 0),
    )
    return response.text


def main():
    provider = load_config()["agent"]["provider"]
    if sys.argv[1:] == ["--requirement"]:
        print(REQUIREMENTS[provider])
        return 0
    if sys.argv[1:] == ["--provider"]:
        print(provider)
        return 0
    print("usage: agents.py --requirement | --provider", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())

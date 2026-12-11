"""Swappable AI agents: config.toml's [agent] table picks the provider and model.

Every adapter takes the same input (a system prompt, a user prompt and a JSON
schema) and returns the parsed JSON object the model produced, so the rest of
the bot never knows which provider answered. Each adapter uses its provider's
official SDK and imports it only when called; `python3 agents.py --requirement`
prints the package the configured provider needs, so a workflow installs just
that one. API keys come from each SDK's usual environment variable:
ANTHROPIC_API_KEY, OPENAI_API_KEY or GEMINI_API_KEY.

The "claude-code" provider needs no API credits: it runs the Claude Code CLI
non-interactively, with every tool switched off, signed in with a Claude
Pro or Max subscription through CLAUDE_CODE_OAUTH_TOKEN (made with
`claude setup-token`). Its usage counts against that subscription's limits.
"""

import json
import os
import subprocess
import sys
import tempfile

from github import load_config

# Python packages each provider needs; claude-code needs the Claude Code CLI instead.
REQUIREMENTS = {
    "claude-code": "",
    "claude": "anthropic",
    "openai": "openai",
    "gemini": "google-genai",
}


class AgentError(Exception):
    """The agent gave no usable answer: it declined, ran out of room, or returned bad JSON."""


def complete_json(agent, system, prompt, schema):
    """Ask the configured agent for a JSON object matching schema."""
    adapters = {"claude-code": _claude_code, "claude": _claude, "openai": _openai, "gemini": _gemini}
    provider = agent["provider"]
    if provider not in adapters:
        raise AgentError(f"unknown agent provider {provider!r}; expected one of {sorted(adapters)}")
    text = adapters[provider](agent, system, prompt, schema)
    try:
        return json.loads(text)
    except json.JSONDecodeError as error:
        raise AgentError(f"{provider} returned invalid JSON: {error}") from None


def _claude_code(agent, system, prompt, schema):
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
    # An API key would take precedence over the subscription token, so leave keys out.
    env = {k: v for k, v in os.environ.items() if k not in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN")}
    # Run outside the checkout so no project settings or instructions are picked up.
    try:
        completed = subprocess.run(
            command,
            check=False,
            input=prompt,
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
    if output.get("is_error") or "structured_output" not in output:
        raise AgentError(f"claude-code gave no answer: {str(output.get('result'))[:300]}")
    return json.dumps(output["structured_output"])


def _claude(agent, system, prompt, schema):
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
        messages=[{"role": "user", "content": prompt}],
        output_config={
            "effort": agent.get("effort", "high"),
            "format": {"type": "json_schema", "schema": schema},
        },
        **options,
    ) as stream:
        message = stream.get_final_message()
    if message.stop_reason == "refusal":
        raise AgentError("claude declined to answer")
    if message.stop_reason == "max_tokens":
        raise AgentError("claude ran out of output tokens")
    return next(block.text for block in message.content if block.type == "text")


def _openai(agent, system, prompt, schema):
    import openai

    client = openai.OpenAI()
    response = client.responses.create(
        model=agent["model"],
        instructions=system,
        input=prompt,
        text={"format": {"type": "json_schema", "name": "answer", "schema": schema, "strict": True}},
    )
    return response.output_text


def _gemini(agent, system, prompt, schema):
    from google import genai
    from google.genai import types

    client = genai.Client()
    response = client.models.generate_content(
        model=agent["model"],
        contents=prompt,
        config=types.GenerateContentConfig(
            system_instruction=system,
            response_mime_type="application/json",
            response_json_schema=schema,
        ),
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

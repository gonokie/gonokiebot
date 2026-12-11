"""Swappable AI agents: config.toml's [agent] table picks the provider and model.

Every adapter takes the same input (a system prompt, a user prompt and a JSON
schema) and returns the parsed JSON object the model produced, so the rest of
the bot never knows which provider answered. Each adapter uses its provider's
official SDK and imports it only when called; `python3 agents.py --requirement`
prints the package the configured provider needs, so a workflow installs just
that one. API keys come from each SDK's usual environment variable:
ANTHROPIC_API_KEY, OPENAI_API_KEY or GEMINI_API_KEY.
"""

import json
import sys

from github import load_config

REQUIREMENTS = {
    "claude": "anthropic",
    "openai": "openai",
    "gemini": "google-genai",
}


class AgentError(Exception):
    """The agent gave no usable answer: it declined, ran out of room, or returned bad JSON."""


def complete_json(agent, system, prompt, schema):
    """Ask the configured agent for a JSON object matching schema."""
    adapters = {"claude": _claude, "openai": _openai, "gemini": _gemini}
    provider = agent["provider"]
    if provider not in adapters:
        raise AgentError(f"unknown agent provider {provider!r}; expected one of {sorted(adapters)}")
    text = adapters[provider](agent, system, prompt, schema)
    try:
        return json.loads(text)
    except json.JSONDecodeError as error:
        raise AgentError(f"{provider} returned invalid JSON: {error}") from None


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
    if sys.argv[1:] == ["--requirement"]:
        print(REQUIREMENTS[load_config()["agent"]["provider"]])
        return 0
    print("usage: agents.py --requirement", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())

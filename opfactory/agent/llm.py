"""The one place the factory calls Claude.

Every agent task is a code-controlled step, not an open-ended loop:
  ask for a structured answer (Pydantic schema) -> validate it in code -> if invalid, send the
  problems back in the same conversation and ask again (bounded) -> otherwise fail with a message.

Answers are cached by their inputs, so re-running the pipeline on unchanged inputs is free and gives
identical output (idempotency). Everything sent is passed through secrets.redact first.
"""
from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import TypeVar

from pydantic import BaseModel

from .. import WORKSPACE
from ..secrets import get_setting, redact

T = TypeVar("T", bound=BaseModel)
Validator = Callable[[T], list[str]]  # returns problems; empty means valid

DEFAULT_MODEL = "claude-opus-5-5"
FALLBACK_BETA = "server-side-fallback-2026-07-01"
MAX_TOKENS = 64000  # streamed, so a large limit doesn't risk HTTP timeouts


class AgentError(Exception):
    """The agent couldn't produce a valid answer. The message is shown to the user."""


@dataclass
class Usage:
    calls: int = 0
    cached: int = 0
    input_tokens: int = 0
    output_tokens: int = 0

    def add(self, other: Usage) -> None:
        for f in ("calls", "cached", "input_tokens", "output_tokens"):
            setattr(self, f, getattr(self, f) + getattr(other, f))

    def summary(self) -> str:
        reused = f" ({self.cached} reused from cache)" if self.cached else ""
        return (f"{self.calls + self.cached} answer(s){reused}, "
                f"{self.input_tokens:,} input / {self.output_tokens:,} output tokens")


@dataclass
class Attempt:
    """One round trip, kept for the run log (problems found, if any)."""
    problems: list[str] = field(default_factory=list)
    from_cache: bool = False


class LLM:
    """Thin wrapper over the Anthropic SDK: structured output, refusal fallback, cache."""

    def __init__(self, model: str = DEFAULT_MODEL, client=None, cache_dir: Path | None = None):
        self.model = model
        self._client = client
        self.cache_dir = cache_dir if cache_dir is not None else WORKSPACE / "agent-cache"

    @property
    def client(self):
        if self._client is None:
            import anthropic
            key = get_setting("ANTHROPIC_API_KEY")
            if not key:
                raise AgentError("ANTHROPIC_API_KEY is not set (environment or .env); run with --no-agent instead.")
            self._client = anthropic.Anthropic(api_key=key)
        return self._client

    # --- the raw call (overridden by the fake in tests) ------------------------------------

    def call(self, system: str, messages: list[dict], schema: type[T], effort: str) -> tuple[T, list, Usage]:
        """One structured request. Returns (parsed answer, assistant content to replay, usage)."""
        import anthropic

        try:
            with self.client.beta.messages.stream(
                model=self.model,
                max_tokens=MAX_TOKENS,
                system=system,
                messages=messages,
                output_format=schema,
                output_config={"effort": effort},
                # If the model declines, the API re-runs the request on a fallback model in the same call.
                betas=[FALLBACK_BETA],
                fallbacks="default",
            ) as stream:
                message = stream.get_final_message()
        except anthropic.APIStatusError as exc:
            raise AgentError(f"Claude API error {exc.status_code}: {exc.message}") from exc
        except anthropic.APIConnectionError as exc:
            raise AgentError("Couldn't reach the Claude API (network).") from exc

        if message.stop_reason == "refusal":
            raise AgentError("The model declined this request.")
        if message.stop_reason == "max_tokens":
            raise AgentError("The model's answer was cut off (max_tokens).")
        parsed = message.parsed_output
        if parsed is None:
            raise AgentError("The model's answer didn't match the expected structure.")
        usage = Usage(calls=1, input_tokens=message.usage.input_tokens, output_tokens=message.usage.output_tokens)
        return parsed, message.content, usage

    # --- the validated, cached task ------------------------------------------------------

    def run(self, task: str, system: str, prompt: str, schema: type[T], validate: Validator,
            effort: str = "high", max_attempts: int = 3) -> tuple[T, Usage, list[Attempt]]:
        system, prompt = redact(system), redact(prompt)
        key = self._key(task, system, prompt, schema)
        usage, attempts = Usage(), []

        cached = self._load(key, schema)
        if cached is not None and not validate(cached):
            usage.cached += 1
            return cached, usage, [Attempt(from_cache=True)]

        messages: list[dict] = [{"role": "user", "content": prompt}]
        for n in range(1, max_attempts + 1):
            answer, content, used = self.call(system, messages, schema, effort)
            usage.add(used)
            problems = validate(answer)
            attempts.append(Attempt(problems=problems))
            if not problems:
                self._save(key, answer)
                return answer, usage, attempts
            if n < max_attempts:
                # Same conversation: replay the assistant turn unchanged, then the problems.
                messages += [{"role": "assistant", "content": content},
                             {"role": "user", "content": redact(
                                 "Your answer failed validation:\n- " + "\n- ".join(problems)
                                 + "\nFix these problems and answer again in the same format.")}]
        raise AgentError(f"{task}: no valid answer after {max_attempts} attempts. Last problems: "
                         + "; ".join(attempts[-1].problems))

    def _key(self, task: str, system: str, prompt: str, schema: type[BaseModel]) -> str:
        blob = json.dumps([self.model, task, system, prompt, schema.model_json_schema()], sort_keys=True)
        return f"{task}-{hashlib.sha256(blob.encode()).hexdigest()[:24]}"

    def _load(self, key: str, schema: type[T]) -> T | None:
        path = self.cache_dir / f"{key}.json"
        if not path.exists():
            return None
        try:
            return schema.model_validate_json(path.read_text())
        except ValueError:
            return None

    def _save(self, key: str, answer: BaseModel) -> None:
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        (self.cache_dir / f"{key}.json").write_text(redact(answer.model_dump_json(indent=2)))

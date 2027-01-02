"""Calls to Claude, with what each one used. None as an answer means: use the rules instead."""

import json
import logging
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any, TypeVar

import anthropic
from pydantic import BaseModel, ValidationError

log = logging.getLogger(__name__)
Answer = TypeVar("Answer", bound=BaseModel)

# US dollars per million tokens (input, output), from Anthropic's price list in December 2026.
PRICES = {
    "claude-opus-5-6": (4.0, 20.0), "claude-opus-5-5": (4.0, 20.0), "claude-opus-5": (5.0, 25.0),
    "claude-opus-4-8": (5.0, 25.0), "claude-sonnet-5-6": (2.0, 10.0),
    "claude-sonnet-5": (2.0, 10.0),
}
# If a safety check declines the request, another model answers it.
FALLBACK: dict[str, Any] = {"betas": ["server-side-fallback-2026-07-01"], "fallbacks": "default"}


@dataclass
class Usage:
    """What one job used. The cost is an estimate: tokens times list price."""

    model: str = ""
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0
    seconds: float = 0
    calls: int = 0
    tool_calls: int = 0
    tool_errors: int = 0
    error: str = ""

    def add(self, response: Any, asked_model: str) -> None:
        self.model = response.model or asked_model
        used = response.usage
        self.input_tokens += used.input_tokens
        self.output_tokens += used.output_tokens
        # An unknown model is priced like the one we asked for, or else like the dearest known.
        price = PRICES.get(self.model) or PRICES.get(asked_model) or max(PRICES.values())
        self.cost_usd += (used.input_tokens * price[0] + used.output_tokens * price[1]) / 1e6

    def fail(self, why: str) -> None:
        self.error = why
        log.warning("Claude: %s; using rules", why)


@contextmanager
def watched(usage: Usage) -> Iterator[None]:
    """Time the work, and turn every way a call can fail into usage.error."""
    started = time.monotonic()
    try:
        yield
    except anthropic.RateLimitError:
        usage.fail("rate limit reached")
    except anthropic.APIStatusError as error:
        low = "credit balance" in str(error).lower()
        usage.fail("the API account has no credit" if low else f"HTTP {error.status_code}")
    except anthropic.APIConnectionError:
        usage.fail("could not be reached")
    except (ValidationError, json.JSONDecodeError):
        usage.fail("answer did not match the schema")
    finally:
        usage.seconds += time.monotonic() - started


def ask(
    client: anthropic.Anthropic, model: str, system: str, data: dict[str, Any],
    answer_type: type[Answer], usage: Usage,
) -> Answer | None:
    """One structured question."""
    with watched(usage):
        usage.calls += 1
        response = client.beta.messages.parse(
            model=model,
            max_tokens=16000,
            system=system,
            messages=[{"role": "user", "content": json.dumps(data, ensure_ascii=False)}],
            output_config={"effort": "low"},
            output_format=answer_type,
            **FALLBACK,
        )
        usage.add(response, model)
        if response.stop_reason == "end_turn" and response.parsed_output:
            return response.parsed_output
        usage.fail(f"stopped with {response.stop_reason}")
    return None

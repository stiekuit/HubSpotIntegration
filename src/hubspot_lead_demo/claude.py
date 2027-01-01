"""One structured question to Claude. None means: use the rules instead."""

import json
import logging
from typing import Any, TypeVar

import anthropic
from pydantic import BaseModel, ValidationError

log = logging.getLogger(__name__)
Answer = TypeVar("Answer", bound=BaseModel)


def ask(
    client: anthropic.Anthropic, model: str, system: str, data: dict[str, Any],
    answer_type: type[Answer],
) -> Answer | None:
    try:
        response = client.beta.messages.parse(
            model=model,
            max_tokens=16000,
            system=system,
            messages=[{"role": "user", "content": json.dumps(data, ensure_ascii=False)}],
            output_config={"effort": "low"},
            output_format=answer_type,
            # If a safety check declines the request, another model answers it.
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
        )
    except anthropic.RateLimitError:
        log.warning("Claude rate limit reached; using rules")
    except anthropic.APIStatusError as error:
        log.warning("Claude returned HTTP %s; using rules", error.status_code)
    except anthropic.APIConnectionError:
        log.warning("Claude could not be reached; using rules")
    except (ValidationError, json.JSONDecodeError):
        log.warning("Claude's answer did not match the schema; using rules")
    else:
        if response.stop_reason == "end_turn" and response.parsed_output:
            return response.parsed_output
        log.warning("Claude stopped with %s; using rules", response.stop_reason)
    return None

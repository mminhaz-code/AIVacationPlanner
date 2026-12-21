"""Helpers for extracting and validating JSON from noisy free-model responses."""

from __future__ import annotations

import json
import re
from typing import TypeVar

from pydantic import BaseModel, ValidationError

T = TypeVar("T", bound=BaseModel)

_FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)\s*```", re.DOTALL | re.IGNORECASE)


def extract_json_text(raw: str) -> str:
    """Strip markdown fences and extract the outermost JSON object or array."""
    text = raw.strip()
    fence_match = _FENCE_RE.search(text)
    if fence_match:
        text = fence_match.group(1).strip()

    # Fast path if already valid JSON
    try:
        json.loads(text)
        return text
    except json.JSONDecodeError:
        pass

    # Locate outermost { ... } or [ ... ]
    first_obj = text.find("{")
    first_arr = text.find("[")
    starts = [idx for idx in (first_obj, first_arr) if idx != -1]
    if not starts:
        return text

    start = min(starts)
    open_ch = text[start]
    close_ch = "}" if open_ch == "{" else "]"
    end = text.rfind(close_ch)
    if end > start:
        return text[start : end + 1]
    return text


def parse_pydantic_response(raw: str, model_cls: type[T]) -> T:
    """Extract JSON and validate against a Pydantic model."""
    cleaned = extract_json_text(raw)
    return model_cls.model_validate_json(cleaned)


def build_repair_prompt(raw_output: str, error: ValidationError | json.JSONDecodeError) -> str:
    """Create a concise 1-turn repair instruction with exact validation feedback."""
    return (
        "Your previous response failed JSON/schema validation.\n"
        f"Validation error:\n{error}\n\n"
        f"Previous response (truncated):\n{raw_output[:1500]}\n\n"
        "Return ONLY valid JSON matching the required schema with no markdown fences or commentary."
    )

"""Helpers for extracting and validating JSON from noisy free-model responses."""

from __future__ import annotations

import json
import re
from typing import Any, TypeVar

from pydantic import BaseModel, ValidationError

T = TypeVar("T", bound=BaseModel)

_FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)\s*```", re.DOTALL | re.IGNORECASE)
_THINK_RE = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)


def _is_json_schema(obj: Any) -> bool:
    return isinstance(obj, dict) and "$defs" in obj and "properties" in obj


def _try_parse_json(text: str, expect_object: bool) -> Any | None:
    """Parse JSON allowing unescaped control chars/newlines inside Markdown strings."""
    for strict in (True, False):
        try:
            parsed = json.loads(text, strict=strict)
            if expect_object and not isinstance(parsed, dict):
                return None
            return parsed
        except json.JSONDecodeError:
            continue
    return None


def extract_json_text(raw: str, *, expect_object: bool = True) -> str:
    """Strip reasoning tags/markdown fences and extract the best valid JSON object (or array)."""
    text = _THINK_RE.sub("", raw).strip()

    # 1. Check fenced blocks (prefer last non-schema match)
    fence_matches = _FENCE_RE.findall(text)
    if fence_matches:
        for candidate in reversed(fence_matches):
            cand = candidate.strip()
            parsed = _try_parse_json(cand, expect_object=expect_object)
            if parsed is not None and not _is_json_schema(parsed):
                return json.dumps(parsed)
        text = fence_matches[-1].strip()

    # 2. Fast path if entire text is valid JSON (including strict=False for raw newlines)
    parsed = _try_parse_json(text, expect_object=expect_object)
    if parsed is not None and not _is_json_schema(parsed):
        return json.dumps(parsed)

    # 3. Try outermost { ... } slice directly with strict=False (handles literal newlines in Markdown fields)
    first_obj = text.find("{")
    last_obj = text.rfind("}")
    if first_obj != -1 and last_obj > first_obj:
        outer = text[first_obj : last_obj + 1]
        parsed = _try_parse_json(outer, expect_object=expect_object)
        if parsed is not None and not _is_json_schema(parsed):
            return json.dumps(parsed)

    # 4. Scan for valid JSON objects via raw_decode (never grab an inner list when expecting an object)
    decoder = json.JSONDecoder(strict=False)
    valid_spans: list[tuple[Any, bool]] = []
    idx = 0
    n = len(text)
    target_starts = "{" if expect_object else "{["
    while idx < n:
        ch = text[idx]
        if ch in target_starts:
            try:
                obj, end_idx = decoder.raw_decode(text, idx)
                if not expect_object or isinstance(obj, dict):
                    valid_spans.append((obj, _is_json_schema(obj)))
                idx = end_idx
                continue
            except json.JSONDecodeError:
                pass
        idx += 1

    for obj, is_schema in reversed(valid_spans):
        if not is_schema:
            return json.dumps(obj)
    if valid_spans:
        return json.dumps(valid_spans[-1][0])

    # 5. Last resort: return outermost slice so Pydantic/JSON error reports the real issue
    if first_obj != -1 and last_obj > first_obj:
        return text[first_obj : last_obj + 1]
    return text


def parse_pydantic_response(raw: str, model_cls: type[T]) -> T:
    """Extract JSON object and validate against a Pydantic model."""
    cleaned = extract_json_text(raw, expect_object=True)
    return model_cls.model_validate_json(cleaned)


def build_repair_prompt(raw_output: str, error: ValidationError | json.JSONDecodeError) -> str:
    """Create a concise 1-turn repair instruction with exact validation feedback."""
    return (
        "Your previous response failed JSON/schema validation.\n"
        f"Validation error:\n{error}\n\n"
        f"Previous response (truncated):\n{raw_output[:1500]}\n\n"
        "Return ONLY a single valid JSON object matching the required keys "
        "(escape newlines inside strings as \\n; do NOT return a JSON Schema or a bare array)."
    )

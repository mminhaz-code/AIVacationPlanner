"""Unit tests for the 3-tier budget-guarded OpenRouter gateway."""

from __future__ import annotations

import json
import httpx
import respx
from pydantic import BaseModel

from vacation_planner.config import LLMSettings
from vacation_planner.llm.router import OpenRouterGateway
from vacation_planner.storage.sqlite_store import SQLiteStore


class SampleOutput(BaseModel):
    answer: str
    score: int


MOCK_CATALOG = {
    "data": [
        {
            "id": "paid/fast-model",
            "context_length": 128000,
            "pricing": {"prompt": "0.00001", "completion": "0.00002"},
        },
        {
            "id": "user/primary:free",
            "context_length": 65536,
            "pricing": {"prompt": "0", "completion": "0"},
        },
        {
            "id": "qwen/qwen-2.5-72b:free",
            "context_length": 32768,
            "pricing": {"prompt": "0", "completion": "0"},
        },
        {
            "id": "tiny/small-ctx:free",
            "context_length": 4096,
            "pricing": {"prompt": "0", "completion": "0"},
        },
    ]
}


@respx.mock
def test_tier1_paid_budget_cap_falls_back_to_tier2_free() -> None:
    store = SQLiteStore(":memory:")
    settings = LLMSettings(
        paid_model="paid/fast-model",
        max_budget_usd=0.10,
        primary_free_model="user/primary:free",
        enable_dynamic_free_fallback=True,
    )
    gw = OpenRouterGateway(
        settings=settings,
        store=store,
        api_key="test-key",
        disable_rate_limit_sleep=True,
    )

    respx.get("https://openrouter.ai/api/v1/models").mock(
        return_value=httpx.Response(200, json=MOCK_CATALOG)
    )

    seen_models: list[str] = []

    def chat_handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        model = body["model"]
        seen_models.append(model)
        cost = 0.08 if model == "paid/fast-model" else 0.0
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": '{"answer": "ok", "score": 9}'}}],
                "usage": {"prompt_tokens": 500, "completion_tokens": 100, "cost": cost},
            },
        )

    respx.post("https://openrouter.ai/api/v1/chat/completions").mock(side_effect=chat_handler)

    # Call 1: Under $0.10 budget -> uses Tier 1 paid model ($0.08 spent)
    out1 = gw.complete_structured(
        task_name="t1",
        system_prompt="sys",
        user_prompt="prompt 1",
        response_model=SampleOutput,
        max_tokens=500,
    )
    assert out1.score == 9
    assert seen_models == ["paid/fast-model"]
    assert abs(store.get_total_spend_usd() - 0.08) < 1e-6

    # Call 2: Spent $0.08 + est (~$0.05 for 2500 max_tokens) > $0.10 cap -> falls back to Tier 2 free!
    out2 = gw.complete_structured(
        task_name="t2",
        system_prompt="sys",
        user_prompt="prompt 2",
        response_model=SampleOutput,
        max_tokens=2500,
    )
    assert out2.answer == "ok"
    assert seen_models == ["paid/fast-model", "user/primary:free"]


@respx.mock
def test_tier2_429_triggers_cooldown_and_tier3_dynamic_free() -> None:
    store = SQLiteStore(":memory:")
    settings = LLMSettings(
        paid_model=None,
        max_budget_usd=0.0,
        primary_free_model="user/primary:free",
        enable_dynamic_free_fallback=True,
        dynamic_free_min_context=16384,
    )
    gw = OpenRouterGateway(
        settings=settings,
        store=store,
        api_key="test-key",
        disable_rate_limit_sleep=True,
    )

    respx.get("https://openrouter.ai/api/v1/models").mock(
        return_value=httpx.Response(200, json=MOCK_CATALOG)
    )

    called_models: list[str] = []

    def chat_handler(request: httpx.Request) -> httpx.Response:
        model = json.loads(request.content)["model"]
        called_models.append(model)
        if model == "user/primary:free":
            return httpx.Response(429, json={"error": "rate_limited"})
        return httpx.Response(
            200,
            json={
                "choices": [{"message": {"content": '```json\n{"answer": "dyn", "score": 8}\n```'}}],
                "usage": {"prompt_tokens": 100, "completion_tokens": 50},
            },
        )

    respx.post("https://openrouter.ai/api/v1/chat/completions").mock(side_effect=chat_handler)

    res = gw.complete_structured(
        task_name="t_dyn",
        system_prompt="sys",
        user_prompt="hello",
        response_model=SampleOutput,
    )
    assert res.answer == "dyn"
    assert called_models == ["user/primary:free", "qwen/qwen-2.5-72b:free"]
    assert store.is_model_in_cooldown("user/primary:free") is True

    # Identical call hits SQLite llm_cache with zero additional HTTP calls
    res_cached = gw.complete_structured(
        task_name="t_dyn",
        system_prompt="sys",
        user_prompt="hello",
        response_model=SampleOutput,
    )
    assert res_cached.answer == "dyn"
    assert len(called_models) == 2


@respx.mock
def test_schema_repair_recovers_malformed_json() -> None:
    store = SQLiteStore(":memory:")
    settings = LLMSettings(
        primary_free_model="user/primary:free",
        enable_dynamic_free_fallback=False,
        max_repair_attempts=1,
    )
    gw = OpenRouterGateway(
        settings=settings,
        store=store,
        api_key="test-key",
        disable_rate_limit_sleep=True,
    )

    attempt = {"n": 0}

    def chat_handler(request: httpx.Request) -> httpx.Response:
        attempt["n"] += 1
        if attempt["n"] == 1:
            return httpx.Response(
                200,
                json={"choices": [{"message": {"content": '{"answer": "missing_score"}'}}]},
            )
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": '{"answer": "repaired", "score": 7}'}}]},
        )

    respx.post("https://openrouter.ai/api/v1/chat/completions").mock(side_effect=chat_handler)

    res = gw.complete_structured(
        task_name="t_repair",
        system_prompt="sys",
        user_prompt="needs repair",
        response_model=SampleOutput,
    )
    assert res.answer == "repaired"
    assert res.score == 7
    assert attempt["n"] == 2


@respx.mock
def test_schema_error_does_not_fallback_to_tier3() -> None:
    import pytest
    from vacation_planner.llm.router import LLMError

    store = SQLiteStore(":memory:")
    settings = LLMSettings(
        primary_free_model="user/primary:free",
        enable_dynamic_free_fallback=True,
        max_repair_attempts=1,
    )
    gw = OpenRouterGateway(
        settings=settings,
        store=store,
        api_key="test-key",
        disable_rate_limit_sleep=True,
    )

    respx.get("https://openrouter.ai/api/v1/models").mock(
        return_value=httpx.Response(200, json=MOCK_CATALOG)
    )

    called_models: list[str] = []

    def chat_handler(request: httpx.Request) -> httpx.Response:
        model = json.loads(request.content)["model"]
        called_models.append(model)
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": '{"bad_field": true}'}}]},
        )

    respx.post("https://openrouter.ai/api/v1/chat/completions").mock(side_effect=chat_handler)

    with pytest.raises(LLMError, match="not falling back to any-free"):
        gw.complete_structured(
            task_name="t_no_fallback",
            system_prompt="sys",
            user_prompt="bad json",
            response_model=SampleOutput,
        )

    # Should only have called the designated primary free model (initial + 1 repair), never Tier 3
    assert called_models == ["user/primary:free", "user/primary:free"]


def test_extract_json_handles_raw_newlines_and_ignores_inner_lists() -> None:
    from vacation_planner.llm.json_repair import parse_pydantic_response
    from vacation_planner.agents.intent_curator import _CuratedIntentLLMOutput

    # Simulates an LLM writing literal unescaped newlines inside a Markdown string field
    noisy_raw = (
        '{\n'
        '  "paraphrased_intent_markdown": "# Trip Intent\n- Bothell to Arches\n- Stay in Moab",\n'
        '  "conditional_rules": [],\n'
        '  "anchor_activities": [],\n'
        '  "avoid_places": [],\n'
        '  "city_basecamp_hints": ["Moab, UT (covers Arches & Canyonlands)", "Estes Park, CO (covers Rocky Mountain NP)"],\n'
        '  "ambiguities_and_questions": ["Confirm dates?"]\n'
        '}'
    )
    parsed = parse_pydantic_response(noisy_raw, _CuratedIntentLLMOutput)
    assert "Bothell to Arches" in parsed.paraphrased_intent_markdown
    assert len(parsed.city_basecamp_hints) == 2

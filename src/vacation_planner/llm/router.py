"""3-tier OpenRouter LLM gateway with budget enforcement, rate limiting, and dynamic free fallback."""

from __future__ import annotations

import hashlib
import json
import logging
import threading
import time
from typing import Any, TypeVar

import httpx
from pydantic import BaseModel, ValidationError

from vacation_planner.config import LLMSettings
from vacation_planner.llm.json_repair import build_repair_prompt, parse_pydantic_response
from vacation_planner.storage.sqlite_store import SQLiteStore

logger = logging.getLogger(__name__)
T = TypeVar("T", bound=BaseModel)


class LLMError(RuntimeError):
    """Raised when all candidate models fail to produce a valid structured output."""


class BudgetExhaustedError(LLMError):
    """Raised only if budget enforcement blocks an explicit paid-only call."""


class TokenBucketRateLimiter:
    """Simple thread-safe token bucket to stay below OpenRouter RPM limits."""

    def __init__(self, max_rpm: int) -> None:
        self.min_interval = 60.0 / max(1, max_rpm)
        self._lock = threading.Lock()
        self._last_call = 0.0

    def acquire(self) -> None:
        with self._lock:
            now = time.monotonic()
            wait = self.min_interval - (now - self._last_call)
            if wait > 0:
                time.sleep(wait)
            self._last_call = time.monotonic()


class OpenRouterGateway:
    """
    3-Tier OpenRouter Router:
      Tier 1: Optional user-configured paid_model while cumulative spend <= max_budget_usd.
      Tier 2: User-configured primary_free_model.
      Tier 3: Dynamic discovery of any available zero-cost model via GET /api/v1/models.
    """

    MODELS_CATALOG_TTL = 6 * 3600  # 6 hours

    def __init__(
        self,
        settings: LLMSettings,
        store: SQLiteStore,
        api_key: str,
        base_url: str = "https://openrouter.ai/api/v1",
        http_client: httpx.Client | None = None,
        disable_rate_limit_sleep: bool = False,
    ) -> None:
        self.settings = settings
        self.store = store
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")
        self._http = http_client or httpx.Client(timeout=settings.timeout_seconds)
        self._rate_limiter = (
            None if disable_rate_limit_sleep else TokenBucketRateLimiter(settings.max_rpm)
        )

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
            "X-Title": "AI Vacation Planner",
        }

    # ------------------------------------------------------------------
    # OpenRouter Model Catalog (cached)
    # ------------------------------------------------------------------
    def fetch_model_catalog(self) -> list[dict[str, Any]]:
        cached = self.store.get_api_cache("openrouter_models", {"v": 1})
        if isinstance(cached, list):
            return cached

        resp = self._http.get(f"{self.base_url}/models", headers=self._headers())
        resp.raise_for_status()
        payload = resp.json()
        models = payload.get("data", []) if isinstance(payload, dict) else []
        self.store.set_api_cache(
            "openrouter_models", {"v": 1}, models, ttl_seconds=self.MODELS_CATALOG_TTL
        )
        return models

    def _get_model_pricing(self, model_id: str, catalog: list[dict[str, Any]]) -> tuple[float, float]:
        """Returns (prompt_usd_per_token, completion_usd_per_token)."""
        for m in catalog:
            if m.get("id") == model_id:
                pricing = m.get("pricing") or {}
                try:
                    return float(pricing.get("prompt", 0.0)), float(pricing.get("completion", 0.0))
                except (TypeError, ValueError):
                    return 0.0, 0.0
        return 0.0, 0.0

    @staticmethod
    def _is_free_model(model_entry: dict[str, Any]) -> bool:
        model_id = str(model_entry.get("id", ""))
        pricing = model_entry.get("pricing") or {}
        try:
            p_in = float(pricing.get("prompt", 1.0))
            p_out = float(pricing.get("completion", 1.0))
        except (TypeError, ValueError):
            return model_id.endswith(":free")
        return (p_in == 0.0 and p_out == 0.0) or model_id.endswith(":free")

    _NON_TEXT_MODEL_KEYWORDS = (
        "embed",
        "rerank",
        "lyria",
        "audio",
        "music",
        "tts",
        "whisper",
        "image",
        "flux",
        "dall-e",
        "video",
        "moderation",
        "guard",
    )

    def _discover_dynamic_free_models(
        self, catalog: list[dict[str, Any]], exclude: set[str]
    ) -> list[str]:
        candidates: list[tuple[int, int, str]] = []
        families = [f.lower() for f in self.settings.dynamic_free_preferred_families]

        for entry in catalog:
            mid = str(entry.get("id", ""))
            if not mid or mid in exclude or self.store.is_model_in_cooldown(mid):
                continue
            if not self._is_free_model(entry):
                continue
            lower_id = mid.lower()
            if any(kw in lower_id for kw in self._NON_TEXT_MODEL_KEYWORDS):
                continue
            arch = entry.get("architecture") or {}
            out_mods = arch.get("output_modalities")
            if isinstance(out_mods, list) and out_mods and "text" not in out_mods:
                continue
            ctx = int(entry.get("context_length") or 0)
            if ctx < self.settings.dynamic_free_min_context:
                continue

            fam_rank = len(families)
            for idx, fam in enumerate(families):
                if fam in lower_id:
                    fam_rank = idx
                    break
            candidates.append((fam_rank, -ctx, mid))

        candidates.sort()
        return [mid for _, _, mid in candidates[:8]]

    def resolve_candidate_models(
        self, *, est_prompt_tokens: int, max_tokens: int
    ) -> list[tuple[str, str]]:
        """
        Build ordered list of (model_id, tier_label) honoring:
          1. Paid model (if configured AND within max_budget_usd)
          2. User's primary_free_model
          3. Dynamically discovered available free models
        """
        queue: list[tuple[str, str]] = []
        seen: set[str] = set()
        catalog: list[dict[str, Any]] | None = None

        def get_catalog() -> list[dict[str, Any]]:
            nonlocal catalog
            if catalog is None:
                try:
                    catalog = self.fetch_model_catalog()
                except Exception as exc:
                    logger.warning("Failed to fetch OpenRouter model catalog: %s", exc)
                    catalog = []
            return catalog

        # Tier 1: Optional paid model with strict cumulative budget cap
        if self.settings.paid_model and self.settings.max_budget_usd > 0.0:
            paid_id = self.settings.paid_model
            if not self.store.is_model_in_cooldown(paid_id):
                spent = self.store.get_total_spend_usd()
                p_in, p_out = self._get_model_pricing(paid_id, get_catalog())
                est_cost = (est_prompt_tokens * p_in) + (max_tokens * p_out)
                if spent + est_cost <= self.settings.max_budget_usd:
                    queue.append((paid_id, "tier1_paid"))
                    seen.add(paid_id)
                else:
                    logger.info(
                        "Paid budget cap reached (spent=$%.4f, est=$%.4f, cap=$%.4f); falling back to free model.",
                        spent,
                        est_cost,
                        self.settings.max_budget_usd,
                    )

        # Tier 2: User-selected primary free model
        primary_free = self.settings.primary_free_model
        if (
            primary_free
            and primary_free not in seen
            and not self.store.is_model_in_cooldown(primary_free)
        ):
            queue.append((primary_free, "tier2_user_free"))
            seen.add(primary_free)

        # Tier 3: Dynamic any-available free model fallback
        if self.settings.enable_dynamic_free_fallback:
            for dyn_id in self._discover_dynamic_free_models(get_catalog(), exclude=seen):
                queue.append((dyn_id, "tier3_dynamic_free"))
                seen.add(dyn_id)
            if "openrouter/free" not in seen and not self.store.is_model_in_cooldown("openrouter/free"):
                queue.append(("openrouter/free", "tier3_dynamic_free"))
                seen.add("openrouter/free")

        return queue

    # ------------------------------------------------------------------
    # Structured Completion Entry Point
    # ------------------------------------------------------------------
    @staticmethod
    def _extract_message_text(payload: dict[str, Any]) -> str:
        """Extract assistant content from OpenRouter response (never fall back to raw reasoning prose)."""
        choices = payload.get("choices") or []
        if not choices:
            return ""
        msg = choices[0].get("message") or {}
        content = msg.get("content")
        return content if isinstance(content, str) else ""

    @staticmethod
    def _log_response_meta(model_id: str, payload: dict[str, Any]) -> None:
        choices = payload.get("choices") or []
        if not choices:
            logger.warning("API META model=%s | choices=0", model_id)
            return
        ch0 = choices[0]
        msg = ch0.get("message") or {}
        content = msg.get("content") or ""
        reasoning = msg.get("reasoning") or msg.get("reasoning_content") or ""
        logger.info(
            "API META model=%s | finish_reason=%s | content_len=%d | reasoning_len=%d",
            model_id,
            ch0.get("finish_reason"),
            len(content) if isinstance(content, str) else 0,
            len(reasoning) if isinstance(reasoning, str) else 0,
        )

    def _call_chat_completion(
        self,
        *,
        model_id: str,
        messages: list[dict[str, str]],
        max_tokens: int,
        temperature: float,
        use_json_mode: bool = True,
    ) -> dict[str, Any]:
        if self._rate_limiter is not None:
            self._rate_limiter.acquire()

        body: dict[str, Any] = {
            "model": model_id,
            "messages": messages,
            "max_tokens": max_tokens,
            "temperature": temperature,
        }
        if self.settings.reasoning_effort:
            body["reasoning"] = {"effort": self.settings.reasoning_effort}
        if use_json_mode:
            body["response_format"] = {"type": "json_object"}

        t0 = time.monotonic()
        logger.info(
            "API POST %s/chat/completions | model=%s | max_tokens=%d | effort=%s | json_mode=%s",
            self.base_url,
            model_id,
            max_tokens,
            self.settings.reasoning_effort,
            use_json_mode,
        )
        resp = self._http.post(
            f"{self.base_url}/chat/completions",
            headers=self._headers(),
            json=body,
        )
        elapsed_ms = int((time.monotonic() - t0) * 1000)
        logger.info(
            "API RESP %s/chat/completions | model=%s | status=%d | elapsed_ms=%d",
            self.base_url,
            model_id,
            resp.status_code,
            elapsed_ms,
        )
        if resp.status_code == 400 and (use_json_mode or "reasoning" in body):
            logger.warning(
                "Model %s returned HTTP 400 with json_mode/reasoning; retrying with minimal body",
                model_id,
            )
            body.pop("response_format", None)
            body.pop("reasoning", None)
            resp = self._http.post(
                f"{self.base_url}/chat/completions",
                headers=self._headers(),
                json=body,
            )
            logger.info("API RETRY RESP model=%s | status=%d", model_id, resp.status_code)
        resp.raise_for_status()
        payload = resp.json()
        self._log_response_meta(model_id, payload)

        if not self._extract_message_text(payload).strip():
            retry_cap = max(max_tokens * 2, 16384)
            logger.warning(
                "Model %s returned empty content; retrying without response_format with max_tokens=%d and reasoning.effort=low",
                model_id,
                retry_cap,
            )
            body.pop("response_format", None)
            body["max_tokens"] = retry_cap
            if "reasoning" in body:
                body["reasoning"] = {"effort": "low"}
            retry_resp = self._http.post(
                f"{self.base_url}/chat/completions",
                headers=self._headers(),
                json=body,
            )
            retry_resp.raise_for_status()
            payload = retry_resp.json()
            self._log_response_meta(model_id, payload)

        return payload

    def _compute_cost(
        self, model_id: str, tier: str, payload: dict[str, Any]
    ) -> tuple[int, int, float]:
        usage = payload.get("usage") or {}
        prompt_tokens = int(usage.get("prompt_tokens") or 0)
        completion_tokens = int(usage.get("completion_tokens") or 0)

        if tier != "tier1_paid":
            return prompt_tokens, completion_tokens, 0.0

        if "cost" in usage and usage["cost"] is not None:
            try:
                return prompt_tokens, completion_tokens, float(usage["cost"])
            except (TypeError, ValueError):
                pass

        try:
            catalog = self.fetch_model_catalog()
            p_in, p_out = self._get_model_pricing(model_id, catalog)
            return prompt_tokens, completion_tokens, (prompt_tokens * p_in) + (completion_tokens * p_out)
        except Exception:
            return prompt_tokens, completion_tokens, 0.0

    def complete_structured(
        self,
        *,
        task_name: str,
        system_prompt: str,
        user_prompt: str,
        response_model: type[T],
        trip_id: str | None = None,
        max_tokens: int | None = None,
        temperature: float = 0.2,
    ) -> T:
        """Execute a cached, schema-validated structured LLM call across the 3-tier router."""
        effective_max_tokens = (
            max_tokens if max_tokens is not None else self.settings.max_output_tokens
        )
        schema_str = json.dumps(response_model.model_json_schema(), sort_keys=True)
        prompt_hash = hashlib.sha256(
            f"{task_name}|{schema_str}|{system_prompt}|{user_prompt}".encode("utf-8")
        ).hexdigest()

        cached = self.store.get_llm_cache(prompt_hash)
        if cached is not None:
            _, cached_json = cached
            return response_model.model_validate_json(cached_json)

        if not self.api_key:
            raise LLMError(
                "OPENROUTER_API_KEY is not set. Sign in with Google at OpenRouter "
                "and place your key in .env."
            )

        est_prompt_tokens = max(100, (len(system_prompt) + len(user_prompt)) // 4)
        candidates = self.resolve_candidate_models(
            est_prompt_tokens=est_prompt_tokens, max_tokens=effective_max_tokens
        )
        if not candidates:
            raise LLMError(
                "No available OpenRouter models (all configured/free models are in cooldown or unavailable)."
            )

        errors: list[str] = []
        for model_id, tier in candidates:
            messages = [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ]
            call_max_tokens = (
                max(effective_max_tokens, self.settings.max_output_tokens)
                if tier != "tier1_paid"
                else effective_max_tokens
            )
            try:
                payload = self._call_chat_completion(
                    model_id=model_id,
                    messages=messages,
                    max_tokens=call_max_tokens,
                    temperature=temperature,
                )
            except httpx.HTTPStatusError as exc:
                status = exc.response.status_code
                # Fallback ONLY when the model is unavailable, rate-limited, or quota/budget maxed out
                if status in (402, 404, 429, 502, 503, 504):
                    reason = f"http_{status}"
                    self.store.set_model_cooldown(model_id, self.settings.cooldown_seconds, reason)
                    self.store.record_llm_usage(
                        task_name=task_name,
                        model_id=model_id,
                        tier=tier,
                        status="rate_limited" if status == 429 else reason,
                        trip_id=trip_id,
                    )
                    errors.append(f"{model_id} ({tier}): HTTP {status}")
                    continue
                self.store.record_llm_usage(
                    task_name=task_name,
                    model_id=model_id,
                    tier=tier,
                    status=f"error_{status}",
                    trip_id=trip_id,
                )
                raise LLMError(
                    f"{model_id} ({tier}) returned HTTP {status} (not a quota/availability error; not falling back): "
                    f"{exc.response.text[:300]}"
                ) from exc
            except (httpx.TimeoutException, httpx.ConnectError) as exc:
                errors.append(f"{model_id} ({tier}): unavailable ({exc})")
                continue
            except httpx.HTTPError as exc:
                raise LLMError(f"{model_id} ({tier}) HTTP error: {exc}") from exc

            p_tok, c_tok, cost = self._compute_cost(model_id, tier, payload)
            self.store.record_llm_usage(
                task_name=task_name,
                model_id=model_id,
                tier=tier,
                prompt_tokens=p_tok,
                completion_tokens=c_tok,
                actual_cost_usd=cost,
                status="success",
                trip_id=trip_id,
            )

            raw_content = self._extract_message_text(payload)

            try:
                parsed = parse_pydantic_response(raw_content, response_model)
                self.store.set_llm_cache(prompt_hash, model_id, parsed.model_dump_json())
                return parsed
            except (ValidationError, json.JSONDecodeError) as parse_err:
                logger.error(
                    "LLM parse error | task=%s | model=%s | error=%s\nRAW RESPONSE:\n%s",
                    task_name,
                    model_id,
                    parse_err,
                    raw_content[:4000],
                )
                if self.settings.max_repair_attempts > 0 and raw_content.strip():
                    repair_messages = messages + [
                        {"role": "assistant", "content": raw_content},
                        {"role": "user", "content": build_repair_prompt(raw_content, parse_err)},
                    ]
                    try:
                        repair_payload = self._call_chat_completion(
                            model_id=model_id,
                            messages=repair_messages,
                            max_tokens=max(call_max_tokens, 8192),
                            temperature=0.0,
                            use_json_mode=False,
                        )
                        rp_tok, rc_tok, rcost = self._compute_cost(model_id, tier, repair_payload)
                        self.store.record_llm_usage(
                            task_name=f"{task_name}_repair",
                            model_id=model_id,
                            tier=tier,
                            prompt_tokens=rp_tok,
                            completion_tokens=rc_tok,
                            actual_cost_usd=rcost,
                            status="success",
                            trip_id=trip_id,
                        )
                        repaired_raw = self._extract_message_text(repair_payload)
                        parsed = parse_pydantic_response(repaired_raw, response_model)
                        self.store.set_llm_cache(prompt_hash, model_id, parsed.model_dump_json())
                        return parsed
                    except httpx.HTTPStatusError as repair_http_exc:
                        r_status = repair_http_exc.response.status_code
                        if r_status in (402, 404, 429, 502, 503, 504):
                            self.store.set_model_cooldown(model_id, self.settings.cooldown_seconds, f"http_{r_status}")
                            errors.append(f"{model_id} ({tier}) repair HTTP {r_status}")
                            continue
                        raise LLMError(
                            f"{model_id} ({tier}) repair HTTP {r_status}: {repair_http_exc.response.text[:300]}"
                        ) from repair_http_exc
                    except Exception as repair_exc:
                        raise LLMError(
                            f"{model_id} ({tier}) failed JSON/schema validation after repair (not falling back to any-free): {repair_exc}"
                        ) from repair_exc
                raise LLMError(
                    f"{model_id} ({tier}) failed JSON/schema validation (not falling back to any-free): {parse_err}"
                ) from parse_err

        raise LLMError("All OpenRouter candidate models failed (unavailable/rate-limited): " + "; ".join(errors))

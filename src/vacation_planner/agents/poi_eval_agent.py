"""Step 3: Batched POIEvaluatorAgent with rich rubric explanations, pass-fee zeroing, and override preservation."""

from __future__ import annotations

import json
from pathlib import Path

from pydantic import BaseModel, Field

from vacation_planner.llm.router import OpenRouterGateway
from vacation_planner.models.intent import TripIntent
from vacation_planner.models.poi import EvaluatedPOI, RawPOI

PROMPT_PATH = Path(__file__).resolve().parent.parent / "llm" / "prompts" / "poi_evaluator.md"

NOVELTY_MAP = {
    "bucket_list": 1.25,
    "high": 1.10,
    "standard": 1.00,
}


class _SinglePOIEval(BaseModel):
    poi_id: str = Field(description="Exact poi_id string copied verbatim from the input POI.")
    wow_score: float = Field(
        ge=1.0,
        le=10.0,
        description="Sightseeing wow factor (1.0-10.0): 9-10 iconic bucket-list, 7.5-8.9 standout park/landmark, 6-7.4 solid stop, 4-5.9 minor, <4 skip.",
    )
    wow_rationale: str = Field(
        default="",
        description="One concise sentence explaining why this POI earned its wow_score for a family road trip.",
    )
    recommended_duration_hrs: float = Field(
        ge=0.5,
        le=16.0,
        description="Realistic family sightseeing time on-site in hours (0.5-12.0), excluding highway driving.",
    )
    best_time_of_day: str = Field(
        default="any",
        description="Best time to visit: 'morning' (hot desert or afternoon-storm mountain parks), 'afternoon', or 'any'.",
    )
    novelty_tag: str = Field(
        default="standard",
        description="Uniqueness tier: 'bucket_list', 'high', or 'standard'.",
    )
    estimated_entry_fee_usd: float = Field(
        default=0.0,
        ge=0.0,
        description="Standard vehicle or family-of-4 list entry fee in USD before pass discounts (0.0 if free).",
    )
    requires_advance_ticket: bool = Field(
        default=False,
        description="True if summer timed-entry permits or advance reservations are typically required.",
    )
    weather_advisory: str = Field(
        default="",
        description="Actionable weather guidance comparing the historical sub-windows (e.g., heat or thunderstorm timing).",
    )


class _BatchPOIEvalResponse(BaseModel):
    evaluations: list[_SinglePOIEval] = Field(
        default_factory=list,
        description="One evaluation object per input POI, in the same order.",
    )


def compute_effective_fee(
    *,
    list_fee: float,
    category: str,
    state_code: str | None,
    covered_by_nps_pass: bool,
    intent: TripIntent,
) -> float:
    """Zero out entry fees already covered by passes_held (America the Beautiful or state passes)."""
    if covered_by_nps_pass and intent.passes_held.america_the_beautiful:
        return 0.0
    if (
        category == "state_park"
        and state_code
        and state_code.upper() in {s.upper() for s in intent.passes_held.state_park_passes}
    ):
        return 0.0
    return round(max(0.0, list_fee), 2)


class POIEvaluatorAgent:
    """Evaluates POIs in batches of 10-15 per LLM call to respect OpenRouter free-tier quotas."""

    def __init__(self, gateway: OpenRouterGateway, batch_size: int = 12) -> None:
        self.gateway = gateway
        self.batch_size = max(1, batch_size)

    def _summarize_weather_for_prompt(self, poi: RawPOI) -> dict[str, str]:
        if not poi.weather_profile or not poi.weather_profile.windows:
            return {}
        return {
            lbl: (
                f"high={st.avg_high_f}F, low={st.avg_low_f}F, "
                f"rain={int(st.pct_rainy_days*100)}%, "
                f"storms={int(st.pct_thunderstorm_days*100)}%, "
                f"suitability={st.suitability_score}"
            )
            for lbl, st in poi.weather_profile.windows.items()
        }

    def build_user_prompt(self, batch: list[RawPOI], intent: TripIntent) -> str:
        """Build a clear, self-contained evaluation prompt explaining the wow rubric and schema."""
        batch_payload = [
            {
                "poi_id": p.poi_id,
                "name": p.name,
                "category": p.category,
                "state_code": p.state_code,
                "is_mandatory": p.is_mandatory,
                "is_preferred": p.is_preferred,
                "description": p.description[:250],
                "opening_hours": p.opening_hours,
                "list_entry_fee_usd": p.list_entry_fee_usd,
                "weather_by_window": self._summarize_weather_for_prompt(p),
            }
            for p in batch
        ]
        activities_summary = [
            f"{a.anchor_name}: {a.activity_name}"
            + (f" (~{a.est_duration_hrs}h)" if a.est_duration_hrs else "")
            for a in intent.anchor_activities
        ]
        gp = intent.group_profile
        mobility_note = (
            f"max_hike_difficulty={gp.max_hike_difficulty or 'unspecified'}, "
            f"max_elevation_gain_ft={gp.max_elevation_gain_ft if gp.max_elevation_gain_ft is not None else 'unspecified'}"
        )
        return (
            "Evaluate EVERY POI below for a budget-conscious extended family road trip.\n"
            f"- Traveler interests: {intent.interests}\n"
            f"- Group mobility/hike limits (penalize strenuous-only stops or shorten to viewpoints if capped): {mobility_note}\n"
            f"- Specific anchor activities/hikes requested (ensure estimated_visit_hours covers these!): {activities_summary}\n"
            f"- Traveler soft hints (factor these into wow_score and duration): {intent.unparsed_hints}\n"
            "- Score wow_score on 1.0-10.0: 9-10 = iconic bucket-list park/wonder, "
            "7.5-8.9 = standout state park/monument/museum, 6-7.4 = good scenic/cultural stop, <6 = minor.\n"
            "- Give realistic family sightseeing durations (e.g., major National Park 5-8h, State Park 2-4h, museum 2-3h).\n"
            "- Use weather_by_window to recommend best_time_of_day and write a concise weather_advisory.\n\n"
            f"REQUIRED JSON SCHEMA:\n{json.dumps(_BatchPOIEvalResponse.model_json_schema(), indent=2)}\n\n"
            f"POIS TO EVALUATE:\n{json.dumps(batch_payload, indent=2)}"
        )

    def evaluate_all(
        self,
        raw_pois: list[RawPOI],
        intent: TripIntent,
        existing_evaluated: list[EvaluatedPOI] | None = None,
    ) -> list[EvaluatedPOI]:
        """Batch-score all POIs and merge any existing human user_override entries."""
        system_prompt = PROMPT_PATH.read_text(encoding="utf-8")
        existing_overrides = {
            p.poi_id: p.user_override
            for p in (existing_evaluated or [])
            if p.user_override is not None
        }

        eval_by_id: dict[str, _SinglePOIEval] = {}
        for batch_idx in range(0, len(raw_pois), self.batch_size):
            batch = raw_pois[batch_idx : batch_idx + self.batch_size]
            user_prompt = self.build_user_prompt(batch, intent)

            resp = self.gateway.complete_structured(
                task_name=f"poi_eval_batch_{batch_idx // self.batch_size + 1}",
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                response_model=_BatchPOIEvalResponse,
                trip_id=intent.trip_id,
                max_tokens=3000,
            )
            for ev in resp.evaluations:
                eval_by_id[ev.poi_id] = ev

        results: list[EvaluatedPOI] = []
        for raw in raw_pois:
            ev = eval_by_id.get(raw.poi_id)
            if ev is not None:
                wow = ev.wow_score
                rationale = ev.wow_rationale
                dur = ev.recommended_duration_hrs
                best_tod = ev.best_time_of_day
                novelty_tag = ev.novelty_tag
                list_fee = (
                    raw.list_entry_fee_usd
                    if raw.list_entry_fee_usd is not None
                    else ev.estimated_entry_fee_usd
                )
                req_ticket = raw.requires_advance_ticket or ev.requires_advance_ticket
                wx_adv = ev.weather_advisory
            else:
                wow = min(10.0, max(5.0, raw.popularity_hint or 7.0))
                rationale = "Baseline score from curated/popularity metadata."
                dur = 4.0 if raw.category == "national_park" else 2.0
                best_tod = "morning" if raw.category in {"national_park", "state_park"} else "any"
                novelty_tag = "bucket_list" if raw.category == "national_park" else "standard"
                list_fee = raw.list_entry_fee_usd or 0.0
                req_ticket = raw.requires_advance_ticket
                wx_adv = ""

            if not wx_adv and raw.weather_profile and raw.weather_profile.best_window_label:
                best_w = raw.weather_profile.windows.get(raw.weather_profile.best_window_label)
                if best_w:
                    wx_adv = best_w.advisory

            eff_fee = compute_effective_fee(
                list_fee=list_fee,
                category=raw.category,
                state_code=raw.state_code,
                covered_by_nps_pass=raw.covered_by_nps_pass,
                intent=intent,
            )

            results.append(
                EvaluatedPOI(
                    poi_id=raw.poi_id,
                    name=raw.name,
                    category=raw.category,
                    geo=raw.geo,
                    state_code=raw.state_code,
                    source=raw.source,
                    is_mandatory=raw.is_mandatory,
                    is_preferred=raw.is_preferred,
                    priority_boost=raw.priority_boost,
                    wow_score=round(wow, 2),
                    wow_rationale=rationale,
                    recommended_duration_hrs=round(dur, 2),
                    best_time_of_day=best_tod,
                    novelty_tag=novelty_tag,
                    novelty_multiplier=NOVELTY_MAP.get(novelty_tag, 1.0),
                    opening_hours=raw.opening_hours,
                    list_entry_fee_usd=round(list_fee, 2),
                    effective_fee_usd=eff_fee,
                    covered_by_nps_pass=raw.covered_by_nps_pass,
                    requires_advance_ticket=req_ticket,
                    ticket_url=raw.ticket_url,
                    weather_profile=raw.weather_profile,
                    weather_advisory=wx_adv,
                    user_override=existing_overrides.get(raw.poi_id),
                )
            )

        return results

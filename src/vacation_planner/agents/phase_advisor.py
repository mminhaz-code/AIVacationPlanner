"""End-of-Phase LLM Advisor generating summarized guidance for human refinement."""

from __future__ import annotations

import json
import logging
from pathlib import Path

from pydantic import BaseModel, Field

from vacation_planner.llm.router import OpenRouterGateway
from vacation_planner.models.advice import PhaseAdvice
from vacation_planner.models.intent import TripIntent
from vacation_planner.models.path import FeasiblePath
from vacation_planner.models.poi import EvaluatedPOI

logger = logging.getLogger(__name__)
PROMPT_PATH = Path(__file__).resolve().parent.parent / "llm" / "prompts" / "phase_advisor.md"


class _PhaseAdviceLLMOutput(BaseModel):
    headline: str = Field(description="1-sentence executive takeaway summarizing this phase.")
    key_tradeoffs: list[str] = Field(
        default_factory=list,
        description="2-4 concrete observations comparing top paths, weather windows, driving load, or basecamps.",
    )
    intent_improvement_tips: list[str] = Field(
        default_factory=list,
        description="2-4 actionable suggestions to improve the intent for a second run.",
    )
    practical_travel_warnings: list[str] = Field(
        default_factory=list,
        description="Real-world travel warnings (timed-entry permits, heat, afternoon storms, crowds).",
    )
    recommended_next_step: str = Field(
        default="",
        description="Recommended next command or human review action.",
    )


class PhaseAdvisorAgent:
    """Generates summarized, actionable human advice at the end of each phase."""

    def __init__(self, gateway: OpenRouterGateway | None = None) -> None:
        self.gateway = gateway

    def _fallback_phase1_advice(
        self,
        intent: TripIntent,
        feasible_paths: list[FeasiblePath],
        evaluated_pois: list[EvaluatedPOI],
    ) -> PhaseAdvice:
        selected = [p for p in feasible_paths if p.selected_for_phase2]
        top = selected[0] if selected else (feasible_paths[0] if feasible_paths else None)
        headline = (
            f"Top path '{top.name}' packs {top.total_days} days (best window: {top.best_weather_window}, reward {top.best_reward:.1f})."
            if top
            else "No feasible paths fit the current max_days and driving constraints."
        )
        tradeoffs = [
            f"#{p.rank} {p.name}: {p.total_days}d, {p.total_drive_hours:.1f}h drive, "
            f"{p.total_visit_hours:.1f}h visit, best window `{p.best_weather_window}`."
            for p in selected
        ]
        tips: list[str] = []
        if top and top.is_underfilled:
            tips.extend(top.refinement_suggestions)
        else:
            tips.append(
                f"Review POI wow scores in `trips/{intent.trip_id}/03_evaluated_pois.json` and run `vplan rescore --trip-id {intent.trip_id}`."
            )
        warnings = [
            f"{p.name} requires advance timed-entry/tickets."
            for p in evaluated_pois
            if p.requires_advance_ticket
        ]
        return PhaseAdvice(
            phase_name="phase1_paths",
            trip_id=intent.trip_id,
            headline=headline,
            key_tradeoffs=tradeoffs,
            intent_improvement_tips=tips,
            practical_travel_warnings=warnings,
            recommended_next_step=f"vplan rescore --trip-id {intent.trip_id} --top-k 3",
        )

    def advise_phase1(
        self,
        *,
        intent: TripIntent,
        feasible_paths: list[FeasiblePath],
        evaluated_pois: list[EvaluatedPOI],
        allow_llm: bool = True,
    ) -> PhaseAdvice:
        """Produce summarized human advice at the end of Phase 1 (LLM-backed with offline fallback)."""
        if not allow_llm or self.gateway is None or not self.gateway.api_key:
            return self._fallback_phase1_advice(intent, feasible_paths, evaluated_pois)

        selected = [p for p in feasible_paths if p.selected_for_phase2][:5]
        findings_payload = {
            "trip_id": intent.trip_id,
            "iteration_round": intent.iteration_round,
            "preferred_days": intent.date_window.preferred_days,
            "max_days": intent.date_window.max_days,
            "max_poi_to_hotel_drive_minutes": intent.driving_limits.max_poi_to_hotel_drive_minutes,
            "unparsed_hints": intent.unparsed_hints,
            "anchor_activities": [a.model_dump() for a in intent.anchor_activities],
            "top_paths": [
                {
                    "rank": p.rank,
                    "name": p.name,
                    "total_days": p.total_days,
                    "drive_hours": p.total_drive_hours,
                    "visit_hours": p.total_visit_hours,
                    "best_weather_window": p.best_weather_window,
                    "reward_by_window": p.reward_by_window,
                    "is_underfilled": p.is_underfilled,
                    "basecamp_hubs": sorted({d.basecamp_hub for d in p.days if d.basecamp_hub}),
                }
                for p in selected
            ],
            "advance_ticket_pois": [
                {"name": p.name, "weather_advisory": p.weather_advisory}
                for p in evaluated_pois
                if p.requires_advance_ticket
            ],
        }

        system_prompt = PROMPT_PATH.read_text(encoding="utf-8")
        user_prompt = (
            "Generate concise end-of-Phase-1 advice for the traveler based on these findings.\n"
            f"REQUIRED JSON SCHEMA:\n{json.dumps(_PhaseAdviceLLMOutput.model_json_schema(), indent=2)}\n\n"
            f"PHASE 1 FINDINGS:\n{json.dumps(findings_payload, indent=2)}"
        )

        try:
            out = self.gateway.complete_structured(
                task_name=f"phase1_advice_r{intent.iteration_round}",
                system_prompt=system_prompt,
                user_prompt=user_prompt,
                response_model=_PhaseAdviceLLMOutput,
                trip_id=intent.trip_id,
                max_tokens=1200,
            )
            return PhaseAdvice(
                phase_name="phase1_paths",
                trip_id=intent.trip_id,
                headline=out.headline,
                key_tradeoffs=out.key_tradeoffs,
                intent_improvement_tips=out.intent_improvement_tips,
                practical_travel_warnings=out.practical_travel_warnings,
                recommended_next_step=out.recommended_next_step,
            )
        except Exception as exc:
            logger.warning("PhaseAdvisorAgent LLM call failed (%s); using deterministic fallback.", exc)
            return self._fallback_phase1_advice(intent, feasible_paths, evaluated_pois)

"""Step 1: Hybrid IntentParserAgent preserving raw text, passes, soft preferences, and hints."""

from __future__ import annotations

from datetime import date
from pathlib import Path

from pydantic import BaseModel, Field

from vacation_planner.llm.router import OpenRouterGateway
from vacation_planner.models.intent import (
    DateWindow,
    DietaryPreferences,
    DrivingLimits,
    LodgingPreferences,
    PassesHeld,
    PlaceTarget,
    TripIntent,
    build_weather_sub_windows,
)
from vacation_planner.tools.geocoding import NominatimGeocoder
from vacation_planner.tools.nps import NPSClient

PROMPT_PATH = Path(__file__).resolve().parent.parent / "llm" / "prompts" / "intent_parser.md"


class _ParsedIntentLLMOutput(BaseModel):
    """Schema returned by the LLM before deterministic geocoding and sub-window enrichment."""

    origin_name: str
    start_earliest: date
    end_latest: date
    preferred_days: int = 9
    max_days: int = 11
    target_weekend_days: int = 4
    mandatory_anchors: list[PlaceTarget] = Field(default_factory=list)
    preferred_places: list[PlaceTarget] = Field(default_factory=list)
    avoid_places: list[str] = Field(default_factory=list)
    passes_held: PassesHeld = Field(default_factory=PassesHeld)
    interests: list[str] = Field(
        default_factory=lambda: [
            "national_park",
            "state_park",
            "natural_wonder",
            "museum",
            "architecture",
        ]
    )
    driving_limits: DrivingLimits = Field(default_factory=DrivingLimits)
    dietary: DietaryPreferences = Field(default_factory=DietaryPreferences)
    lodging_preferences: LodgingPreferences = Field(default_factory=LodgingPreferences)
    unparsed_hints: list[str] = Field(default_factory=list)
    parser_assumptions: list[str] = Field(default_factory=list)


class IntentParserAgent:
    """Parses free-form user vacation intent into a validated, geocoded TripIntent."""

    def __init__(
        self,
        gateway: OpenRouterGateway,
        geocoder: NominatimGeocoder,
        nps_client: NPSClient,
    ) -> None:
        self.gateway = gateway
        self.geocoder = geocoder
        self.nps_client = nps_client

    def _resolve_geo(self, target: PlaceTarget) -> PlaceTarget:
        if target.geo is not None:
            return target
        curated = self.nps_client.find_curated_by_name(target.name)
        if curated is not None:
            target.geo = curated.geo
            target.state_code = target.state_code or curated.state_code
            target.category = target.category or curated.category
            return target
        geo_res = self.geocoder.geocode(target.name)
        if geo_res is not None:
            target.geo, st = geo_res
            target.state_code = target.state_code or st
        return target

    def parse(self, trip_id: str, raw_intent_text: str) -> TripIntent:
        system_prompt = PROMPT_PATH.read_text(encoding="utf-8")
        user_prompt = (
            f"Parse the following family road-trip intent into JSON matching this schema:\n"
            f"{_ParsedIntentLLMOutput.model_json_schema()}\n\n"
            f"USER INTENT TEXT:\n{raw_intent_text}"
        )

        parsed = self.gateway.complete_structured(
            task_name="intent_parse",
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            response_model=_ParsedIntentLLMOutput,
            trip_id=trip_id,
            max_tokens=2000,
        )

        date_window = DateWindow(
            start_earliest=parsed.start_earliest,
            end_latest=parsed.end_latest,
            preferred_days=parsed.preferred_days,
            max_days=parsed.max_days,
            target_weekend_days=parsed.target_weekend_days,
        )

        origin = self._resolve_geo(PlaceTarget(name=parsed.origin_name, category="origin"))
        mandatory = [self._resolve_geo(p) for p in parsed.mandatory_anchors]
        preferred = []
        for p in parsed.preferred_places:
            if p.priority_boost <= 1.0:
                p.priority_boost = 1.25
            preferred.append(self._resolve_geo(p))

        return TripIntent(
            trip_id=trip_id,
            raw_intent_text=raw_intent_text,
            origin=origin,
            date_window=date_window,
            weather_sub_windows=build_weather_sub_windows(date_window),
            mandatory_anchors=mandatory,
            preferred_places=preferred,
            avoid_places=parsed.avoid_places,
            passes_held=parsed.passes_held,
            interests=parsed.interests,
            driving_limits=parsed.driving_limits,
            dietary=parsed.dietary,
            lodging_preferences=parsed.lodging_preferences,
            unparsed_hints=parsed.unparsed_hints,
            parser_assumptions=parsed.parser_assumptions,
        )

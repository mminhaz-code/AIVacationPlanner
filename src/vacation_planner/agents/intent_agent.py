"""Step 1: Hybrid IntentParserAgent consuming Phase 0 CuratedIntent (or raw intent) into geocoded TripIntent."""

from __future__ import annotations

from datetime import date
from pathlib import Path

from pydantic import BaseModel, Field

from vacation_planner.llm.router import OpenRouterGateway
from vacation_planner.models.advice import AnchorActivity, ConditionalRule, CuratedIntent
from vacation_planner.models.common import GroupProfile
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
    conditional_rules: list[ConditionalRule] = Field(default_factory=list)
    anchor_activities: list[AnchorActivity] = Field(default_factory=list)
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
    group_profile: GroupProfile = Field(default_factory=GroupProfile)
    dietary: DietaryPreferences = Field(default_factory=DietaryPreferences)
    lodging_preferences: LodgingPreferences = Field(default_factory=LodgingPreferences)
    unparsed_hints: list[str] = Field(default_factory=list)
    parser_assumptions: list[str] = Field(default_factory=list)


class IntentParserAgent:
    """Parses Phase 0 CuratedIntent (or raw user intent) into a validated, geocoded TripIntent."""

    def __init__(
        self,
        gateway: OpenRouterGateway,
        geocoder: NominatimGeocoder,
        nps_client: NPSClient,
        default_max_poi_to_hotel_drive_minutes: float = 90.0,
    ) -> None:
        self.gateway = gateway
        self.geocoder = geocoder
        self.nps_client = nps_client
        self.default_max_poi_to_hotel_drive_minutes = default_max_poi_to_hotel_drive_minutes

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

    def _resolve_point(self, place_name: str):
        curated = self.nps_client.find_curated_by_name(place_name)
        if curated is not None:
            return curated.geo
        res = self.geocoder.geocode(place_name)
        return res[0] if res is not None else None

    def parse(
        self,
        trip_id: str,
        raw_intent_text: str,
        curated: CuratedIntent | None = None,
    ) -> TripIntent:
        system_prompt = PROMPT_PATH.read_text(encoding="utf-8")
        intent_source = curated.paraphrased_intent_markdown if curated is not None else raw_intent_text

        user_prompt = (
            f"Parse the following family road-trip intent into JSON matching this schema:\n"
            f"{_ParsedIntentLLMOutput.model_json_schema()}\n\n"
            f"CURATED / USER INTENT TEXT:\n{intent_source}"
        )

        parsed = self.gateway.complete_structured(
            task_name="intent_parse",
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            response_model=_ParsedIntentLLMOutput,
            trip_id=trip_id,
            max_tokens=2200,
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

        # Merge Phase 0 curated conditional rules, anchor activities, and avoid_places
        cond_rules = list(curated.conditional_rules) if curated else []
        existing_cond_keys = {(r.condition_place.lower(), r.target_attraction.lower()) for r in cond_rules}
        for r in parsed.conditional_rules:
            key = (r.condition_place.lower(), r.target_attraction.lower())
            if key not in existing_cond_keys:
                cond_rules.append(r)
        for r in cond_rules:
            if r.condition_geo is None:
                r.condition_geo = self._resolve_point(r.condition_place)
            if r.target_geo is None:
                r.target_geo = self._resolve_point(r.target_attraction)

        activities = list(curated.anchor_activities) if curated else []
        existing_act_keys = {(a.anchor_name.lower(), a.activity_name.lower()) for a in activities}
        for a in parsed.anchor_activities:
            key = (a.anchor_name.lower(), a.activity_name.lower())
            if key not in existing_act_keys:
                activities.append(a)

        avoid_set = list(dict.fromkeys((curated.avoid_places if curated else []) + parsed.avoid_places))
        hints = list(dict.fromkeys((curated.city_basecamp_hints if curated else []) + parsed.unparsed_hints))

        driving_limits = parsed.driving_limits
        if driving_limits.max_poi_to_hotel_drive_minutes == 90.0:
            driving_limits.max_poi_to_hotel_drive_minutes = self.default_max_poi_to_hotel_drive_minutes

        cur_gp = curated.group_profile if curated is not None else GroupProfile()
        par_gp = parsed.group_profile
        merged_gp = GroupProfile(
            total_travelers=par_gp.total_travelers if par_gp.total_travelers is not None else cur_gp.total_travelers,
            num_vehicles=max(cur_gp.num_vehicles, par_gp.num_vehicles),
            accommodation_guidance=par_gp.accommodation_guidance or cur_gp.accommodation_guidance,
            max_hike_difficulty=par_gp.max_hike_difficulty or cur_gp.max_hike_difficulty,
            max_elevation_gain_ft=(
                par_gp.max_elevation_gain_ft
                if par_gp.max_elevation_gain_ft is not None
                else cur_gp.max_elevation_gain_ft
            ),
            rest_stop_every_hours=(
                par_gp.rest_stop_every_hours
                if par_gp.rest_stop_every_hours is not None
                else cur_gp.rest_stop_every_hours
            ),
            rest_stop_minutes=(
                par_gp.rest_stop_minutes if par_gp.rest_stop_every_hours is not None else cur_gp.rest_stop_minutes
            ),
        )

        return TripIntent(
            trip_id=trip_id,
            raw_intent_text=raw_intent_text,
            origin=origin,
            date_window=date_window,
            weather_sub_windows=build_weather_sub_windows(date_window),
            mandatory_anchors=mandatory,
            preferred_places=preferred,
            conditional_rules=cond_rules,
            anchor_activities=activities,
            avoid_places=avoid_set,
            passes_held=parsed.passes_held,
            interests=parsed.interests,
            driving_limits=driving_limits,
            group_profile=merged_gp,
            dietary=parsed.dietary,
            lodging_preferences=parsed.lodging_preferences,
            unparsed_hints=hints,
            parser_assumptions=parsed.parser_assumptions,
        )

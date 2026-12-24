"""Phase 0 Curated Intent and End-of-Phase Human Advice models."""

from __future__ import annotations

from pydantic import BaseModel, Field

from vacation_planner.models.common import GeoPoint, GroupProfile


class ConditionalRule(BaseModel):
    """Unstructured conditional instruction, e.g. 'Look for attraction X if passing through Y'."""

    condition_place: str = Field(
        description="City, corridor, or region that triggers this rule (e.g., 'Salt Lake City' or 'Idaho')."
    )
    target_attraction: str = Field(
        description="Attraction or POI to include when passing near condition_place."
    )
    action: str = Field(
        default="include_if_passing_through",
        description="'include_if_passing_through' or 'avoid_if_passing_through'.",
    )
    condition_geo: GeoPoint | None = None
    target_geo: GeoPoint | None = None
    notes: str = ""


class AnchorActivity(BaseModel):
    """A specific hike, tour, or activity requested inside an anchor destination."""

    anchor_name: str = Field(description="Parent park or city (e.g., 'Arches National Park').")
    activity_name: str = Field(description="Requested hike or activity (e.g., 'Delicate Arch hike').")
    est_duration_hrs: float | None = Field(default=None, ge=0.25, le=12.0)
    notes: str = ""


class CuratedIntent(BaseModel):
    """Phase 0 output (00_curated_intent.json): system-aligned paraphrase of raw user intent."""

    trip_id: str
    curator_version: int = Field(default=1, ge=1)
    raw_intent_text: str
    addendums: list[str] = Field(default_factory=list)
    paraphrased_intent_markdown: str = Field(
        description="Clean, structured Markdown restatement of the user's intent aligned with system capabilities."
    )
    conditional_rules: list[ConditionalRule] = Field(default_factory=list)
    anchor_activities: list[AnchorActivity] = Field(default_factory=list)
    avoid_places: list[str] = Field(default_factory=list)
    group_profile: GroupProfile = Field(
        default_factory=GroupProfile,
        description="Group size, vehicle count, mobility/hike caps, rest cadence, and unstructured accommodation guidance.",
    )
    city_basecamp_hints: list[str] = Field(
        default_factory=list,
        description="Hints about staying in nearby cities/hubs covering multiple POIs.",
    )
    ambiguities_and_questions: list[str] = Field(
        default_factory=list,
        description="Clarifying questions or assumptions for the human to confirm or refine via addendums.",
    )


class PhaseAdvice(BaseModel):
    """Summarized LLM advice generated at the end of each phase to guide human refinement."""

    phase_name: str  # "phase0_curate", "phase1_paths", etc.
    trip_id: str
    headline: str = Field(description="1-sentence executive takeaway from this phase.")
    key_tradeoffs: list[str] = Field(
        default_factory=list,
        description="2-4 concrete observations comparing top paths, weather windows, driving load, or basecamps.",
    )
    intent_improvement_tips: list[str] = Field(
        default_factory=list,
        description="Actionable suggestions for improving the intent in a second run (radius, detours, hikes, dates).",
    )
    practical_travel_warnings: list[str] = Field(
        default_factory=list,
        description="Real-world travel advisories (timed-entry permits, heat, seasonal closures, crowds).",
    )
    recommended_next_step: str = Field(
        default="",
        description="Suggested next CLI command or human review action.",
    )

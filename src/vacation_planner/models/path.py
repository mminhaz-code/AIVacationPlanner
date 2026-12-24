"""Candidate corridor loops, scored paths, day plans, and feasible paths."""

from __future__ import annotations

from pydantic import BaseModel, Field

from vacation_planner.models.common import GeoPoint
from vacation_planner.models.poi import RawPOI


class CorridorLoop(BaseModel):
    """A candidate round-trip road corridor and its ordered POI IDs."""

    path_id: str
    name: str
    theme: str = "balanced"
    waypoints: list[GeoPoint] = Field(default_factory=list)
    polyline: list[tuple[float, float]] = Field(
        default_factory=list, description="List of (lat, lon) points along the loop."
    )
    poi_ids: list[str] = Field(default_factory=list)
    baseline_drive_hours: float = Field(default=0.0, ge=0.0)
    baseline_distance_miles: float = Field(default=0.0, ge=0.0)
    leg_drive_hours: dict[str, float] = Field(
        default_factory=dict,
        description="Cached pairwise driving hours keyed by 'from_id->to_id'.",
    )
    poi_route_order_miles: dict[str, float] = Field(
        default_factory=dict,
        description="Cumulative road mile marker along the directional loop for each POI.",
    )


class CorridorDiscoveryOutput(BaseModel):
    """Step 2 checkpoint (02_corridors_and_pois.json)."""

    trip_id: str
    corridors: list[CorridorLoop] = Field(default_factory=list)
    pois: list[RawPOI] = Field(default_factory=list)


class ScoredPath(BaseModel):
    """Step 4 checkpoint item (04_scored_paths.json)."""

    path_id: str
    name: str
    theme: str
    poi_ids: list[str]
    total_drive_hours: float
    total_distance_miles: float
    total_visit_hours: float
    effective_entry_fees_usd: float = 0.0
    reward_by_window: dict[str, float] = Field(default_factory=dict)
    best_weather_window: str
    best_reward: float
    poi_value_breakdown: dict[str, float] = Field(default_factory=dict)


class TrajectoryPoint(BaseModel):
    """Timestamped geo-location along a packed day (used by Phase 2 meal search)."""

    time_str: str  # HH:MM
    lat: float
    lon: float
    activity: str  # driving | visiting | overnight


class DayStop(BaseModel):
    """A single scheduled stop within a packed day."""

    poi_id: str
    name: str
    category: str
    geo: GeoPoint
    drive_hours_from_prev: float
    arrival_time: str
    departure_time: str
    visit_hours: float
    is_mandatory: bool = False


class BackupOption(BaseModel):
    """Plan B indoor or scenic-drive attraction near a day's overnight/basecamp for storms or extreme heat."""

    poi_id: str
    name: str
    category: str
    drive_minutes_from_basecamp: float = Field(ge=0.0)
    est_duration_hrs: float = Field(ge=0.25, le=12.0)
    trigger_reason: str  # e.g., "heat (>= 95F)" or "afternoon thunderstorm risk"


class DayPlan(BaseModel):
    """One day in a feasible packed road-trip path."""

    day_number: int
    start_time: str
    end_time: str
    drive_hours: float
    visit_hours: float
    active_hours: float
    rest_stop_hours: float = 0.0
    is_stretch_day: bool = False
    basecamp_hub: str | None = None
    is_hub_day_trip: bool = False
    stops: list[DayStop] = Field(default_factory=list)
    weather_backups: list[BackupOption] = Field(default_factory=list)
    overnight_geo: GeoPoint
    overnight_label: str = ""
    trajectory: list[TrajectoryPoint] = Field(default_factory=list)


class FeasiblePath(BaseModel):
    """Step 5 checkpoint item (05_feasible_paths.json)."""

    path_id: str
    name: str
    theme: str
    is_feasible: bool
    infeasibility_reason: str | None = None
    is_underfilled: bool = False
    refinement_suggestions: list[str] = Field(default_factory=list)
    selected_for_phase2: bool = False
    rank: int | None = None

    total_days: int
    stretch_days_used: int
    total_drive_hours: float
    total_distance_miles: float
    total_visit_hours: float
    effective_entry_fees_usd: float = 0.0
    reward_by_window: dict[str, float] = Field(default_factory=dict)
    best_weather_window: str
    best_reward: float

    included_poi_ids: list[str] = Field(default_factory=list)
    pruned_poi_ids: list[str] = Field(default_factory=list)
    days: list[DayPlan] = Field(default_factory=list)
    polyline: list[tuple[float, float]] = Field(default_factory=list)

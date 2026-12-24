"""Hybrid TripIntent schema supporting structured constraints + free-form hints."""

from __future__ import annotations

from datetime import date, timedelta
from pydantic import BaseModel, Field

from vacation_planner.models.advice import AnchorActivity, ConditionalRule
from vacation_planner.models.common import GeoPoint, GroupProfile, SubWindow


class PassesHeld(BaseModel):
    """Annual passes or memberships already owned by the traveler."""

    america_the_beautiful: bool = False
    state_park_passes: list[str] = Field(
        default_factory=list,
        description="2-letter US state codes (e.g., ['WA', 'UT']) where user holds a state park pass.",
    )
    other_memberships: list[str] = Field(default_factory=list)


class PlaceTarget(BaseModel):
    """A named place (origin, mandatory anchor, or soft preference)."""

    name: str
    category: str | None = None
    geo: GeoPoint | None = None
    state_code: str | None = None
    priority_boost: float = Field(default=1.0, ge=0.5, le=3.0)
    notes: str | None = None


class DateWindow(BaseModel):
    """Flexible vacation date window and duration constraints."""

    start_earliest: date
    end_latest: date
    preferred_days: int = Field(default=9, ge=1, le=60)
    max_days: int = Field(default=11, ge=1, le=60)
    target_weekend_days: int = Field(default=4, ge=0, le=20)


class DrivingLimits(BaseModel):
    """Daily driving and active-day time budgets."""

    preferred_daily_hours: float = Field(default=9.0, gt=0.0, le=16.0)
    max_daily_hours: float = Field(default=12.0, gt=0.0, le=18.0)
    standard_active_day_hours: float = Field(default=12.0, gt=0.0, le=18.0)
    stretch_active_day_hours: float = Field(default=14.0, gt=0.0, le=20.0)
    max_stretch_days: int = Field(default=2, ge=0, le=10)
    earliest_departure: str = "08:00"
    latest_hotel_arrival: str = "22:00"
    max_poi_to_hotel_drive_minutes: float = Field(
        default=90.0,
        gt=5.0,
        le=240.0,
        description="Max one-way drive time (minutes) from a basecamp hotel city to cover multiple nearby POIs.",
    )


class MealWindows(BaseModel):
    """Preferred meal time ranges for Phase 2 restaurant matching."""

    breakfast_before: str = "09:00"
    lunch: tuple[str, str] = ("12:30", "15:00")
    dinner: tuple[str, str] = ("18:00", "21:00")


class DietaryPreferences(BaseModel):
    """Family dietary rules and takeout preferences."""

    allowed_types: list[str] = Field(
        default_factory=lambda: ["vegetarian", "seafood", "halal"]
    )
    prefer_takeout: bool = True
    bring_some_food: bool = True
    buy_groceries_on_way: bool = True
    meal_windows: MealWindows = Field(default_factory=MealWindows)


class LodgingPreferences(BaseModel):
    """Hotel filtering preferences."""

    require_free_cancellation: bool = True
    prefer_free_breakfast: bool = True
    max_options_per_stop: int = Field(default=3, ge=1, le=10)


class ScoringWeights(BaseModel):
    """Tunable weights for the deterministic RewardEngine."""

    drive_penalty_per_hour: float = Field(default=1.0, ge=0.0)
    novelty_bonus: float = Field(default=1.2, ge=0.5, le=3.0)
    weather_weight: float = Field(default=0.25, ge=0.0, le=1.0)


class VehicleConfig(BaseModel):
    """Vehicle fuel estimation parameters."""

    mpg: float = Field(default=28.0, gt=5.0, le=150.0)
    est_gas_price_usd: float = Field(default=3.80, gt=0.5, le=15.0)


class TripIntent(BaseModel):
    """Complete Step 1 output (01_intent.json)."""

    trip_id: str
    raw_intent_text: str
    origin: PlaceTarget
    date_window: DateWindow
    weather_sub_windows: list[SubWindow] = Field(default_factory=list)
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
    scoring_weights: ScoringWeights = Field(default_factory=ScoringWeights)
    vehicle: VehicleConfig = Field(default_factory=VehicleConfig)
    # Multi-round iterative refinement state (e.g., expanding corridor radius if trip is under-filled)
    iteration_round: int = Field(default=1, ge=1)
    corridor_search_radius_miles: float | None = Field(default=None, gt=0.0)
    refinement_history: list[str] = Field(default_factory=list)


def build_weather_sub_windows(date_window: DateWindow) -> list[SubWindow]:
    """Deterministically partition the date window into Early/Mid/Late sub-windows."""
    start = date_window.start_earliest
    end = date_window.end_latest
    total_days = (end - start).days + 1
    month_abbr = start.strftime("%b").lower()

    if total_days >= 21:
        chunk = total_days // 3
        w1_end = start + timedelta(days=chunk - 1)
        w2_start = w1_end + timedelta(days=1)
        w2_end = w2_start + timedelta(days=chunk - 1)
        w3_start = w2_end + timedelta(days=1)
        return [
            SubWindow(label=f"early_{month_abbr}", start=start, end=w1_end),
            SubWindow(label=f"mid_{month_abbr}", start=w2_start, end=w2_end),
            SubWindow(label=f"late_{month_abbr}", start=w3_start, end=end),
        ]
    if total_days >= 12:
        mid = start + timedelta(days=(total_days // 2) - 1)
        return [
            SubWindow(label=f"early_{month_abbr}", start=start, end=mid),
            SubWindow(label=f"late_{month_abbr}", start=mid + timedelta(days=1), end=end),
        ]
    return [SubWindow(label=f"window_{month_abbr}", start=start, end=end)]

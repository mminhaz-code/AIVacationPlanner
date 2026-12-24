"""Shared primitive models used across stages."""

from __future__ import annotations

from datetime import date
from pydantic import BaseModel, Field


class GeoPoint(BaseModel):
    """WGS84 coordinate pair."""

    lat: float = Field(ge=-90.0, le=90.0)
    lon: float = Field(ge=-180.0, le=180.0)


class SubWindow(BaseModel):
    """A calendar sub-window within the flexible travel range (e.g., Early/Mid/Late Aug)."""

    label: str
    start: date
    end: date


class UserOverride(BaseModel):
    """Human-in-the-loop overrides preserved across upstream re-runs."""

    wow_score: float | None = Field(default=None, ge=1.0, le=10.0)
    recommended_duration_hrs: float | None = Field(default=None, ge=0.25, le=48.0)
    novelty_multiplier: float | None = Field(default=None, ge=0.1, le=3.0)
    excluded: bool = False
    pinned: bool = False
    notes: str | None = None


class GroupProfile(BaseModel):
    """Travel party size, mobility/hike caps, rest cadence, and open-ended accommodation guidance."""

    total_travelers: int | None = Field(default=None, ge=1, le=50)
    num_vehicles: int = Field(default=1, ge=1, le=10)
    accommodation_guidance: str = Field(
        default="",
        description=(
            "Unstructured lodging guidance (e.g., 'all travelers must be accommodated; "
            "private bathrooms, cheapest 8+/10 with breakfast and free cancellation'). "
            "Exact room configuration is decided during the booking phase."
        ),
    )
    max_hike_difficulty: str | None = Field(
        default=None,
        description="Optional cap: 'easy', 'moderate', or 'strenuous'.",
    )
    max_elevation_gain_ft: int | None = Field(default=None, ge=0, le=20000)
    rest_stop_every_hours: float | None = Field(
        default=None,
        gt=0.5,
        le=12.0,
        description="Optional driving rest-stop cadence (e.g., 2.5 = pause every 2.5 hours of driving).",
    )
    rest_stop_minutes: int = Field(
        default=15,
        ge=5,
        le=90,
        description="Minutes added per scheduled driving rest stop.",
    )

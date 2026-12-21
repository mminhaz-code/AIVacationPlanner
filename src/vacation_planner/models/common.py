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

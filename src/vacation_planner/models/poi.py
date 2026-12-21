"""Point of Interest (POI) raw discovery and evaluated schemas."""

from __future__ import annotations

from pydantic import BaseModel, Field

from vacation_planner.models.common import GeoPoint, UserOverride
from vacation_planner.models.weather import POIWeatherProfile


class RawPOI(BaseModel):
    """Discovered POI prior to LLM wow-score evaluation."""

    poi_id: str
    name: str
    category: str  # national_park, state_park, natural_wonder, museum, architecture
    geo: GeoPoint
    state_code: str | None = None
    source: str  # nps, osm, wikipedia, curated_nps, user_anchor, user_preferred
    is_mandatory: bool = False
    is_preferred: bool = False
    priority_boost: float = Field(default=1.0, ge=0.5, le=3.0)
    description: str = ""
    opening_hours: str | None = None
    list_entry_fee_usd: float | None = None
    covered_by_nps_pass: bool = False
    requires_advance_ticket: bool = False
    ticket_url: str | None = None
    popularity_hint: float = 0.0
    weather_profile: POIWeatherProfile | None = None


class EvaluatedPOI(BaseModel):
    """Evaluated POI stored in 03_evaluated_pois.json."""

    poi_id: str
    name: str
    category: str
    geo: GeoPoint
    state_code: str | None = None
    source: str
    is_mandatory: bool = False
    is_preferred: bool = False
    priority_boost: float = Field(default=1.0, ge=0.5, le=3.0)

    wow_score: float = Field(ge=1.0, le=10.0)
    wow_rationale: str = ""
    recommended_duration_hrs: float = Field(ge=0.25, le=24.0)
    best_time_of_day: str = "any"  # morning | afternoon | any
    novelty_tag: str = "standard"  # bucket_list | high | standard
    novelty_multiplier: float = Field(default=1.0, ge=0.1, le=3.0)

    opening_hours: str | None = None
    list_entry_fee_usd: float = Field(default=0.0, ge=0.0)
    effective_fee_usd: float = Field(default=0.0, ge=0.0)
    covered_by_nps_pass: bool = False
    requires_advance_ticket: bool = False
    ticket_url: str | None = None

    weather_profile: POIWeatherProfile | None = None
    weather_advisory: str = ""
    user_override: UserOverride | None = None

    def effective_wow(self) -> float:
        if self.user_override and self.user_override.wow_score is not None:
            return self.user_override.wow_score
        return self.wow_score

    def effective_duration(self) -> float:
        if self.user_override and self.user_override.recommended_duration_hrs is not None:
            return self.user_override.recommended_duration_hrs
        return self.recommended_duration_hrs

    def effective_novelty(self) -> float:
        if self.user_override and self.user_override.novelty_multiplier is not None:
            return self.user_override.novelty_multiplier
        return self.novelty_multiplier

    def is_excluded(self) -> bool:
        return bool(self.user_override and self.user_override.excluded and not self.is_mandatory)

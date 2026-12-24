"""Pydantic v2 domain models for Phase 0 and Phase 1 JSON checkpoints."""

from vacation_planner.models.advice import (
    AnchorActivity,
    ConditionalRule,
    CuratedIntent,
    PhaseAdvice,
)
from vacation_planner.models.common import GeoPoint, GroupProfile, SubWindow, UserOverride
from vacation_planner.models.intent import (
    DateWindow,
    DietaryPreferences,
    DrivingLimits,
    LodgingPreferences,
    PassesHeld,
    PlaceTarget,
    ScoringWeights,
    TripIntent,
    VehicleConfig,
)
from vacation_planner.models.path import (
    BackupOption,
    CorridorDiscoveryOutput,
    CorridorLoop,
    DayPlan,
    DayStop,
    FeasiblePath,
    ScoredPath,
    TrajectoryPoint,
)
from vacation_planner.models.poi import EvaluatedPOI, RawPOI
from vacation_planner.models.weather import POIWeatherProfile, WeatherWindowStats

__all__ = [
    "AnchorActivity",
    "BackupOption",
    "ConditionalRule",
    "CorridorDiscoveryOutput",
    "CorridorLoop",
    "CuratedIntent",
    "DateWindow",
    "DayPlan",
    "DayStop",
    "DietaryPreferences",
    "DrivingLimits",
    "EvaluatedPOI",
    "FeasiblePath",
    "GeoPoint",
    "GroupProfile",
    "LodgingPreferences",
    "POIWeatherProfile",
    "PassesHeld",
    "PhaseAdvice",
    "PlaceTarget",
    "RawPOI",
    "ScoredPath",
    "ScoringWeights",
    "SubWindow",
    "TrajectoryPoint",
    "TripIntent",
    "UserOverride",
    "VehicleConfig",
    "WeatherWindowStats",
]

"""Pydantic v2 domain models for all Phase 1 JSON checkpoints."""

from vacation_planner.models.common import GeoPoint, SubWindow, UserOverride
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
    "CorridorDiscoveryOutput",
    "CorridorLoop",
    "DateWindow",
    "DayPlan",
    "DayStop",
    "DietaryPreferences",
    "DrivingLimits",
    "EvaluatedPOI",
    "FeasiblePath",
    "GeoPoint",
    "LodgingPreferences",
    "POIWeatherProfile",
    "PassesHeld",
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

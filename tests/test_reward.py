"""Unit tests for RewardEngine, passes_held fee zeroing, preferred_places, and user overrides."""

from __future__ import annotations

from datetime import date

from vacation_planner.agents.poi_eval_agent import compute_effective_fee
from vacation_planner.engines.reward import RewardEngine
from vacation_planner.models.common import GeoPoint, SubWindow, UserOverride
from vacation_planner.models.intent import (
    DateWindow,
    PassesHeld,
    PlaceTarget,
    ScoringWeights,
    TripIntent,
)
from vacation_planner.models.path import CorridorLoop
from vacation_planner.models.poi import EvaluatedPOI
from vacation_planner.models.weather import POIWeatherProfile, WeatherWindowStats


def _sample_intent() -> TripIntent:
    return TripIntent(
        trip_id="test_trip",
        raw_intent_text="August 2026",
        origin=PlaceTarget(name="Bothell, WA", geo=GeoPoint(lat=47.76, lon=-122.20)),
        date_window=DateWindow(start_earliest=date(2026, 8, 1), end_latest=date(2026, 8, 31)),
        weather_sub_windows=[
            SubWindow(label="early_aug", start=date(2026, 8, 1), end=date(2026, 8, 10)),
            SubWindow(label="late_aug", start=date(2026, 8, 21), end=date(2026, 8, 31)),
        ],
        passes_held=PassesHeld(america_the_beautiful=True, state_park_passes=["WA"]),
        scoring_weights=ScoringWeights(drive_penalty_per_hour=1.0, weather_weight=0.25),
    )


def test_passes_held_zeroes_covered_entry_fees() -> None:
    intent = _sample_intent()

    # National Park covered by America the Beautiful pass -> $0
    assert (
        compute_effective_fee(
            list_fee=35.0,
            category="national_park",
            state_code="CO",
            covered_by_nps_pass=True,
            intent=intent,
        )
        == 0.0
    )
    # WA State Park covered by WA state pass -> $0
    assert (
        compute_effective_fee(
            list_fee=10.0,
            category="state_park",
            state_code="WA",
            covered_by_nps_pass=False,
            intent=intent,
        )
        == 0.0
    )
    # UT State Park NOT in state_park_passes -> full $20 fee
    assert (
        compute_effective_fee(
            list_fee=20.0,
            category="state_park",
            state_code="UT",
            covered_by_nps_pass=False,
            intent=intent,
        )
        == 20.0
    )


def test_reward_formula_weather_and_user_override() -> None:
    intent = _sample_intent()
    wx = POIWeatherProfile(
        cluster_key="38.80,-109.60",
        windows={
            "early_aug": WeatherWindowStats(
                window_label="early_aug",
                avg_high_f=99.0,
                avg_low_f=70.0,
                pct_rainy_days=0.0,
                pct_extreme_heat_days=0.8,
                pct_thunderstorm_days=0.0,
                suitability_score=0.60,
            ),
            "late_aug": WeatherWindowStats(
                window_label="late_aug",
                avg_high_f=88.0,
                avg_low_f=60.0,
                pct_rainy_days=0.0,
                pct_extreme_heat_days=0.0,
                pct_thunderstorm_days=0.0,
                suitability_score=1.00,
            ),
        },
        best_window_label="late_aug",
    )

    poi = EvaluatedPOI(
        poi_id="nps_arch",
        name="Arches National Park",
        category="national_park",
        geo=GeoPoint(lat=38.73, lon=-109.59),
        source="curated_nps",
        is_mandatory=True,
        wow_score=8.0,
        recommended_duration_hrs=5.0,
        novelty_multiplier=1.0,
        priority_boost=1.0,
        weather_profile=wx,
    )
    corridor = CorridorLoop(
        path_id="path_01",
        name="Test Loop",
        poi_ids=["nps_arch"],
        baseline_drive_hours=20.0,
        baseline_distance_miles=1200.0,
    )

    engine = RewardEngine()
    scored = engine.score_path(corridor, {"nps_arch": poi}, intent)

    # late_aug: 8.0 * 5.0 * 1.0 - 20.0 = 20.0
    assert scored.reward_by_window["late_aug"] == 20.0
    # early_aug: 8.0 * 5.0 * (0.75 + 0.25*0.60) - 20.0 = 40 * 0.90 - 20 = 16.0
    assert scored.reward_by_window["early_aug"] == 16.0
    assert scored.best_weather_window == "late_aug"

    # Apply human HITL override: wow_score -> 10.0, duration -> 6.0
    poi.user_override = UserOverride(wow_score=10.0, recommended_duration_hrs=6.0)
    scored_override = engine.score_path(corridor, {"nps_arch": poi}, intent)
    assert scored_override.reward_by_window["late_aug"] == 40.0  # 10 * 6 - 20

"""Unit tests for FeasibilitySolver, 12h/14h limits, 10 PM cutoff, overlap, and top-K=3 pruning."""

from __future__ import annotations

from datetime import date

from vacation_planner.engines.corridors import poi_jaccard_overlap
from vacation_planner.engines.feasibility import FeasibilitySolver
from vacation_planner.engines.reward import RewardEngine
from vacation_planner.models.common import GeoPoint, SubWindow
from vacation_planner.models.intent import DateWindow, DrivingLimits, PlaceTarget, TripIntent
from vacation_planner.models.path import CorridorLoop
from vacation_planner.models.poi import EvaluatedPOI


def _make_intent(max_days: int = 5) -> TripIntent:
    return TripIntent(
        trip_id="test_feas",
        raw_intent_text="Test",
        origin=PlaceTarget(name="Origin", geo=GeoPoint(lat=47.76, lon=-122.20)),
        date_window=DateWindow(
            start_earliest=date(2026, 8, 1),
            end_latest=date(2026, 8, 31),
            preferred_days=max_days,
            max_days=max_days,
        ),
        weather_sub_windows=[SubWindow(label="early_aug", start=date(2026, 8, 1), end=date(2026, 8, 10))],
        driving_limits=DrivingLimits(
            preferred_daily_hours=9.0,
            max_daily_hours=12.0,
            standard_active_day_hours=12.0,
            stretch_active_day_hours=14.0,
            max_stretch_days=2,
            earliest_departure="08:00",
            latest_hotel_arrival="22:00",
        ),
    )


def test_poi_jaccard_overlap_threshold() -> None:
    # 3 shared out of 4 unique = 0.75 (allowed)
    assert poi_jaccard_overlap(["a", "b", "c"], ["a", "b", "c", "d"]) == 0.75
    # 4 shared out of 5 unique = 0.80 (> 0.75, rejected)
    assert poi_jaccard_overlap(["a", "b", "c", "d"], ["a", "b", "c", "d", "e"]) == 0.80


def test_day_packing_constraints_and_pruning() -> None:
    intent = _make_intent(max_days=3)
    pois = [
        EvaluatedPOI(
            poi_id="mand_1",
            name="Mandatory Park",
            category="national_park",
            geo=GeoPoint(lat=46.0, lon=-120.0),
            source="test",
            is_mandatory=True,
            wow_score=9.5,
            recommended_duration_hrs=6.0,
        ),
        EvaluatedPOI(
            poi_id="opt_low",
            name="Low Value Museum",
            category="museum",
            geo=GeoPoint(lat=45.0, lon=-119.0),
            source="test",
            is_mandatory=False,
            wow_score=4.0,
            recommended_duration_hrs=8.0,
        ),
        EvaluatedPOI(
            poi_id="opt_high",
            name="High Value Falls",
            category="natural_wonder",
            geo=GeoPoint(lat=45.5, lon=-119.5),
            source="test",
            is_mandatory=False,
            wow_score=9.0,
            recommended_duration_hrs=4.0,
        ),
    ]
    corridor = CorridorLoop(
        path_id="path_01",
        name="Packed Loop",
        poi_ids=["mand_1", "opt_low", "opt_high"],
        baseline_drive_hours=18.0,
        baseline_distance_miles=990.0,
        leg_drive_hours={
            "origin->mand_1": 6.0,
            "mand_1->opt_low": 5.0,
            "opt_low->opt_high": 4.0,
            "mand_1->opt_high": 5.0,
            "opt_high->origin": 6.0,
        },
    )

    reward_engine = RewardEngine()
    scored = reward_engine.score_all([corridor], pois, intent)
    feasible = FeasibilitySolver(reward_engine).solve_all(
        corridors=[corridor],
        scored_paths=scored,
        evaluated_pois=pois,
        intent=intent,
        top_k=3,
    )
    fp = feasible[0]
    assert fp.is_feasible is True
    assert fp.total_days <= 3
    assert fp.stretch_days_used <= 2
    assert "mand_1" in fp.included_poi_ids
    # Every day respects 10 PM arrival and has trajectory points for Phase 2 meal search
    for day in fp.days:
        assert day.end_time <= "22:00"
        assert day.drive_hours <= 12.0
        assert day.active_hours <= (14.0 if day.is_stretch_day else 12.0)
        assert len(day.trajectory) >= 2


def test_top_k_3_selection_from_many_candidates() -> None:
    intent = _make_intent(max_days=5)
    pois = [
        EvaluatedPOI(
            poi_id=f"p{i}",
            name=f"Park {i}",
            category="national_park",
            geo=GeoPoint(lat=47.0 - i * 0.1, lon=-121.0),
            source="test",
            is_mandatory=(i == 0),
            wow_score=5.0 + i * 0.5,
            recommended_duration_hrs=3.0,
        )
        for i in range(6)
    ]

    corridors = [
        CorridorLoop(
            path_id=f"path_{i:02d}",
            name=f"Loop {i}",
            poi_ids=["p0", f"p{i}"],
            baseline_drive_hours=8.0,
            baseline_distance_miles=440.0,
            leg_drive_hours={"origin->p0": 2.0, f"p0->p{i}": 2.0, f"p{i}->origin": 4.0},
        )
        for i in range(1, 6)
    ]

    reward_engine = RewardEngine()
    scored = reward_engine.score_all(corridors, pois, intent)
    feasible = FeasibilitySolver(reward_engine).solve_all(
        corridors=corridors,
        scored_paths=scored,
        evaluated_pois=pois,
        intent=intent,
        top_k=3,
    )

    selected = [fp for fp in feasible if fp.selected_for_phase2]
    assert len(selected) == 3
    assert [fp.rank for fp in selected] == [1, 2, 3]
    assert feasible[3].selected_for_phase2 is False
    assert feasible[4].selected_for_phase2 is False

"""Unit tests for GroupProfile (rest stops, mobility prompt, open-ended lodging) and Plan B weather backups."""

from __future__ import annotations

from datetime import date
from pathlib import Path

from vacation_planner.agents.poi_eval_agent import POIEvaluatorAgent
from vacation_planner.config import LLMSettings
from vacation_planner.engines.feasibility import attach_weather_backups, compute_rest_stop_hours
from vacation_planner.llm.router import OpenRouterGateway
from vacation_planner.models.common import GeoPoint, GroupProfile
from vacation_planner.models.intent import DateWindow, PlaceTarget, TripIntent
from vacation_planner.models.path import DayPlan, DayStop
from vacation_planner.models.poi import EvaluatedPOI, RawPOI
from vacation_planner.models.weather import POIWeatherProfile, WeatherWindowStats
from vacation_planner.storage.sqlite_store import SQLiteStore


def test_group_profile_has_no_room_requirements_and_supports_open_guidance() -> None:
    gp = GroupProfile(
        total_travelers=7,
        num_vehicles=2,
        accommodation_guidance="All 7 travelers must be accommodated; cheapest 8+/10 with free breakfast.",
        max_hike_difficulty="moderate",
        max_elevation_gain_ft=1200,
        rest_stop_every_hours=2.5,
        rest_stop_minutes=15,
    )
    assert not hasattr(gp, "room_requirements")
    assert "All 7 travelers" in gp.accommodation_guidance
    assert compute_rest_stop_hours(2.0, gp) == 0.0
    assert compute_rest_stop_hours(6.0, gp) == 0.5  # 2 stops * 15 min
    assert compute_rest_stop_hours(10.0, gp) == 0.75  # 3 stops * 15 min


def test_poi_eval_prompt_includes_group_mobility_limits(tmp_path: Path) -> None:
    store = SQLiteStore(tmp_path / "gp.db")
    try:
        gw = OpenRouterGateway(
            settings=LLMSettings(primary_free_model="mock/free:free"),
            store=store,
            api_key="test-key",
        )
        agent = POIEvaluatorAgent(gateway=gw, batch_size=5)
        intent = TripIntent(
            trip_id="gp_test",
            raw_intent_text="Moderate hikes only, max 1200 ft elevation gain.",
            origin=PlaceTarget(name="Bothell, WA", geo=GeoPoint(lat=47.76, lon=-122.20)),
            date_window=DateWindow(start_earliest=date(2026, 8, 1), end_latest=date(2026, 8, 10)),
            group_profile=GroupProfile(
                total_travelers=5,
                max_hike_difficulty="moderate",
                max_elevation_gain_ft=1200,
            ),
        )
        raw = [
            RawPOI(
                poi_id="rmnp",
                name="Rocky Mountain National Park",
                category="national_park",
                geo=GeoPoint(lat=40.34, lon=-105.68),
                source="nps",
            )
        ]
        prompt = agent.build_user_prompt(raw, intent)
        assert "max_hike_difficulty=moderate" in prompt
        assert "max_elevation_gain_ft=1200" in prompt
    finally:
        store.close()


def test_attach_weather_backups_prioritizes_nearby_indoor_poi_on_hot_day() -> None:
    arches = EvaluatedPOI(
        poi_id="arches",
        name="Arches National Park",
        category="national_park",
        geo=GeoPoint(lat=38.7331, lon=-109.5925),
        source="nps",
        wow_score=9.5,
        recommended_duration_hrs=5.0,
        weather_profile=POIWeatherProfile(
            cluster_key="moab_ut",
            lat=38.7331,
            lon=-109.5925,
            windows={
                "early_aug": WeatherWindowStats(
                    window_label="early_aug",
                    avg_high_f=98.0,
                    avg_low_f=67.0,
                    pct_rainy_days=0.1,
                    pct_thunderstorm_days=0.1,
                    pct_extreme_heat_days=0.6,
                    suitability_score=0.65,
                )
            },
        ),
    )
    moab_museum = EvaluatedPOI(
        poi_id="moab_museum",
        name="Moab Museum",
        category="museum",
        geo=GeoPoint(lat=38.5733, lon=-109.5498),
        source="osm",
        wow_score=7.4,
        recommended_duration_hrs=2.0,
    )
    far_museum = EvaluatedPOI(
        poi_id="far_museum",
        name="Far Away Museum",
        category="museum",
        geo=GeoPoint(lat=40.7608, lon=-111.8910),  # ~200 miles away
        source="osm",
        wow_score=9.0,
        recommended_duration_hrs=2.0,
    )
    day = DayPlan(
        day_number=4,
        start_time="08:00",
        end_time="17:00",
        drive_hours=2.0,
        visit_hours=5.0,
        active_hours=7.0,
        overnight_geo=GeoPoint(lat=38.5733, lon=-109.5498),
        overnight_label="Moab Basecamp",
        stops=[
            DayStop(
                poi_id="arches",
                name="Arches National Park",
                category="national_park",
                geo=arches.geo,
                drive_hours_from_prev=0.5,
                arrival_time="08:30",
                departure_time="13:30",
                visit_hours=5.0,
            )
        ],
    )
    attach_weather_backups(
        days=[day],
        included_poi_ids={"arches"},
        pois_by_id={
            "arches": arches,
            "moab_museum": moab_museum,
            "far_museum": far_museum,
        },
        max_drive_minutes=90.0,
        best_window="early_aug",
    )
    assert len(day.weather_backups) == 1
    assert day.weather_backups[0].name == "Moab Museum"
    assert "heat" in day.weather_backups[0].trigger_reason

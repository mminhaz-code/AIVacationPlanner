"""Unit tests for Phase 0 Intent Curator, conditional rules, 90-min basecamp config, anchor activities, and PhaseAdvisorAgent."""

from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import httpx
import respx

from vacation_planner.agents.intent_curator import IntentCuratorAgent
from vacation_planner.agents.phase_advisor import PhaseAdvisorAgent
from vacation_planner.agents.poi_eval_agent import POIEvaluatorAgent
from vacation_planner.config import LLMSettings, Phase1Settings
from vacation_planner.engines.corridors import CorridorGenerator
from vacation_planner.engines.feasibility import (
    drive_minutes_to_cluster_radius_miles,
    group_into_basecamp_clusters,
)
from vacation_planner.llm.router import OpenRouterGateway
from vacation_planner.models.advice import AnchorActivity, ConditionalRule
from vacation_planner.models.intent import DateWindow, DrivingLimits, GeoPoint, PlaceTarget, TripIntent
from vacation_planner.models.path import FeasiblePath
from vacation_planner.models.poi import EvaluatedPOI, RawPOI
from vacation_planner.storage.sqlite_store import SQLiteStore
from vacation_planner.tools.nps import NPSClient
from vacation_planner.tools.osm import OSMDiscoveryClient
from vacation_planner.tools.routing import RouteResult
from vacation_planner.tools.weather import OpenMeteoClient


class _FakeRoutingProvider:
    """Deterministic offline routing provider for testing conditional rule matching."""

    def route(self, waypoints: list[GeoPoint]) -> RouteResult:
        pts = [(w.lat, w.lon) for w in waypoints]
        return RouteResult(
            distance_miles=1200.0,
            duration_hours=20.0,
            polyline=pts,
        )

    def route_alternatives(self, waypoints: list[GeoPoint], max_alternatives: int = 3) -> list[RouteResult]:
        return [self.route(waypoints)]

    def duration_matrix_hours(self, points: list[GeoPoint]) -> list[list[float]]:
        n = len(points)
        return [[0.0 if i == j else 2.5 for j in range(n)] for i in range(n)]


def _make_gateway(tmp_path: Path) -> tuple[OpenRouterGateway, SQLiteStore]:
    store = SQLiteStore(tmp_path / "test.db")
    gw = OpenRouterGateway(
        settings=LLMSettings(
            primary_free_model="mock/model:free",
            paid_model=None,
            max_budget_usd=0.0,
            fallback_free_models=[],
        ),
        store=store,
        api_key="test-key",
        base_url="https://openrouter.ai/api/v1",
    )
    return gw, store


@respx.mock
def test_phase0_intent_curator_initial_and_addendum(tmp_path: Path) -> None:
    gw, store = _make_gateway(tmp_path)
    try:
        v1_payload = {
            "paraphrased_intent_markdown": "# Curated Trip Intent (v1)\n- Origin: Bothell, WA\n- Anchors: Arches NP",
            "conditional_rules": [
                {
                    "condition_place": "Boise, ID",
                    "action": "include_if_passing_through",
                    "target_attraction": "Old Idaho Penitentiary",
                    "notes": "Quick historic stop if passing Boise",
                }
            ],
            "anchor_activities": [
                {
                    "anchor_name": "Arches National Park",
                    "activity_name": "Delicate Arch Sunset Hike",
                    "est_duration_hrs": 3.0,
                }
            ],
            "avoid_places": ["Las Vegas"],
            "city_basecamp_hints": ["Stay in Moab to cover Arches and Canyonlands"],
            "ambiguities_and_questions": ["Confirm preferred daily driving cap (9h vs 12h)?"],
        }
        v2_payload = {
            **v1_payload,
            "paraphrased_intent_markdown": "# Curated Trip Intent (v2)\n- Added: Do not visit Salt Lake City",
            "avoid_places": ["Las Vegas", "Salt Lake City"],
        }
        respx.post("https://openrouter.ai/api/v1/chat/completions").mock(
            side_effect=[
                httpx.Response(
                    200,
                    json={
                        "choices": [{"message": {"content": json.dumps(v1_payload)}}],
                        "usage": {"prompt_tokens": 100, "completion_tokens": 120},
                    },
                ),
                httpx.Response(
                    200,
                    json={
                        "choices": [{"message": {"content": json.dumps(v2_payload)}}],
                        "usage": {"prompt_tokens": 140, "completion_tokens": 130},
                    },
                ),
            ]
        )

        curator = IntentCuratorAgent(gateway=gw)
        c1 = curator.curate(trip_id="mytrip", raw_intent_text="Drive from Bothell to Arches NP.")
        assert c1.curator_version == 1
        assert len(c1.conditional_rules) == 1
        assert c1.conditional_rules[0].target_attraction == "Old Idaho Penitentiary"
        assert c1.anchor_activities[0].activity_name == "Delicate Arch Sunset Hike"

        c2 = curator.curate(
            trip_id="mytrip",
            raw_intent_text="Drive from Bothell to Arches NP.",
            previous=c1,
            addendum="Also do not visit Salt Lake City.",
        )
        assert c2.curator_version == 2
        assert len(c2.addendums) == 1
        assert "Salt Lake City" in c2.avoid_places
    finally:
        store.close()


def test_configurable_90min_basecamp_clustering() -> None:
    # Two POIs ~60 miles apart (within 90 min / ~61.5 mi radius, outside 30 min / ~20.5 mi radius)
    p1 = EvaluatedPOI(
        poi_id="p1",
        name="Arches National Park",
        category="national_park",
        geo=GeoPoint(lat=38.7331, lon=-109.5925),
        source="nps",
        wow_score=9.5,
        recommended_duration_hrs=5.0,
    )
    p2 = EvaluatedPOI(
        poi_id="p2",
        name="Goblin Valley State Park",
        category="state_park",
        geo=GeoPoint(lat=38.5736, lon=-110.7069),
        source="osm",
        wow_score=8.2,
        recommended_duration_hrs=3.0,
    )
    assert drive_minutes_to_cluster_radius_miles(90.0) >= 60.0
    clusters_90 = group_into_basecamp_clusters([p1, p2], max_drive_minutes=90.0)
    assert len(clusters_90) == 1  # Grouped under one basecamp hotel within 90 min

    clusters_30 = group_into_basecamp_clusters([p1, p2], max_drive_minutes=30.0)
    assert len(clusters_30) == 2  # Split into two separate overnight stops when tighter


def test_corridor_conditional_rule_injection_and_avoid_filter(tmp_path: Path) -> None:
    store = SQLiteStore(tmp_path / "corr.db")
    try:
        intent = TripIntent(
            trip_id="cond_test",
            raw_intent_text="Drive from Boise to Arches NP, skip Canyonlands, check Old Idaho Penitentiary near Boise.",
            origin=PlaceTarget(name="Boise, ID", geo=GeoPoint(lat=43.615, lon=-116.2023), state_code="ID"),
            date_window=DateWindow(
                start_earliest=date(2026, 8, 1),
                end_latest=date(2026, 8, 11),
                preferred_days=9,
                max_days=11,
            ),
            mandatory_anchors=[
                PlaceTarget(
                    name="Arches National Park",
                    geo=GeoPoint(lat=38.7331, lon=-109.5925),
                    state_code="UT",
                    category="national_park",
                )
            ],
            avoid_places=["Canyonlands"],
            conditional_rules=[
                ConditionalRule(
                    condition_place="Boise, ID",
                    action="include_if_passing_through",
                    target_attraction="Old Idaho Penitentiary",
                    condition_geo=GeoPoint(lat=43.615, lon=-116.2023),
                    target_geo=GeoPoint(lat=43.602, lon=-116.163),
                )
            ],
            driving_limits=DrivingLimits(max_poi_to_hotel_drive_minutes=90.0),
        )

        gen = CorridorGenerator(
            routing=_FakeRoutingProvider(),
            nps_client=NPSClient(store=store, api_key=None),
            osm_client=OSMDiscoveryClient(store=store),
            weather_client=OpenMeteoClient(store=store, years=1),
            settings=Phase1Settings(max_candidate_paths=3, max_pois_per_corridor=15),
        )
        # Stub weather to avoid network calls
        gen.weather_client.fetch_weather_profile = lambda **kwargs: None  # type: ignore[method-assign]

        discovery = gen.generate(intent, query_osm=False)
        poi_names = [p.name for p in discovery.pois]
        assert "Old Idaho Penitentiary" in poi_names
        assert not any("canyonlands" in n.lower() for n in poi_names)
    finally:
        store.close()


def test_poi_eval_prompt_includes_anchor_activities(tmp_path: Path) -> None:
    gw, store = _make_gateway(tmp_path)
    try:
        agent = POIEvaluatorAgent(gateway=gw, batch_size=5)
        intent = TripIntent(
            trip_id="act_test",
            raw_intent_text="Hike Emerald Lake Trail in Rocky Mountain NP.",
            origin=PlaceTarget(name="Bothell, WA", geo=GeoPoint(lat=47.76, lon=-122.20)),
            date_window=DateWindow(start_earliest=date(2026, 8, 1), end_latest=date(2026, 8, 10)),
            anchor_activities=[
                AnchorActivity(
                    anchor_name="Rocky Mountain National Park",
                    activity_name="Emerald Lake Trail Hike",
                    est_duration_hrs=3.5,
                )
            ],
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
        assert "Emerald Lake Trail Hike" in prompt
        assert "3.5h" in prompt
    finally:
        store.close()


def test_phase_advisor_offline_fallback() -> None:
    intent = TripIntent(
        trip_id="adv_test",
        raw_intent_text="Drive from Bothell to Arches NP.",
        origin=PlaceTarget(name="Bothell, WA", geo=GeoPoint(lat=47.76, lon=-122.20)),
        date_window=DateWindow(start_earliest=date(2026, 8, 1), end_latest=date(2026, 8, 10)),
    )
    fp = FeasiblePath(
        path_id="path_01",
        name="Northern Scenic Loop",
        theme="Scenic northern corridor",
        is_feasible=True,
        rank=1,
        selected_for_phase2=True,
        total_days=9,
        stretch_days_used=1,
        total_distance_miles=2400.0,
        total_drive_hours=42.0,
        total_visit_hours=28.0,
        best_weather_window="mid_aug",
        best_reward=125.0,
    )
    pois = [
        EvaluatedPOI(
            poi_id="arches",
            name="Arches National Park",
            category="national_park",
            geo=GeoPoint(lat=38.73, lon=-109.59),
            source="nps",
            wow_score=9.5,
            recommended_duration_hrs=5.0,
            requires_advance_ticket=True,
        )
    ]
    advice = PhaseAdvisorAgent(gateway=None).advise_phase1(
        intent=intent, feasible_paths=[fp], evaluated_pois=pois, allow_llm=False
    )
    assert "Northern Scenic Loop" in advice.headline
    assert any("Arches National Park" in w for w in advice.practical_travel_warnings)
    assert advice.recommended_next_step


def test_poi_eval_incremental_checkpoint_resume_and_force(tmp_path: Path) -> None:
    from vacation_planner.agents.poi_eval_agent import _BatchPOIEvalResponse, _SinglePOIEval

    gw, store = _make_gateway(tmp_path)
    try:
        intent = TripIntent(
            trip_id="resume_test",
            raw_intent_text="Road trip to parks.",
            origin=PlaceTarget(name="Bothell, WA", geo=GeoPoint(lat=47.76, lon=-122.20)),
            date_window=DateWindow(start_earliest=date(2026, 8, 1), end_latest=date(2026, 8, 10)),
        )
        raw_pois = [
            RawPOI(
                poi_id=f"p{i}",
                name=f"Park {i}",
                category="state_park",
                geo=GeoPoint(lat=40.0 + i * 0.1, lon=-105.0),
                source="osm",
            )
            for i in range(1, 5)
        ]

        seen_batches: list[list[str]] = []
        crash_on_second_call = {"flag": True}

        def fake_complete_structured(*, user_prompt: str, **kwargs):
            ids = [p.poi_id for p in raw_pois if f'"poi_id": "{p.poi_id}"' in user_prompt]
            seen_batches.append(ids)
            if crash_on_second_call["flag"] and len(seen_batches) == 2:
                raise RuntimeError("Simulated crash on batch 2")
            return _BatchPOIEvalResponse(
                evaluations=[
                    _SinglePOIEval(
                        poi_id=pid,
                        wow_score=8.0,
                        wow_rationale="Nice park.",
                        recommended_duration_hrs=2.5,
                    )
                    for pid in ids
                ]
            )

        gw.complete_structured = fake_complete_structured  # type: ignore[method-assign]
        agent = POIEvaluatorAgent(gateway=gw, batch_size=2)

        saved_checkpoint: list[EvaluatedPOI] = []

        def on_batch(partial: list[EvaluatedPOI], done: int, total: int) -> None:
            saved_checkpoint.clear()
            saved_checkpoint.extend(partial)

        # First run crashes on batch 2, but batch 1 (p1, p2) is checkpointed
        try:
            agent.evaluate_all(raw_pois, intent, resume=True, on_batch_complete=on_batch)
            assert False, "Expected simulated crash"
        except RuntimeError:
            pass

        assert [p.poi_id for p in saved_checkpoint] == ["p1", "p2"]

        # Second run resumes from p3, p4 without re-evaluating p1, p2
        crash_on_second_call["flag"] = False
        seen_batches.clear()
        final = agent.evaluate_all(
            raw_pois, intent, existing_evaluated=saved_checkpoint, resume=True, on_batch_complete=on_batch
        )
        assert seen_batches == [["p3", "p4"]]
        assert [p.poi_id for p in final] == ["p1", "p2", "p3", "p4"]

        # Third run with resume=False (--force) re-evaluates all 4 POIs
        seen_batches.clear()
        forced = agent.evaluate_all(
            raw_pois, intent, existing_evaluated=final, resume=False, on_batch_complete=on_batch
        )
        assert seen_batches == [["p1", "p2"], ["p3", "p4"]]
        assert len(forced) == 4
    finally:
        store.close()

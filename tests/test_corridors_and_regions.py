"""Unit tests for generic US/Canada region detection, route-first corridors, multi-category POIs, and eval prompts."""

from __future__ import annotations

from datetime import date

from vacation_planner.agents.poi_eval_agent import POIEvaluatorAgent, _SinglePOIEval
from vacation_planner.config import LLMSettings
from vacation_planner.llm.router import OpenRouterGateway
from vacation_planner.models.common import GeoPoint, SubWindow
from vacation_planner.models.intent import DateWindow, PlaceTarget, TripIntent
from vacation_planner.models.poi import RawPOI
from vacation_planner.storage.sqlite_store import SQLiteStore
from vacation_planner.tools.osm import OSMDiscoveryClient
from vacation_planner.tools.regions import detect_regions_along_points


def test_generic_us_and_canada_region_detection() -> None:
    # East Coast route (New York -> Maine -> New Brunswick, Canada): must NOT return Western states!
    east_poly = [
        (40.71, -74.00),  # NY
        (42.36, -71.06),  # MA
        (44.39, -68.20),  # ME (Acadia)
        (45.96, -66.64),  # NB, Canada
    ]
    all_regions = detect_regions_along_points(east_poly, buffer_deg=0.5, us_only=False)
    us_only = detect_regions_along_points(east_poly, buffer_deg=0.5, us_only=True)

    assert "NY" in all_regions
    assert "ME" in all_regions
    assert "NB" in all_regions
    assert "NB" not in us_only
    assert "WA" not in all_regions
    assert "UT" not in all_regions


def test_osm_and_wiki_classify_state_parks_and_natural_wonders() -> None:
    # State park like Valley of Fire in Nevada must classify as state_park
    assert OSMDiscoveryClient._classify_tags({"name": "Valley of Fire State Park", "leisure": "park"}) == "state_park"
    assert OSMDiscoveryClient._classify_wiki_title("Valley of Fire State Park") == "state_park"
    assert OSMDiscoveryClient._classify_wiki_title("Banff National Park") == "national_park"
    assert OSMDiscoveryClient._classify_wiki_title("Denver Art Museum") == "museum"
    assert OSMDiscoveryClient._classify_wiki_title("Utah State Capitol") == "architecture"


def test_single_poi_eval_schema_has_descriptions_and_rubric_prompt() -> None:
    schema = _SinglePOIEval.model_json_schema()
    props = schema["properties"]
    for field_name in (
        "poi_id",
        "wow_score",
        "wow_rationale",
        "recommended_duration_hrs",
        "best_time_of_day",
        "novelty_tag",
        "estimated_entry_fee_usd",
        "requires_advance_ticket",
        "weather_advisory",
    ):
        assert "description" in props[field_name] and len(props[field_name]["description"]) > 10

    store = SQLiteStore(":memory:")
    gw = OpenRouterGateway(LLMSettings(), store, api_key="test", disable_rate_limit_sleep=True)
    agent = POIEvaluatorAgent(gateway=gw)
    intent = TripIntent(
        trip_id="t",
        raw_intent_text="Visit Moab and Valley of Fire",
        origin=PlaceTarget(name="Las Vegas, NV", geo=GeoPoint(lat=36.17, lon=-115.14)),
        date_window=DateWindow(start_earliest=date(2026, 8, 1), end_latest=date(2026, 8, 10)),
        weather_sub_windows=[SubWindow(label="early_aug", start=date(2026, 8, 1), end=date(2026, 8, 10))],
    )
    poi = RawPOI(
        poi_id="sp_vof",
        name="Valley of Fire State Park",
        category="state_park",
        geo=GeoPoint(lat=36.48, lon=-114.53),
        source="osm",
    )
    user_prompt = agent.build_user_prompt([poi], intent)
    assert "wow_score on 1.0-10.0" in user_prompt
    assert "Valley of Fire State Park" in user_prompt
    assert "REQUIRED JSON SCHEMA" in user_prompt

"""National Park Service API client with bundled US National Parks & Western hubs fallback."""

from __future__ import annotations

import logging
from typing import Any

import httpx

from vacation_planner.models.common import GeoPoint
from vacation_planner.models.poi import RawPOI
from vacation_planner.storage.sqlite_store import SQLiteStore

logger = logging.getLogger(__name__)

# Bundled high-accuracy fallback catalog of major US National Parks, Monuments & Western hubs
# so Milestone 1 works cleanly even when NPS_API_KEY is not set.
CURATED_PARKS_AND_HUBS: list[dict[str, Any]] = [
    {
        "poi_id": "nps_romo",
        "name": "Rocky Mountain National Park",
        "category": "national_park",
        "lat": 40.3428,
        "lon": -105.6836,
        "state_code": "CO",
        "fee": 35.0,
        "nps_pass": True,
        "advance_ticket": True,
        "ticket_url": "https://www.recreation.gov/timed-entry/10086910",
        "desc": "Alpine tundra, Trail Ridge Road, Bear Lake, and towering 14,000-ft peaks.",
        "popularity": 9.8,
    },
    {
        "poi_id": "nps_arch",
        "name": "Arches National Park",
        "category": "national_park",
        "lat": 38.7331,
        "lon": -109.5925,
        "state_code": "UT",
        "fee": 30.0,
        "nps_pass": True,
        "advance_ticket": True,
        "ticket_url": "https://www.recreation.gov/timed-entry/10088426",
        "desc": "Over 2,000 natural sandstone arches including Delicate Arch and Landscape Arch.",
        "popularity": 9.7,
    },
    {
        "poi_id": "nps_cany",
        "name": "Canyonlands National Park",
        "category": "national_park",
        "lat": 38.4598,
        "lon": -109.8211,
        "state_code": "UT",
        "fee": 30.0,
        "nps_pass": True,
        "advance_ticket": False,
        "desc": "Island in the Sky mesa overlooks, Mesa Arch, and vast red-rock canyons carved by the Colorado River.",
        "popularity": 9.1,
    },
    {
        "poi_id": "sp_dead_horse",
        "name": "Dead Horse Point State Park",
        "category": "state_park",
        "lat": 38.4706,
        "lon": -109.7405,
        "state_code": "UT",
        "fee": 20.0,
        "nps_pass": False,
        "advance_ticket": False,
        "desc": "Dramatic gooseneck overlook 2,000 feet above the Colorado River right outside Moab.",
        "popularity": 8.4,
    },
    {
        "poi_id": "nps_yell",
        "name": "Yellowstone National Park",
        "category": "national_park",
        "lat": 44.4280,
        "lon": -110.5885,
        "state_code": "WY",
        "fee": 35.0,
        "nps_pass": True,
        "advance_ticket": False,
        "desc": "Old Faithful, Grand Prismatic Spring, Mammoth Hot Springs, and Yellowstone Canyon.",
        "popularity": 9.9,
    },
    {
        "poi_id": "nps_grte",
        "name": "Grand Teton National Park",
        "category": "national_park",
        "lat": 43.7904,
        "lon": -110.6818,
        "state_code": "WY",
        "fee": 35.0,
        "nps_pass": True,
        "advance_ticket": False,
        "desc": "Jagged alpine Teton peaks rising straight from Jackson Hole, Jenny Lake, and Snake River Overlook.",
        "popularity": 9.5,
    },
    {
        "poi_id": "nps_crmo",
        "name": "Craters of the Moon National Monument",
        "category": "natural_wonder",
        "lat": 43.4166,
        "lon": -113.5166,
        "state_code": "ID",
        "fee": 20.0,
        "nps_pass": True,
        "advance_ticket": False,
        "desc": "Otherworldly volcanic lava fields, cinder cones, and lava tube caves in southern Idaho.",
        "popularity": 8.1,
    },
    {
        "poi_id": "nw_shoshone_falls",
        "name": "Shoshone Falls Park",
        "category": "natural_wonder",
        "lat": 42.5955,
        "lon": -114.4014,
        "state_code": "ID",
        "fee": 5.0,
        "nps_pass": False,
        "advance_ticket": False,
        "desc": "212-foot waterfall on the Snake River Gorge, taller than Niagara Falls.",
        "popularity": 8.0,
    },
    {
        "poi_id": "nps_dino",
        "name": "Dinosaur National Monument",
        "category": "natural_wonder",
        "lat": 40.4408,
        "lon": -109.3016,
        "state_code": "UT",
        "fee": 25.0,
        "nps_pass": True,
        "advance_ticket": False,
        "desc": "Quarry Exhibit Hall with 1,500+ exposed dinosaur fossils and dramatic Green River canyons.",
        "popularity": 8.5,
    },
    {
        "poi_id": "nps_blca",
        "name": "Black Canyon of the Gunnison National Park",
        "category": "national_park",
        "lat": 38.5754,
        "lon": -107.7416,
        "state_code": "CO",
        "fee": 30.0,
        "nps_pass": True,
        "advance_ticket": False,
        "desc": "Sheer, dark 2,700-foot gneiss canyon walls with dramatic rim overlooks.",
        "popularity": 8.6,
    },
    {
        "poi_id": "nps_colm",
        "name": "Colorado National Monument",
        "category": "natural_wonder",
        "lat": 39.0575,
        "lon": -108.6939,
        "state_code": "CO",
        "fee": 25.0,
        "nps_pass": True,
        "advance_ticket": False,
        "desc": "Rim Rock Drive winding past towering red sandstone monoliths and sheer canyons near Grand Junction.",
        "popularity": 8.4,
    },
    {
        "poi_id": "nps_glac",
        "name": "Glacier National Park",
        "category": "national_park",
        "lat": 48.7596,
        "lon": -113.7870,
        "state_code": "MT",
        "fee": 35.0,
        "nps_pass": True,
        "advance_ticket": True,
        "desc": "Going-to-the-Sun Road, glacial valleys, turquoise lakes, and alpine peaks.",
        "popularity": 9.8,
    },
    {
        "poi_id": "nps_care",
        "name": "Capitol Reef National Park",
        "category": "national_park",
        "lat": 38.2876,
        "lon": -111.2470,
        "state_code": "UT",
        "fee": 20.0,
        "nps_pass": True,
        "advance_ticket": False,
        "desc": "Waterpocket Fold cliffs, historic Fruita orchards, and scenic canyon drives.",
        "popularity": 8.7,
    },
    {
        "poi_id": "mus_nhmu_slc",
        "name": "Natural History Museum of Utah",
        "category": "museum",
        "lat": 40.7640,
        "lon": -111.8235,
        "state_code": "UT",
        "fee": 22.0,
        "nps_pass": False,
        "advance_ticket": False,
        "desc": "Award-winning copper-clad architectural museum overlooking Salt Lake Valley with world-class dinosaur exhibits.",
        "popularity": 8.4,
    },
    {
        "poi_id": "arch_slc_capitol",
        "name": "Utah State Capitol & Temple Square Architecture",
        "category": "architecture",
        "lat": 40.7774,
        "lon": -111.8882,
        "state_code": "UT",
        "fee": 0.0,
        "nps_pass": False,
        "advance_ticket": False,
        "desc": "Neoclassical granite capitol dome and historic Salt Lake City landmark architecture.",
        "popularity": 7.9,
    },
    {
        "poi_id": "mus_denver_art",
        "name": "Denver Art Museum",
        "category": "museum",
        "lat": 39.7372,
        "lon": -104.9893,
        "state_code": "CO",
        "fee": 22.0,
        "nps_pass": False,
        "advance_ticket": False,
        "desc": "Daniel Libeskind's striking titanium-clad Hamilton Building and major Western & Indigenous art collections.",
        "popularity": 8.5,
    },
    {
        "poi_id": "arch_red_rocks",
        "name": "Red Rocks Park and Amphitheatre",
        "category": "architecture",
        "lat": 39.6654,
        "lon": -105.2057,
        "state_code": "CO",
        "fee": 0.0,
        "nps_pass": False,
        "advance_ticket": False,
        "desc": "Iconic open-air amphitheatre carved between 300-foot red sandstone monoliths near Denver.",
        "popularity": 8.9,
    },
    {
        "poi_id": "sp_antelope_island",
        "name": "Antelope Island State Park",
        "category": "state_park",
        "lat": 40.9581,
        "lon": -112.2146,
        "state_code": "UT",
        "fee": 15.0,
        "nps_pass": False,
        "advance_ticket": False,
        "desc": "Free-roaming bison herds and panoramic views of the Great Salt Lake.",
        "popularity": 8.0,
    },
    {
        "poi_id": "sp_palouse_falls",
        "name": "Palouse Falls State Park",
        "category": "state_park",
        "lat": 46.6635,
        "lon": -118.2273,
        "state_code": "WA",
        "fee": 10.0,
        "nps_pass": False,
        "advance_ticket": False,
        "desc": "200-foot waterfall plunging into a dramatic basalt canyon in eastern Washington.",
        "popularity": 8.3,
    },
    {
        "poi_id": "nps_flaming_gorge",
        "name": "Flaming Gorge National Recreation Area",
        "category": "natural_wonder",
        "lat": 40.9163,
        "lon": -109.4235,
        "state_code": "UT",
        "fee": 5.0,
        "nps_pass": True,
        "advance_ticket": False,
        "desc": "Red-rock canyon reservoir straddling Utah and Wyoming with scenic overlooks.",
        "popularity": 8.2,
    },
]


class NPSClient:
    """Queries the official National Park Service API when key is present, else uses curated catalog."""

    BASE_URL = "https://developer.nps.gov/api/v1/parks"
    TTL_SECONDS = 30 * 86400

    def __init__(
        self,
        store: SQLiteStore,
        api_key: str = "",
        http_client: httpx.Client | None = None,
    ) -> None:
        self.store = store
        self.api_key = api_key
        self._http = http_client or httpx.Client(timeout=25.0)

    def get_curated_pois(self) -> list[RawPOI]:
        pois: list[RawPOI] = []
        for item in CURATED_PARKS_AND_HUBS:
            pois.append(
                RawPOI(
                    poi_id=item["poi_id"],
                    name=item["name"],
                    category=item["category"],
                    geo=GeoPoint(lat=item["lat"], lon=item["lon"]),
                    state_code=item["state_code"],
                    source="curated_nps",
                    description=item["desc"],
                    list_entry_fee_usd=item["fee"],
                    covered_by_nps_pass=item["nps_pass"],
                    requires_advance_ticket=item["advance_ticket"],
                    ticket_url=item.get("ticket_url"),
                    popularity_hint=item["popularity"],
                )
            )
        return pois

    def fetch_parks_by_states(self, state_codes: list[str]) -> list[RawPOI]:
        """Fetch parks from live NPS API if key is set; always merge with curated catalog."""
        curated = self.get_curated_pois()
        if not self.api_key or not state_codes:
            return curated

        codes_param = ",".join(sorted({c.upper() for c in state_codes}))
        cached = self.store.get_api_cache("nps_parks", {"states": codes_param})
        raw_items: list[dict[str, Any]] = []
        if isinstance(cached, list):
            raw_items = cached
        else:
            try:
                resp = self._http.get(
                    self.BASE_URL,
                    params={"stateCode": codes_param, "limit": 100, "api_key": self.api_key},
                )
                resp.raise_for_status()
                raw_items = resp.json().get("data", [])
                self.store.set_api_cache(
                    "nps_parks", {"states": codes_param}, raw_items, ttl_seconds=self.TTL_SECONDS
                )
            except Exception as exc:
                logger.warning("NPS API fetch failed (%s); falling back to curated catalog.", exc)
                return curated

        by_id: dict[str, RawPOI] = {p.poi_id: p for p in curated}
        for entry in raw_items:
            try:
                lat = float(entry.get("latitude") or 0.0)
                lon = float(entry.get("longitude") or 0.0)
                if lat == 0.0 and lon == 0.0:
                    continue
                code = str(entry.get("parkCode", "")).lower()
                pid = f"nps_{code}"
                designation = str(entry.get("designation", "")).lower()
                category = "national_park" if "national park" in designation else "natural_wonder"
                fees = entry.get("entranceFees") or []
                fee_usd = float(fees[0]["cost"]) if fees and fees[0].get("cost") else 0.0
                hours_list = entry.get("operatingHours") or []
                hours_desc = hours_list[0].get("description") if hours_list else None
                states = str(entry.get("states", "")).split(",")
                state_code = states[0].strip() if states else None

                by_id[pid] = RawPOI(
                    poi_id=pid,
                    name=str(entry.get("fullName") or entry.get("name")),
                    category=category,
                    geo=GeoPoint(lat=lat, lon=lon),
                    state_code=state_code,
                    source="nps",
                    description=str(entry.get("description", ""))[:350],
                    opening_hours=str(hours_desc)[:160] if hours_desc else None,
                    list_entry_fee_usd=fee_usd,
                    covered_by_nps_pass=True,
                    requires_advance_ticket=pid in {"nps_arch", "nps_romo", "nps_glac"},
                    ticket_url=entry.get("url"),
                    popularity_hint=9.0 if category == "national_park" else 7.8,
                )
            except Exception:
                continue

        return list(by_id.values())

    def find_curated_by_name(self, name: str) -> RawPOI | None:
        needle = name.strip().lower()
        for poi in self.get_curated_pois():
            if needle in poi.name.lower() or poi.name.lower() in needle:
                return poi
        return None

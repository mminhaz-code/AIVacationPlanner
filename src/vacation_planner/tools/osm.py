"""Generic multi-category POI discovery via OSM Overpass API + Wikipedia Geosearch (zero login)."""

from __future__ import annotations

import hashlib
import logging
from typing import Any

import httpx

from vacation_planner.models.common import GeoPoint
from vacation_planner.models.poi import RawPOI
from vacation_planner.storage.sqlite_store import SQLiteStore

logger = logging.getLogger(__name__)


class OSMDiscoveryClient:
    """
    Discovers National Parks, State/Provincial Parks (e.g., Valley of Fire), Natural Wonders,
    Museums, and Famous Architecture via OSM Overpass + Wikipedia Geosearch anywhere in US/Canada.
    """

    OVERPASS_URL = "https://overpass-api.de/api/interpreter"
    WIKI_API_URL = "https://en.wikipedia.org/w/api.php"
    TTL_SECONDS = 30 * 86400

    def __init__(
        self,
        store: SQLiteStore,
        http_client: httpx.Client | None = None,
    ) -> None:
        self.store = store
        self._http = http_client or httpx.Client(
            timeout=25.0,
            headers={"User-Agent": "AIVacationPlanner/0.1 (personal road-trip planner)"},
        )

    @staticmethod
    def _classify_tags(tags: dict[str, Any]) -> str | None:
        name_l = str(tags.get("name", "")).lower()
        tourism = str(tags.get("tourism", "")).lower()
        leisure = str(tags.get("leisure", "")).lower()
        boundary = str(tags.get("boundary", "")).lower()
        natural = str(tags.get("natural", "")).lower()
        historic = str(tags.get("historic", "")).lower()

        if tourism == "museum" or "museum" in name_l:
            return "museum"
        if boundary == "national_park" or "national park" in name_l:
            return "national_park"
        if (
            "state park" in name_l
            or "provincial park" in name_l
            or "state recreation area" in name_l
            or (boundary == "protected_area" and str(tags.get("protect_class", "")) in {"2", "3", "5"})
            or leisure == "nature_reserve"
        ):
            return "state_park"
        if (
            natural in {"waterfall", "peak", "canyon", "geyser", "arch", "volcano", "cave_entrance", "hot_spring"}
            or "national monument" in name_l
            or "falls" in name_l
            or "canyon" in name_l
            or "gorge" in name_l
            or tourism == "viewpoint"
        ):
            return "natural_wonder"
        if historic in {"monument", "castle", "memorial", "building"} or tourism == "attraction":
            return "architecture"
        return None

    @staticmethod
    def _classify_wiki_title(title: str) -> str | None:
        tl = title.lower()
        if "national park" in tl:
            return "national_park"
        if "state park" in tl or "provincial park" in tl or "state recreation" in tl:
            return "state_park"
        if any(
            k in tl
            for k in (
                "national monument",
                "national recreation area",
                "waterfall",
                "falls",
                "canyon",
                "gorge",
                "cavern",
                "caves",
                "geyser",
                "hot springs",
                "volcano",
                "glacier",
                "badlands",
                "valley of",
            )
        ):
            return "natural_wonder"
        if "museum" in tl or "art gallery" in tl or "observatory" in tl:
            return "museum"
        if any(
            k in tl
            for k in (
                "capitol",
                "cathedral",
                "temple",
                "amphitheatre",
                "amphitheater",
                "bridge",
                "tower",
                "basilica",
                "historic district",
                "mansion",
                "castle",
            )
        ):
            return "architecture"
        return None

    def discover_wikipedia_near_point(
        self,
        center: GeoPoint,
        radius_meters: int = 10000,
        interests: list[str] | None = None,
        limit: int = 12,
    ) -> list[RawPOI]:
        """
        Zero-login Wikipedia Geosearch (max 10 km per API call) for notable parks,
        state parks, natural wonders, museums, and landmarks around an anchor or highway hub.
        """
        clamped_r = min(10000, max(1000, radius_meters))
        cache_params = {"lat": round(center.lat, 2), "lon": round(center.lon, 2), "r": clamped_r}
        cached = self.store.get_api_cache("wiki_geosearch", cache_params)
        items: list[dict[str, Any]] = []
        if isinstance(cached, list):
            items = cached
        else:
            try:
                resp = self._http.get(
                    self.WIKI_API_URL,
                    params={
                        "action": "query",
                        "list": "geosearch",
                        "gscoord": f"{center.lat:.4f}|{center.lon:.4f}",
                        "gsradius": clamped_r,
                        "gslimit": 30,
                        "format": "json",
                    },
                )
                resp.raise_for_status()
                items = (resp.json().get("query") or {}).get("geosearch") or []
                self.store.set_api_cache(
                    "wiki_geosearch", cache_params, items, ttl_seconds=self.TTL_SECONDS
                )
            except Exception as exc:
                logger.warning("Wikipedia geosearch failed near (%s, %s): %s", center.lat, center.lon, exc)
                return []

        allowed = set(interests or [])
        pois: list[RawPOI] = []
        for item in items:
            title = str(item.get("title") or "").strip()
            cat = self._classify_wiki_title(title)
            if not cat or (allowed and cat not in allowed):
                continue
            lat = float(item["lat"])
            lon = float(item["lon"])
            pid = "wiki_" + hashlib.md5(f"{title.lower()}:{lat:.3f}:{lon:.3f}".encode()).hexdigest()[:10]
            pois.append(
                RawPOI(
                    poi_id=pid,
                    name=title,
                    category=cat,
                    geo=GeoPoint(lat=lat, lon=lon),
                    source="wikipedia",
                    description=f"Wikipedia landmark: {title}",
                    covered_by_nps_pass=(cat == "national_park" or "national monument" in title.lower()),
                    popularity_hint=8.2 if cat in {"national_park", "state_park"} else 7.4,
                )
            )
            if len(pois) >= limit:
                break
        return pois

    def discover_near_point(
        self,
        center: GeoPoint,
        radius_meters: int = 40000,
        interests: list[str] | None = None,
        limit: int = 15,
    ) -> list[RawPOI]:
        """Query Overpass + Wikipedia for notable NP, State/Provincial Parks, Natural Wonders, Museums, and Architecture."""
        cache_params = {
            "lat": round(center.lat, 2),
            "lon": round(center.lon, 2),
            "r": radius_meters,
            "limit": limit,
        }
        cached = self.store.get_api_cache("overpass_poi_v2", cache_params)
        elements: list[dict[str, Any]] = []
        if isinstance(cached, list):
            elements = cached
        else:
            # Explicitly includes state/provincial parks (protected_area / nature_reserve / state park name)
            query = f"""
            [out:json][timeout:18];
            (
              node["name"]["wikipedia"]["tourism"~"museum|attraction|viewpoint"](around:{radius_meters},{center.lat:.4f},{center.lon:.4f});
              way["name"]["wikipedia"]["tourism"~"museum|attraction"](around:{radius_meters},{center.lat:.4f},{center.lon:.4f});
              node["name"]["wikipedia"]["natural"~"waterfall|peak|geyser|arch|canyon|cave_entrance|hot_spring"](around:{radius_meters},{center.lat:.4f},{center.lon:.4f});
              relation["name"]["wikipedia"]["boundary"~"national_park|protected_area"](around:{radius_meters},{center.lat:.4f},{center.lon:.4f});
              way["name"]["wikipedia"]["leisure"~"nature_reserve|park"](around:{radius_meters},{center.lat:.4f},{center.lon:.4f});
              relation["name"~"State Park|Provincial Park",i](around:{radius_meters},{center.lat:.4f},{center.lon:.4f});
              way["name"~"State Park|Provincial Park",i](around:{radius_meters},{center.lat:.4f},{center.lon:.4f});
              node["name"]["wikipedia"]["historic"~"monument|memorial|castle"](around:{radius_meters},{center.lat:.4f},{center.lon:.4f});
            );
            out center {limit * 2};
            """
            try:
                resp = self._http.post(self.OVERPASS_URL, data={"data": query})
                resp.raise_for_status()
                elements = resp.json().get("elements", [])
                self.store.set_api_cache(
                    "overpass_poi_v2", cache_params, elements, ttl_seconds=self.TTL_SECONDS
                )
            except Exception as exc:
                logger.warning("Overpass query failed near (%s, %s): %s", center.lat, center.lon, exc)

        allowed = set(interests or [])
        pois: list[RawPOI] = []
        seen_names: set[str] = set()
        for el in elements:
            tags = el.get("tags") or {}
            name = str(tags.get("name") or "").strip()
            if not name or name.lower() in seen_names:
                continue
            category = self._classify_tags(tags)
            if not category or (allowed and category not in allowed):
                continue

            lat = el.get("lat") or (el.get("center") or {}).get("lat")
            lon = el.get("lon") or (el.get("center") or {}).get("lon")
            if lat is None or lon is None:
                continue

            seen_names.add(name.lower())
            pid = "osm_" + hashlib.md5(f"{name.lower()}:{float(lat):.3f}:{float(lon):.3f}".encode()).hexdigest()[:10]
            pois.append(
                RawPOI(
                    poi_id=pid,
                    name=name,
                    category=category,
                    geo=GeoPoint(lat=float(lat), lon=float(lon)),
                    source="osm",
                    description=str(tags.get("description") or tags.get("wikipedia") or "")[:250],
                    opening_hours=tags.get("opening_hours"),
                    covered_by_nps_pass=(category == "national_park"),
                    popularity_hint=8.0 if category in {"national_park", "state_park"} else 7.2,
                )
            )
            if len(pois) >= limit:
                break

        # Supplement with Wikipedia geosearch around the same center
        wiki_pois = self.discover_wikipedia_near_point(
            center=center, radius_meters=min(10000, radius_meters), interests=interests, limit=8
        )
        for wp in wiki_pois:
            if wp.name.lower() not in seen_names:
                seen_names.add(wp.name.lower())
                pois.append(wp)

        return pois[: limit + 5]

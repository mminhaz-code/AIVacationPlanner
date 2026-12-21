"""OSM Overpass API + Wikipedia geosearch client (zero login, cached in SQLite)."""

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
    """Discovers state parks, museums, architecture, and natural wonders via Overpass API."""

    OVERPASS_URL = "https://overpass-api.de/api/interpreter"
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
        tourism = str(tags.get("tourism", "")).lower()
        leisure = str(tags.get("leisure", "")).lower()
        boundary = str(tags.get("boundary", "")).lower()
        natural = str(tags.get("natural", "")).lower()
        historic = str(tags.get("historic", "")).lower()

        if tourism == "museum":
            return "museum"
        if boundary == "national_park":
            return "national_park"
        if leisure == "nature_reserve" or "state park" in str(tags.get("name", "")).lower():
            return "state_park"
        if natural in {"waterfall", "peak", "canyon", "geyser", "arch", "volcano"}:
            return "natural_wonder"
        if historic in {"monument", "castle", "memorial", "building"} or tourism == "attraction":
            return "architecture"
        return None

    def discover_near_point(
        self,
        center: GeoPoint,
        radius_meters: int = 35000,
        interests: list[str] | None = None,
        limit: int = 12,
    ) -> list[RawPOI]:
        """Query Overpass for notable (named + Wikipedia-tagged) POIs around a corridor point."""
        cache_params = {
            "lat": round(center.lat, 2),
            "lon": round(center.lon, 2),
            "r": radius_meters,
            "limit": limit,
        }
        cached = self.store.get_api_cache("overpass_poi", cache_params)
        elements: list[dict[str, Any]] = []
        if isinstance(cached, list):
            elements = cached
        else:
            # Restrict to notable POIs carrying a wikipedia/wikidata tag to filter out noise
            query = f"""
            [out:json][timeout:18];
            (
              node["name"]["wikipedia"]["tourism"~"museum|attraction"](around:{radius_meters},{center.lat:.4f},{center.lon:.4f});
              way["name"]["wikipedia"]["tourism"~"museum|attraction"](around:{radius_meters},{center.lat:.4f},{center.lon:.4f});
              node["name"]["wikipedia"]["natural"~"waterfall|peak|geyser|arch|canyon"](around:{radius_meters},{center.lat:.4f},{center.lon:.4f});
              relation["name"]["wikipedia"]["boundary"~"national_park|protected_area"](around:{radius_meters},{center.lat:.4f},{center.lon:.4f});
              node["name"]["wikipedia"]["historic"~"monument|memorial|castle"](around:{radius_meters},{center.lat:.4f},{center.lon:.4f});
            );
            out center {limit * 2};
            """
            try:
                resp = self._http.post(self.OVERPASS_URL, data={"data": query})
                resp.raise_for_status()
                elements = resp.json().get("elements", [])
                self.store.set_api_cache(
                    "overpass_poi", cache_params, elements, ttl_seconds=self.TTL_SECONDS
                )
            except Exception as exc:
                logger.warning("Overpass query failed near (%s, %s): %s", center.lat, center.lon, exc)
                return []

        allowed = set(interests or [])
        pois: list[RawPOI] = []
        for el in elements:
            tags = el.get("tags") or {}
            name = str(tags.get("name") or "").strip()
            if not name:
                continue
            category = self._classify_tags(tags)
            if not category:
                continue
            if allowed and category not in allowed:
                continue

            lat = el.get("lat") or (el.get("center") or {}).get("lat")
            lon = el.get("lon") or (el.get("center") or {}).get("lon")
            if lat is None or lon is None:
                continue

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
                    popularity_hint=7.2 if tags.get("wikipedia") else 6.0,
                )
            )
            if len(pois) >= limit:
                break

        return pois

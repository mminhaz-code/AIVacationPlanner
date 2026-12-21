"""Step 2: Generates up to 12 diverse candidate round-trip paths (<= 75% POI overlap) + historical weather."""

from __future__ import annotations

import itertools
import math

from geopy.distance import geodesic

from vacation_planner.config import Phase1Settings
from vacation_planner.models.common import GeoPoint
from vacation_planner.models.intent import TripIntent
from vacation_planner.models.path import CorridorDiscoveryOutput, CorridorLoop
from vacation_planner.models.poi import RawPOI
from vacation_planner.tools.nps import NPSClient
from vacation_planner.tools.osm import OSMDiscoveryClient
from vacation_planner.tools.routing import RoutingProvider
from vacation_planner.tools.weather import OpenMeteoClient, cluster_key_for_point


def poi_jaccard_overlap(pois_a: list[str], pois_b: list[str]) -> float:
    """Compute Jaccard similarity |A ∩ B| / |A ∪ B| between two POI ID lists."""
    set_a, set_b = set(pois_a), set(pois_b)
    if not set_a and not set_b:
        return 1.0
    union = set_a | set_b
    return len(set_a & set_b) / len(union) if union else 0.0


def _distance_to_polyline_miles(point: GeoPoint, polyline: list[tuple[float, float]]) -> float:
    """Approximate minimum geodesic distance (miles) from a point to a sampled polyline."""
    if not polyline:
        return 9999.0
    step = max(1, len(polyline) // 60)
    sampled = polyline[::step] + [polyline[-1]]
    return min(geodesic((point.lat, point.lon), (lat, lon)).miles for lat, lon in sampled)


def _progress_along_polyline(point: GeoPoint, polyline: list[tuple[float, float]]) -> int:
    """Index of the closest polyline vertex to preserve natural road-trip ordering."""
    if not polyline:
        return 0
    best_idx = 0
    best_d = float("inf")
    for idx, (lat, lon) in enumerate(polyline):
        d = (point.lat - lat) ** 2 + (point.lon - lon) ** 2
        if d < best_d:
            best_d = d
            best_idx = idx
    return best_idx


class CorridorGenerator:
    """Generates up to 12 candidate loops (<= 75% POI overlap), discovers POIs, and attaches weather."""

    def __init__(
        self,
        routing: RoutingProvider,
        nps_client: NPSClient,
        osm_client: OSMDiscoveryClient,
        weather_client: OpenMeteoClient,
        settings: Phase1Settings,
    ) -> None:
        self.routing = routing
        self.nps_client = nps_client
        self.osm_client = osm_client
        self.weather_client = weather_client
        self.settings = settings

    def _build_seed_pois(self, intent: TripIntent) -> list[RawPOI]:
        """Collect mandatory anchors, preferred places, and regional curated/NPS POIs inside bounding ellipse."""
        if intent.origin.geo is None:
            raise ValueError(f"Origin '{intent.origin.name}' could not be geocoded.")

        anchors = [a for a in intent.mandatory_anchors if a.geo is not None]
        if not anchors:
            raise ValueError("At least one geocoded mandatory anchor is required.")

        # Compute bounding ellipse around origin + anchors
        all_pts = [intent.origin.geo] + [a.geo for a in anchors if a.geo]
        center_lat = sum(p.lat for p in all_pts) / len(all_pts)
        center_lon = sum(p.lon for p in all_pts) / len(all_pts)
        max_radius_mi = max(
            geodesic((center_lat, center_lon), (p.lat, p.lon)).miles for p in all_pts
        )
        search_radius_mi = max_radius_mi + self.settings.corridor_buffer_miles

        states = sorted(
            {p.state_code for p in ([intent.origin] + anchors + intent.preferred_places) if p.state_code}
            | {"WA", "ID", "MT", "WY", "UT", "CO", "OR", "NV"}
        )
        catalog = self.nps_client.fetch_parks_by_states(states)

        avoid_lower = {a.strip().lower() for a in intent.avoid_places}
        mandatory_names = {a.name.strip().lower() for a in anchors}
        preferred_map = {p.name.strip().lower(): p for p in intent.preferred_places}

        pois_by_id: dict[str, RawPOI] = {}
        for poi in catalog:
            if poi.name.strip().lower() in avoid_lower:
                continue
            dist = geodesic((center_lat, center_lon), (poi.geo.lat, poi.geo.lon)).miles
            is_mand = any(m in poi.name.lower() or poi.name.lower() in m for m in mandatory_names)
            pref_match = next(
                (v for k, v in preferred_map.items() if k in poi.name.lower() or poi.name.lower() in k),
                None,
            )
            if not is_mand and pref_match is None and dist > search_radius_mi:
                continue
            if not is_mand and pref_match is None and intent.interests and poi.category not in intent.interests:
                continue

            poi.is_mandatory = is_mand
            if pref_match is not None:
                poi.is_preferred = True
                poi.priority_boost = max(poi.priority_boost, pref_match.priority_boost)
            pois_by_id[poi.poi_id] = poi

        # Ensure every mandatory anchor & preferred place is present even if not in NPS catalog
        for idx, anchor in enumerate(anchors):
            if not any(
                anchor.name.lower() in p.name.lower() or p.name.lower() in anchor.name.lower()
                for p in pois_by_id.values()
            ):
                pid = f"anchor_{idx + 1}"
                pois_by_id[pid] = RawPOI(
                    poi_id=pid,
                    name=anchor.name,
                    category=anchor.category or "national_park",
                    geo=anchor.geo,  # type: ignore[arg-type]
                    state_code=anchor.state_code,
                    source="user_anchor",
                    is_mandatory=True,
                    popularity_hint=9.5,
                )

        for idx, pref in enumerate(intent.preferred_places):
            if pref.geo is None:
                continue
            if not any(
                pref.name.lower() in p.name.lower() or p.name.lower() in pref.name.lower()
                for p in pois_by_id.values()
            ):
                pid = f"pref_{idx + 1}"
                pois_by_id[pid] = RawPOI(
                    poi_id=pid,
                    name=pref.name,
                    category=pref.category or "natural_wonder",
                    geo=pref.geo,
                    state_code=pref.state_code,
                    source="user_preferred",
                    is_preferred=True,
                    priority_boost=pref.priority_boost,
                    popularity_hint=8.8,
                )

        return list(pois_by_id.values())

    def _enrich_weather(self, pois: list[RawPOI], intent: TripIntent) -> None:
        """Attach 5-year Open-Meteo historical weather profiles clustered by ~25-mile cells."""
        cluster_cache: dict[tuple[str, str], object] = {}
        for poi in pois:
            ckey = cluster_key_for_point(poi.geo)
            cat_bucket = "indoor" if poi.category in {"museum", "architecture"} else "outdoor"
            key = (ckey, cat_bucket)
            if key not in cluster_cache:
                cluster_cache[key] = self.weather_client.get_poi_weather_profile(
                    poi.geo, poi.category, intent.weather_sub_windows
                )
            poi.weather_profile = cluster_cache[key]  # type: ignore[assignment]

    def generate(self, intent: TripIntent, query_osm: bool = True) -> CorridorDiscoveryOutput:
        """Generate up to max_candidate_paths (12) candidate loops with <= 75% POI overlap."""
        origin_geo = intent.origin.geo
        assert origin_geo is not None

        seed_pois = self._build_seed_pois(intent)
        mandatory_pois = [p for p in seed_pois if p.is_mandatory]
        magnet_pois = sorted(
            [p for p in seed_pois if not p.is_mandatory],
            key=lambda p: (p.is_preferred, p.popularity_hint),
            reverse=True,
        )

        # Build diverse loop templates:
        #   - Direct loop (clockwise & counter-clockwise)
        #   - Single-magnet detours (top magnets)
        #   - Paired outbound + return magnet loops (parks, culture/museums, scenic)
        templates: list[tuple[str, str, list[RawPOI]]] = []
        templates.append(("Direct Fast Loop (CW)", "direct_fast", list(mandatory_pois)))
        if len(mandatory_pois) >= 2:
            templates.append(
                ("Direct Fast Loop (CCW)", "direct_fast_reverse", list(reversed(mandatory_pois)))
            )

        top_magnets = magnet_pois[:8]
        for mag in top_magnets[:5]:
            templates.append((f"Via {mag.name}", f"magnet_{mag.category}", [mag] + mandatory_pois))

        # Two-magnet combinations (one outbound, one return) for up to 12 rich variations
        for m1, m2 in itertools.combinations(top_magnets[:6], 2):
            if geodesic((m1.geo.lat, m1.geo.lon), (m2.geo.lat, m2.geo.lon)).miles < 80.0:
                continue
            theme = "culture_mix" if "museum" in (m1.category, m2.category) or "architecture" in (m1.category, m2.category) else "multi_park"
            templates.append(
                (f"{m1.name} + {m2.name} Loop", theme, [m1] + mandatory_pois + [m2])
            )
            if len(templates) >= self.settings.max_candidate_paths * 2:
                break

        max_raw_drive_hours = (
            intent.date_window.max_days * intent.driving_limits.max_daily_hours * 0.78
        )

        all_pois_by_id: dict[str, RawPOI] = {p.poi_id: p for p in seed_pois}
        accepted_corridors: list[CorridorLoop] = []

        for idx, (label, theme, stop_pois) in enumerate(templates):
            if len(accepted_corridors) >= self.settings.max_candidate_paths:
                break

            waypoints = [origin_geo] + [p.geo for p in stop_pois] + [origin_geo]
            route_res = self.routing.route(waypoints)
            if route_res.duration_hours > max_raw_drive_hours:
                continue

            # Optional OSM discovery along 2 midpoints of the first 4 corridors to keep runtime fast
            if query_osm and idx < 4 and len(route_res.polyline) >= 6:
                sample_indices = [len(route_res.polyline) // 3, (2 * len(route_res.polyline)) // 3]
                for s_idx in sample_indices:
                    slat, slon = route_res.polyline[s_idx]
                    osm_pois = self.osm_client.discover_near_point(
                        GeoPoint(lat=slat, lon=slon),
                        radius_meters=int(self.settings.poi_search_radius_miles * 1609.34),
                        interests=intent.interests,
                        limit=6,
                    )
                    for op in osm_pois:
                        # Deduplicate within 1 km of an existing POI
                        if not any(
                            geodesic((op.geo.lat, op.geo.lon), (ep.geo.lat, ep.geo.lon)).km < 1.0
                            for ep in all_pois_by_id.values()
                        ):
                            all_pois_by_id[op.poi_id] = op

            # Collect all POIs within corridor buffer of this loop's polyline
            corridor_poi_candidates: list[RawPOI] = []
            for poi in all_pois_by_id.values():
                if poi.is_mandatory or poi in stop_pois:
                    corridor_poi_candidates.append(poi)
                    continue
                dist_mi = _distance_to_polyline_miles(poi.geo, route_res.polyline)
                if dist_mi <= self.settings.poi_search_radius_miles * 2.0:
                    corridor_poi_candidates.append(poi)

            # Cap to max_pois_per_corridor (keeping mandatory + preferred + highest popularity)
            corridor_poi_candidates.sort(
                key=lambda p: (p.is_mandatory, p.is_preferred, p.popularity_hint),
                reverse=True,
            )
            selected_pois = corridor_poi_candidates[: self.settings.max_pois_per_corridor]

            # Order POIs along the loop polyline
            selected_pois.sort(key=lambda p: _progress_along_polyline(p.geo, route_res.polyline))
            ordered_ids = [p.poi_id for p in selected_pois]

            # Enforce <= 75% POI overlap rule against already accepted paths
            if any(
                poi_jaccard_overlap(ordered_ids, existing.poi_ids) > self.settings.max_poi_overlap
                for existing in accepted_corridors
            ):
                continue

            # Pre-compute consecutive leg drive hours using routing matrix
            seq_points = [origin_geo] + [p.geo for p in selected_pois] + [origin_geo]
            seq_ids = ["origin"] + ordered_ids + ["origin"]
            matrix = self.routing.duration_matrix_hours(seq_points)
            leg_hours: dict[str, float] = {}
            for i in range(len(seq_ids) - 1):
                leg_hours[f"{seq_ids[i]}->{seq_ids[i + 1]}"] = matrix[i][i + 1]
                # Also store skip-1 legs for fast pruning in Step 5
                if i + 2 < len(seq_ids):
                    leg_hours[f"{seq_ids[i]}->{seq_ids[i + 2]}"] = matrix[i][i + 2]

            total_drive = round(sum(matrix[i][i + 1] for i in range(len(seq_ids) - 1)), 2)

            accepted_corridors.append(
                CorridorLoop(
                    path_id=f"path_{len(accepted_corridors) + 1:02d}",
                    name=label,
                    theme=theme,
                    waypoints=waypoints,
                    polyline=route_res.polyline,
                    poi_ids=ordered_ids,
                    baseline_drive_hours=max(route_res.duration_hours, total_drive),
                    baseline_distance_miles=route_res.distance_miles,
                    leg_drive_hours=leg_hours,
                )
            )

        # Keep only POIs referenced by at least one accepted corridor
        used_ids = {pid for c in accepted_corridors for pid in c.poi_ids}
        final_pois = [p for pid, p in all_pois_by_id.items() if pid in used_ids]
        self._enrich_weather(final_pois, intent)

        return CorridorDiscoveryOutput(
            trip_id=intent.trip_id,
            corridors=accepted_corridors,
            pois=final_pois,
        )

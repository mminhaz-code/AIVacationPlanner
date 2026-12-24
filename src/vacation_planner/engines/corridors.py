"""Step 2: Route-first corridor generator (up to 12 paths, <=75% POI overlap, US/Canada generic, city anchors)."""

from __future__ import annotations

import itertools

from geopy.distance import geodesic

from vacation_planner.config import Phase1Settings
from vacation_planner.models.common import GeoPoint
from vacation_planner.models.intent import TripIntent
from vacation_planner.models.path import CorridorDiscoveryOutput, CorridorLoop
from vacation_planner.models.poi import RawPOI
from vacation_planner.tools.nps import NPSClient
from vacation_planner.tools.osm import OSMDiscoveryClient
from vacation_planner.tools.regions import detect_regions_along_points
from vacation_planner.tools.routing import RouteResult, RoutingProvider
from vacation_planner.tools.weather import OpenMeteoClient, cluster_key_for_point


def poi_jaccard_overlap(pois_a: list[str], pois_b: list[str]) -> float:
    """Compute Jaccard similarity |A ∩ B| / |A ∪ B| between two POI ID lists."""
    set_a, set_b = set(pois_a), set(pois_b)
    if not set_a and not set_b:
        return 1.0
    union = set_a | set_b
    return len(set_a & set_b) / len(union) if union else 0.0


def _cumulative_polyline_miles(polyline: list[tuple[float, float]]) -> list[float]:
    """Return cumulative road miles at each vertex along a polyline."""
    if not polyline:
        return []
    cum = [0.0]
    for a, b in zip(polyline, polyline[1:]):
        cum.append(cum[-1] + geodesic(a, b).miles)
    return cum


def _distance_and_mile_marker(
    point: GeoPoint,
    polyline: list[tuple[float, float]],
    cum_miles: list[float],
) -> tuple[float, float]:
    """
    Project a POI onto the road polyline and return:
      (min_distance_miles_from_road, cumulative_road_mile_marker).
    Using actual road polylines ensures true travel-path ordering.
    """
    if not polyline:
        return 9999.0, 0.0
    best_dist = float("inf")
    best_mile = 0.0
    step = max(1, len(polyline) // 120)
    indices = list(range(0, len(polyline), step))
    if indices[-1] != len(polyline) - 1:
        indices.append(len(polyline) - 1)

    for idx in indices:
        lat, lon = polyline[idx]
        d = geodesic((point.lat, point.lon), (lat, lon)).miles
        if d < best_dist:
            best_dist = d
            best_mile = cum_miles[idx]
    return round(best_dist, 2), round(best_mile, 2)


def _sample_polyline_every_miles(
    polyline: list[tuple[float, float]],
    interval_miles: float = 120.0,
    max_samples: int = 8,
) -> list[GeoPoint]:
    """Sample representative highway points along a routed polyline for corridor POI discovery."""
    if not polyline:
        return []
    cum = _cumulative_polyline_miles(polyline)
    total = cum[-1]
    if total < 20.0:
        mid = polyline[len(polyline) // 2]
        return [GeoPoint(lat=mid[0], lon=mid[1])]

    effective_interval = max(interval_miles, total / max(1, max_samples))
    samples: list[GeoPoint] = []
    next_target = effective_interval * 0.5
    for idx, m in enumerate(cum):
        if m >= next_target and len(samples) < max_samples:
            samples.append(GeoPoint(lat=polyline[idx][0], lon=polyline[idx][1]))
            next_target += effective_interval
    return samples


class CorridorGenerator:
    """
    Route-first candidate corridor generator:
      1. Queries real road-network directions (including highway alternatives) connecting
         origin and mandatory anchors in both CW and CCW orientations.
      2. Dynamically detects US states / Canadian provinces crossed by those road corridors
         (no hard-coded regional state lists!).
      3. Discovers multi-category POIs (National Parks, State/Provincial Parks, Natural Wonders,
         Museums, Architecture) along the real driving corridors AND around every anchor hub
         (supporting city anchors like Moab or Denver as well as park anchors).
      4. Generates up to 12 diverse candidate paths (<= 75% POI overlap), ordered strictly by
         cumulative road-mile marker along each loop, and attaches 5-year historical weather.
    """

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

    def _effective_search_radius_miles(self, intent: TripIntent) -> float:
        """Honor user-expanded corridor_search_radius_miles from subsequent refinement rounds."""
        if intent.corridor_search_radius_miles is not None:
            return intent.corridor_search_radius_miles
        return self.settings.poi_search_radius_miles

    def _discover_base_road_corridors(
        self, origin_geo: GeoPoint, anchor_geos: list[GeoPoint]
    ) -> list[tuple[str, list[GeoPoint], RouteResult]]:
        """
        Step 2a: Query actual highway routes (including alternatives) between origin & anchors
        before deciding which regions/POIs to search — avoiding 'as-the-crow-flies' bias.
        """
        base_routes: list[tuple[str, list[GeoPoint], RouteResult]] = []

        # Outbound + anchor-to-anchor + return legs, querying highway alternatives
        orientations: list[tuple[str, list[GeoPoint]]] = [
            ("Direct Highway Loop (CW)", [origin_geo] + anchor_geos + [origin_geo])
        ]
        if len(anchor_geos) >= 2:
            orientations.append(
                ("Direct Highway Loop (CCW)", [origin_geo] + list(reversed(anchor_geos)) + [origin_geo])
            )

        for label, wps in orientations:
            # Query leg-by-leg alternatives for first & last legs so major highway alternatives
            # (e.g. northern I-90/Yellowstone vs southern I-84/SLC) are captured naturally.
            alts = self.routing.route_alternatives(wps, max_alternatives=3)
            for alt_idx, rt in enumerate(alts):
                suffix = f" (Alt {alt_idx + 1})" if alt_idx > 0 else ""
                base_routes.append((f"{label}{suffix}", wps, rt))

        # Also query outbound highway alternatives directly from origin to each anchor
        for a_idx, a_geo in enumerate(anchor_geos):
            leg_alts = self.routing.route_alternatives([origin_geo, a_geo], max_alternatives=3)
            for alt_idx, leg_rt in enumerate(leg_alts[1:], start=2):
                # Stitch alternative outbound leg with standard remaining loop
                other_anchors = [g for i, g in enumerate(anchor_geos) if i != a_idx]
                rem_wps = [a_geo] + other_anchors + [origin_geo]
                rem_rt = self.routing.route(rem_wps)
                combined_poly = leg_rt.polyline + rem_rt.polyline[1:]
                combined_rt = RouteResult(
                    duration_hours=round(leg_rt.duration_hours + rem_rt.duration_hours, 2),
                    distance_miles=round(leg_rt.distance_miles + rem_rt.distance_miles, 1),
                    polyline=combined_poly,
                )
                base_routes.append(
                    (f"Highway Alternative {alt_idx} via Anchor {a_idx + 1}", [origin_geo, a_geo] + other_anchors + [origin_geo], combined_rt)
                )

        return base_routes

    def _discover_pois_along_corridors(
        self,
        intent: TripIntent,
        base_routes: list[tuple[str, list[GeoPoint], RouteResult]],
        query_osm: bool,
    ) -> list[RawPOI]:
        """
        Step 2b: Discover multi-category POIs (NP, State/Provincial Parks, Natural Wonders,
        Museums, Architecture) along the real road polylines AND around every anchor hub.
        """
        anchors = [a for a in intent.mandatory_anchors if a.geo is not None]
        search_radius_mi = self._effective_search_radius_miles(intent)
        corridor_buffer_mi = max(search_radius_mi * 2.5, self.settings.corridor_buffer_miles)

        # Dynamically detect all US states & Canadian provinces crossed by the routed corridors
        all_poly_pts: list[tuple[float, float]] = []
        for _, _, rt in base_routes:
            all_poly_pts.extend(rt.polyline)
        for a in anchors:
            if a.geo:
                all_poly_pts.append((a.geo.lat, a.geo.lon))

        us_states = detect_regions_along_points(
            all_poly_pts, buffer_deg=max(0.75, corridor_buffer_mi / 69.0), us_only=True
        )
        nps_catalog = self.nps_client.fetch_parks_by_states(us_states)

        avoid_lower = {a.strip().lower() for a in intent.avoid_places if a.strip()}
        for rule in intent.conditional_rules:
            if rule.action in ("avoid_place", "avoid_if_passing_through") and rule.target_attraction.strip():
                avoid_lower.add(rule.target_attraction.strip().lower())
        mandatory_names = {a.name.strip().lower() for a in anchors}
        preferred_map = {p.name.strip().lower(): p for p in intent.preferred_places}

        pois_by_id: dict[str, RawPOI] = {}

        def _register_poi(poi: RawPOI) -> None:
            pname = poi.name.strip().lower()
            if any(av in pname or pname in av for av in avoid_lower):
                return
            # Deduplicate within 1 km of an already-registered POI
            for existing in pois_by_id.values():
                if geodesic((poi.geo.lat, poi.geo.lon), (existing.geo.lat, existing.geo.lon)).km < 1.0:
                    existing.is_mandatory = existing.is_mandatory or poi.is_mandatory
                    existing.is_preferred = existing.is_preferred or poi.is_preferred
                    existing.priority_boost = max(existing.priority_boost, poi.priority_boost)
                    return
            pois_by_id[poi.poi_id] = poi

        # 1. Filter NPS + curated parks by distance to ANY real road corridor (NOT a geodesic circle!)
        base_cum_list = [(_cumulative_polyline_miles(rt.polyline), rt.polyline) for _, _, rt in base_routes]
        for poi in nps_catalog:
            is_mand = any(m in poi.name.lower() or poi.name.lower() in m for m in mandatory_names)
            pref_match = next(
                (v for k, v in preferred_map.items() if k in poi.name.lower() or poi.name.lower() in k),
                None,
            )
            min_dist_to_any_route = min(
                (_distance_and_mile_marker(poi.geo, poly, cum)[0] for cum, poly in base_cum_list),
                default=9999.0,
            )
            if not is_mand and pref_match is None and min_dist_to_any_route > corridor_buffer_mi:
                continue
            if not is_mand and pref_match is None and intent.interests and poi.category not in intent.interests:
                continue

            poi.is_mandatory = is_mand
            if pref_match is not None:
                poi.is_preferred = True
                poi.priority_boost = max(poi.priority_boost, pref_match.priority_boost)
            _register_poi(poi)

        # 2. Ensure every mandatory anchor & preferred place is registered (including city anchors like Moab/Denver)
        for idx, anchor in enumerate(anchors):
            if not any(
                anchor.name.lower() in p.name.lower() or p.name.lower() in anchor.name.lower()
                for p in pois_by_id.values()
            ):
                _register_poi(
                    RawPOI(
                        poi_id=f"anchor_{idx + 1}",
                        name=anchor.name,
                        category=anchor.category or "city_hub",
                        geo=anchor.geo,  # type: ignore[arg-type]
                        state_code=anchor.state_code,
                        source="user_anchor",
                        is_mandatory=True,
                        popularity_hint=9.5,
                    )
                )

        for idx, pref in enumerate(intent.preferred_places):
            if pref.geo is None:
                continue
            if not any(
                pref.name.lower() in p.name.lower() or p.name.lower() in pref.name.lower()
                for p in pois_by_id.values()
            ):
                _register_poi(
                    RawPOI(
                        poi_id=f"pref_{idx + 1}",
                        name=pref.name,
                        category=pref.category or "natural_wonder",
                        geo=pref.geo,
                        state_code=pref.state_code,
                        source="user_preferred",
                        is_preferred=True,
                        priority_boost=pref.priority_boost,
                        popularity_hint=8.8,
                    )
                )

        # 3. Live OSM Overpass + Wikipedia discovery:
        #    (a) Around EVERY anchor hub (crucial for city anchors like Moab/Denver and state parks like Valley of Fire!)
        #    (b) Along sampled highway points of the primary road corridors
        if query_osm:
            anchor_radius_m = int(min(100.0, max(45.0, search_radius_mi * 1.5)) * 1609.34)
            for anchor in anchors:
                if anchor.geo is None:
                    continue
                for op in self.osm_client.discover_near_point(
                    center=anchor.geo,
                    radius_meters=anchor_radius_m,
                    interests=intent.interests,
                    limit=15,
                ):
                    _register_poi(op)

            corridor_radius_m = int(min(60.0, max(25.0, search_radius_mi)) * 1609.34)
            for _, _, rt in base_routes[:2]:
                for sample_pt in _sample_polyline_every_miles(rt.polyline, interval_miles=180.0, max_samples=5):
                    for op in self.osm_client.discover_near_point(
                        center=sample_pt,
                        radius_meters=corridor_radius_m,
                        interests=intent.interests,
                        limit=8,
                    ):
                        _register_poi(op)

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
        """Generate up to 12 route-ordered candidate paths (<= 75% POI overlap) with historical weather."""
        origin_geo = intent.origin.geo
        if origin_geo is None:
            raise ValueError(f"Origin '{intent.origin.name}' could not be geocoded.")

        anchor_geos = [a.geo for a in intent.mandatory_anchors if a.geo is not None]
        if not anchor_geos:
            raise ValueError("At least one geocoded mandatory anchor is required.")

        search_radius_mi = self._effective_search_radius_miles(intent)

        # 1. Start from real road driving directions (including highway alternatives)
        base_routes = self._discover_base_road_corridors(origin_geo, anchor_geos)

        # 2. Discover multi-category POIs along those corridors & around anchor hubs
        discovered_pois = self._discover_pois_along_corridors(intent, base_routes, query_osm=query_osm)
        all_pois_by_id = {p.poi_id: p for p in discovered_pois}

        mandatory_pois = [p for p in discovered_pois if p.is_mandatory]
        magnet_pois = sorted(
            [p for p in discovered_pois if not p.is_mandatory],
            key=lambda p: (p.is_preferred, p.popularity_hint),
            reverse=True,
        )

        # 3. Build candidate loop templates:
        #    - Every distinct base highway alternative
        #    - Single-magnet detour loops (e.g., Yellowstone, Valley of Fire, museums)
        #    - Paired outbound + return magnet loops to reach up to 12 diverse candidates
        candidate_specs: list[tuple[str, str, list[RawPOI], RouteResult | None]] = []
        for label, _, rt in base_routes:
            candidate_specs.append((label, "highway_direct", list(mandatory_pois), rt))

        top_magnets = magnet_pois[:8]
        for mag in top_magnets[:5]:
            candidate_specs.append((f"Via {mag.name}", f"magnet_{mag.category}", [mag] + mandatory_pois, None))

        for m1, m2 in itertools.combinations(top_magnets[:6], 2):
            if geodesic((m1.geo.lat, m1.geo.lon), (m2.geo.lat, m2.geo.lon)).miles < 80.0:
                continue
            theme = (
                "culture_mix"
                if "museum" in (m1.category, m2.category) or "architecture" in (m1.category, m2.category)
                else "multi_park"
            )
            candidate_specs.append(
                (f"{m1.name} + {m2.name} Loop", theme, [m1] + mandatory_pois + [m2], None)
            )
            if len(candidate_specs) >= self.settings.max_candidate_paths * 2:
                break

        max_raw_drive_hours = (
            intent.date_window.max_days * intent.driving_limits.max_daily_hours * 0.78
        )

        accepted_corridors: list[CorridorLoop] = []
        for label, theme, stop_pois, precomputed_rt in candidate_specs:
            if len(accepted_corridors) >= self.settings.max_candidate_paths:
                break

            waypoints = [origin_geo] + [p.geo for p in stop_pois] + [origin_geo]
            route_res = precomputed_rt or self.routing.route(waypoints)
            if route_res.duration_hours > max_raw_drive_hours:
                continue

            cum_miles = _cumulative_polyline_miles(route_res.polyline)

            # Attach all POIs within corridor buffer of this loop's real road polyline
            scored_on_route: list[tuple[RawPOI, float, float]] = []
            attached_ids: set[str] = set()
            for poi in all_pois_by_id.values():
                dist_mi, mile_marker = _distance_and_mile_marker(poi.geo, route_res.polyline, cum_miles)
                if poi.is_mandatory or poi in stop_pois or dist_mi <= search_radius_mi * 2.0:
                    scored_on_route.append((poi, dist_mi, mile_marker))
                    attached_ids.add(poi.poi_id)

            # Evaluate conditional rules (e.g., 'look for attraction X if passing through Y')
            for rule in intent.conditional_rules:
                if rule.action != "include_if_passing_through" or not rule.target_attraction.strip():
                    continue
                cond_hit = False
                if rule.condition_geo is not None:
                    c_dist, _ = _distance_and_mile_marker(rule.condition_geo, route_res.polyline, cum_miles)
                    cond_hit = c_dist <= max(35.0, search_radius_mi)
                if not cond_hit and rule.condition_place.strip():
                    cond_l = rule.condition_place.strip().lower()
                    cond_hit = any(cond_l in p.name.lower() for p, _, _ in scored_on_route)
                if not cond_hit:
                    continue
                target_geo = rule.target_geo or rule.condition_geo
                if target_geo is None:
                    continue
                slug = "".join(ch if ch.isalnum() else "_" for ch in rule.target_attraction.lower()).strip("_")
                cond_poi_id = f"cond_{slug}"
                if cond_poi_id in attached_ids:
                    continue
                if cond_poi_id not in all_pois_by_id:
                    all_pois_by_id[cond_poi_id] = RawPOI(
                        poi_id=cond_poi_id,
                        name=rule.target_attraction,
                        category="conditional_attraction",
                        geo=target_geo,
                        source="conditional_rule",
                        is_preferred=True,
                        priority_boost=1.3,
                        popularity_hint=8.5,
                        description=rule.notes or f"Requested if passing through {rule.condition_place}",
                    )
                t_poi = all_pois_by_id[cond_poi_id]
                t_dist, t_mile = _distance_and_mile_marker(t_poi.geo, route_res.polyline, cum_miles)
                scored_on_route.append((t_poi, t_dist, t_mile))
                attached_ids.add(cond_poi_id)

            # Cap to max_pois_per_corridor (keeping mandatory + preferred + highest popularity)
            scored_on_route.sort(
                key=lambda item: (item[0].is_mandatory, item[0].is_preferred, item[0].popularity_hint, -item[1]),
                reverse=True,
            )
            selected_tuples = scored_on_route[: self.settings.max_pois_per_corridor]

            # Order POIs strictly by cumulative road-mile marker along the travel path!
            selected_tuples.sort(key=lambda item: item[2])
            selected_pois = [item[0] for item in selected_tuples]
            ordered_ids = [p.poi_id for p in selected_pois]
            mile_map = {item[0].poi_id: item[2] for item in selected_tuples}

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
                    poi_route_order_miles=mile_map,
                )
            )

        used_ids = {pid for c in accepted_corridors for pid in c.poi_ids}
        final_pois = [p for pid, p in all_pois_by_id.items() if pid in used_ids]
        self._enrich_weather(final_pois, intent)

        return CorridorDiscoveryOutput(
            trip_id=intent.trip_id,
            corridors=accepted_corridors,
            pois=final_pois,
        )

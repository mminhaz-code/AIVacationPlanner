"""Step 5: Deterministic day-packing solver with route-mile ordering, basecamp hubs, and underfill diagnostics."""

from __future__ import annotations

import math

from geopy.distance import geodesic

from vacation_planner.engines.reward import RewardEngine
from vacation_planner.models.common import GeoPoint
from vacation_planner.models.intent import TripIntent
from vacation_planner.models.common import GroupProfile
from vacation_planner.models.path import (
    BackupOption,
    CorridorLoop,
    DayPlan,
    DayStop,
    FeasiblePath,
    ScoredPath,
    TrajectoryPoint,
)
from vacation_planner.models.poi import EvaluatedPOI

HEAT_BACKUP_THRESHOLD_F = 95.0
STORM_BACKUP_PCT_THRESHOLD = 0.25
INDOOR_BACKUP_CATEGORIES = {"museum", "architecture", "visitor_center", "cultural", "conditional_attraction"}

DEFAULT_MAX_POI_TO_HOTEL_DRIVE_MINUTES = 90.0


def drive_minutes_to_cluster_radius_miles(max_drive_minutes: float) -> float:
    """Convert one-way POI-to-hotel drive time (minutes) into a straight-line clustering radius (miles)."""
    # Assumes ~50 mph average road speed and 1.22 road-to-geodesic circuity factor
    return round(max(10.0, (max_drive_minutes / 60.0) * 50.0 / 1.22), 2)


def _parse_hhmm(hhmm: str) -> float:
    parts = hhmm.strip().split(":")
    return int(parts[0]) + (int(parts[1]) / 60.0)


def _format_hhmm(hours_float: float) -> str:
    total_mins = int(round(hours_float * 60))
    hh = (total_mins // 60) % 24
    mm = total_mins % 60
    return f"{hh:02d}:{mm:02d}"


def _interpolate_geo(a: GeoPoint, b: GeoPoint, frac: float) -> GeoPoint:
    return GeoPoint(
        lat=round(a.lat + (b.lat - a.lat) * frac, 5),
        lon=round(a.lon + (b.lon - a.lon) * frac, 5),
    )


def _estimate_leg_hours(
    from_id: str,
    to_id: str,
    from_geo: GeoPoint,
    to_geo: GeoPoint,
    corridor: CorridorLoop,
) -> float:
    key = f"{from_id}->{to_id}"
    if key in corridor.leg_drive_hours:
        return corridor.leg_drive_hours[key]
    miles = geodesic((from_geo.lat, from_geo.lon), (to_geo.lat, to_geo.lon)).miles * 1.22
    return round(miles / 55.0, 2)


def order_pois_along_route(
    pois: list[EvaluatedPOI], corridor: CorridorLoop
) -> list[EvaluatedPOI]:
    """
    Order POIs strictly along the travel path using `corridor.poi_route_order_miles`
    (cumulative road miles from origin along the routed polyline), falling back to
    `corridor.poi_ids` order if mile markers are absent.
    """
    if corridor.poi_route_order_miles:
        return sorted(
            pois,
            key=lambda p: (
                corridor.poi_route_order_miles.get(p.poi_id, float("inf")),
                corridor.poi_ids.index(p.poi_id) if p.poi_id in corridor.poi_ids else 9999,
            ),
        )
    idx_map = {pid: idx for idx, pid in enumerate(corridor.poi_ids)}
    return sorted(pois, key=lambda p: idx_map.get(p.poi_id, 9999))


def group_into_basecamp_clusters(
    ordered_pois: list[EvaluatedPOI],
    max_drive_minutes: float = DEFAULT_MAX_POI_TO_HOTEL_DRIVE_MINUTES,
    radius_miles: float | None = None,
) -> list[list[EvaluatedPOI]]:
    """
    Group consecutive route-ordered POIs that sit within `max_drive_minutes` (default 90 min)
    of a shared basecamp city/hotel (e.g., Arches NP + Canyonlands NP + Dead Horse Point SP around Moab).
    Within a multi-POI cluster, the family stays at one basecamp hotel and drives
    back-and-forth on consecutive days instead of changing hotels every night.
    """
    effective_radius = (
        radius_miles if radius_miles is not None else drive_minutes_to_cluster_radius_miles(max_drive_minutes)
    )
    clusters: list[list[EvaluatedPOI]] = []
    for poi in ordered_pois:
        if not clusters:
            clusters.append([poi])
            continue
        cur_cluster = clusters[-1]
        # Compute centroid of current cluster
        c_lat = sum(p.geo.lat for p in cur_cluster) / len(cur_cluster)
        c_lon = sum(p.geo.lon for p in cur_cluster) / len(cur_cluster)
        if geodesic((c_lat, c_lon), (poi.geo.lat, poi.geo.lon)).miles <= effective_radius:
            cur_cluster.append(poi)
        else:
            clusters.append([poi])
    return clusters


def compute_rest_stop_hours(drive_hours: float, group_profile: GroupProfile | None) -> float:
    """Compute scheduled driving rest-stop overhead in hours from GroupProfile cadence."""
    if group_profile is None or not group_profile.rest_stop_every_hours:
        return 0.0
    cadence = group_profile.rest_stop_every_hours
    if drive_hours <= cadence:
        return 0.0
    num_stops = int(math.floor((drive_hours - 0.01) / cadence))
    if num_stops <= 0:
        return 0.0
    return round((num_stops * group_profile.rest_stop_minutes) / 60.0, 2)


def _day_weather_trigger_reason(
    day: DayPlan,
    pois_by_id: dict[str, EvaluatedPOI],
    best_window: str,
) -> str | None:
    """Return a concise Plan B trigger reason if any stop on `day` has extreme heat or storm risk."""
    reasons: list[str] = []
    for stop in day.stops:
        poi = pois_by_id.get(stop.poi_id)
        if poi is None:
            continue
        if poi.weather_profile and best_window in poi.weather_profile.windows:
            st = poi.weather_profile.windows[best_window]
            if st.avg_high_f >= HEAT_BACKUP_THRESHOLD_F:
                r = f"heat (~{st.avg_high_f:.0f}F)"
                if r not in reasons:
                    reasons.append(r)
            if st.pct_thunderstorm_days >= STORM_BACKUP_PCT_THRESHOLD:
                r = f"thunderstorm risk ({int(st.pct_thunderstorm_days * 100)}%)"
                if r not in reasons:
                    reasons.append(r)
        adv = (poi.weather_advisory or "").lower()
        if not reasons and any(kw in adv for kw in ("storm", "thunder", "monsoon", "lightning")):
            reasons.append("afternoon storm risk")
        elif not reasons and any(kw in adv for kw in ("extreme heat", "very hot", "heat")):
            reasons.append("heat risk")
    return ", ".join(reasons) if reasons else None


def attach_weather_backups(
    *,
    days: list[DayPlan],
    included_poi_ids: set[str],
    pois_by_id: dict[str, EvaluatedPOI],
    max_drive_minutes: float,
    best_window: str,
    max_backups_per_day: int = 2,
) -> None:
    """Attach up to 1-2 unused indoor/scenic POIs near overnight/basecamp for heat or storm days."""
    max_radius_mi = drive_minutes_to_cluster_radius_miles(max_drive_minutes)
    backup_pool = [
        p
        for pid, p in pois_by_id.items()
        if pid not in included_poi_ids and not p.is_excluded()
    ]
    if not backup_pool:
        return

    for day in days:
        if not day.stops:
            continue
        trigger = _day_weather_trigger_reason(day, pois_by_id, best_window)
        if not trigger:
            continue
        anchor_geo = day.overnight_geo
        scored_candidates: list[tuple[bool, float, float, EvaluatedPOI]] = []
        for cand in backup_pool:
            dist_mi = geodesic((anchor_geo.lat, anchor_geo.lon), (cand.geo.lat, cand.geo.lon)).miles
            if dist_mi > max_radius_mi:
                continue
            is_indoor = cand.category.lower() in INDOOR_BACKUP_CATEGORIES
            scored_candidates.append((is_indoor, cand.effective_wow(), -dist_mi, cand))

        scored_candidates.sort(reverse=True)
        day.weather_backups = [
            BackupOption(
                poi_id=cand.poi_id,
                name=cand.name,
                category=cand.category,
                drive_minutes_from_basecamp=round(((-neg_dist) * 1.22 / 50.0) * 60.0, 0),
                est_duration_hrs=min(3.0, round(cand.effective_duration(), 1)),
                trigger_reason=trigger,
            )
            for _, _, neg_dist, cand in scored_candidates[:max_backups_per_day]
        ]


class FeasibilitySolver:
    """
    Packs route-ordered POIs into days respecting:
      - True road-corridor ordering + Basecamp / Hub-and-Spoke multi-night stays
      - Standard active day <= 12h (drive + visit)
      - At most max_stretch_days (2) days up to 14h
      - Daily driving <= max_daily_hours (12h)
      - Hotel arrival <= latest_hotel_arrival (22:00)
    Iteratively prunes lowest-value non-mandatory POIs to fit max_days, detects under-filled
    vacations with actionable multi-round refinement suggestions, and keeps top K paths.
    """

    def __init__(self, reward_engine: RewardEngine | None = None) -> None:
        self.reward_engine = reward_engine or RewardEngine()

    def _pack_days(
        self,
        *,
        ordered_pois: list[EvaluatedPOI],
        corridor: CorridorLoop,
        intent: TripIntent,
    ) -> tuple[list[DayPlan], int, float]:
        """Pack route-ordered POIs (with basecamp hub-and-spoke stays) + return to origin."""
        assert intent.origin.geo is not None
        origin_geo = intent.origin.geo
        limits = intent.driving_limits

        day_start_hr = _parse_hhmm(limits.earliest_departure)
        latest_arrival_hr = _parse_hhmm(limits.latest_hotel_arrival)
        std_limit = limits.standard_active_day_hours
        stretch_limit = limits.stretch_active_day_hours
        max_stretch = limits.max_stretch_days
        max_drive = limits.max_daily_hours
        pref_drive = limits.preferred_daily_hours

        days: list[DayPlan] = []
        stretch_used = 0
        total_drive = 0.0

        cur_day_num = 1
        cur_time = day_start_hr
        cur_drive = 0.0
        cur_visit = 0.0
        cur_stops: list[DayStop] = []
        cur_traj: list[TrajectoryPoint] = []
        cur_pos_id = "origin"
        cur_pos_geo = origin_geo
        cur_overnight_label = intent.origin.name
        cur_basecamp_hub: str | None = None
        cur_is_hub_trip = False

        def append_drive_trajectory(
            start_hr: float, duration_hr: float, start_geo: GeoPoint, end_geo: GeoPoint
        ) -> None:
            steps = max(1, int(math.ceil(max(0.1, duration_hr) / 0.5)))
            for s in range(steps):
                frac = s / steps
                pt = _interpolate_geo(start_geo, end_geo, frac)
                cur_traj.append(
                    TrajectoryPoint(
                        time_str=_format_hhmm(start_hr + duration_hr * frac),
                        lat=pt.lat,
                        lon=pt.lon,
                        activity="driving",
                    )
                )

        def close_day(
            overnight_geo: GeoPoint,
            overnight_label: str,
            basecamp_hub: str | None = None,
            is_hub_trip: bool = False,
        ) -> None:
            nonlocal cur_day_num, cur_time, cur_drive, cur_visit, cur_stops, cur_traj
            nonlocal stretch_used, cur_basecamp_hub, cur_is_hub_trip
            rest_hrs = compute_rest_stop_hours(cur_drive, intent.group_profile)
            active = round(cur_drive + cur_visit + rest_hrs, 2)
            end_hr = min(cur_time + rest_hrs, latest_arrival_hr)
            is_stretch = active > std_limit
            if is_stretch:
                stretch_used += 1
            cur_traj.append(
                TrajectoryPoint(
                    time_str=_format_hhmm(end_hr),
                    lat=overnight_geo.lat,
                    lon=overnight_geo.lon,
                    activity="overnight",
                )
            )
            days.append(
                DayPlan(
                    day_number=cur_day_num,
                    start_time=_format_hhmm(day_start_hr),
                    end_time=_format_hhmm(end_hr),
                    drive_hours=round(cur_drive, 2),
                    visit_hours=round(cur_visit, 2),
                    active_hours=active,
                    rest_stop_hours=rest_hrs,
                    is_stretch_day=is_stretch,
                    basecamp_hub=basecamp_hub or cur_basecamp_hub,
                    is_hub_day_trip=is_hub_trip or cur_is_hub_trip,
                    stops=cur_stops,
                    overnight_geo=overnight_geo,
                    overnight_label=overnight_label,
                    trajectory=cur_traj,
                )
            )
            cur_day_num += 1
            cur_time = day_start_hr
            cur_drive = 0.0
            cur_visit = 0.0
            cur_stops = []
            cur_traj = []
            cur_basecamp_hub = None
            cur_is_hub_trip = False

        # Group consecutive POIs within configurable max_poi_to_hotel_drive_minutes into basecamp clusters
        clusters = group_into_basecamp_clusters(
            ordered_pois,
            max_drive_minutes=limits.max_poi_to_hotel_drive_minutes,
        )

        for cluster in clusters:
            is_multi_poi_hub = len(cluster) >= 2
            hub_geo = GeoPoint(
                lat=round(sum(p.geo.lat for p in cluster) / len(cluster), 5),
                lon=round(sum(p.geo.lon for p in cluster) / len(cluster), 5),
            )
            # Name the hub after its highest-priority / mandatory anchor
            hub_anchor = max(cluster, key=lambda p: (p.is_mandatory, p.effective_wow()))
            hub_label = f"{hub_anchor.name} Area Basecamp"

            for idx_in_cluster, poi in enumerate(cluster):
                t_id = poi.poi_id
                t_name = poi.name
                t_cat = poi.category
                t_geo = poi.geo
                t_visit = poi.effective_duration()
                t_mand = poi.is_mandatory

                rem_drive = _estimate_leg_hours(cur_pos_id, t_id, cur_pos_geo, t_geo, corridor)
                return_to_hub_drive = (
                    _estimate_leg_hours(t_id, f"hub_{hub_anchor.poi_id}", t_geo, hub_geo, corridor)
                    if is_multi_poi_hub
                    else 0.0
                )
                seg_start_geo = cur_pos_geo

                while True:
                    allowed_active = stretch_limit if stretch_used < max_stretch else std_limit
                    avail_time = latest_arrival_hr - cur_time
                    avail_active = allowed_active - (cur_drive + cur_visit)
                    avail_drive = max_drive - cur_drive

                    # If inside a multi-POI hub, reserve time to return to the basecamp hotel if this ends the day
                    extra_hub_return = return_to_hub_drive if is_multi_poi_hub else 0.0
                    needed_drive = rem_drive + extra_hub_return
                    needed_today = rem_drive + t_visit + extra_hub_return

                    if (
                        needed_drive <= avail_drive
                        and needed_today <= avail_active
                        and needed_today <= avail_time
                    ):
                        total_drive += rem_drive
                        append_drive_trajectory(cur_time, rem_drive, seg_start_geo, t_geo)
                        arr_time = cur_time + rem_drive
                        dep_time = arr_time + t_visit
                        cur_drive += rem_drive
                        cur_visit += t_visit
                        cur_time = dep_time

                        cur_stops.append(
                            DayStop(
                                poi_id=t_id,
                                name=t_name,
                                category=t_cat,
                                geo=t_geo,
                                drive_hours_from_prev=round(rem_drive, 2),
                                arrival_time=_format_hhmm(arr_time),
                                departure_time=_format_hhmm(dep_time),
                                visit_hours=round(t_visit, 2),
                                is_mandatory=t_mand,
                            )
                        )
                        cur_traj.append(
                            TrajectoryPoint(
                                time_str=_format_hhmm(arr_time),
                                lat=t_geo.lat,
                                lon=t_geo.lon,
                                activity="visiting",
                            )
                        )
                        cur_pos_id = t_id
                        cur_pos_geo = t_geo
                        if is_multi_poi_hub:
                            cur_basecamp_hub = hub_label
                            cur_is_hub_trip = idx_in_cluster > 0
                            cur_overnight_label = hub_label
                        else:
                            cur_overnight_label = f"Near {t_name}"
                        break

                    # If we already have activities today and cannot fit this POI, close day
                    if cur_drive + cur_visit > 0.01:
                        if is_multi_poi_hub and idx_in_cluster > 0:
                            # Return to the same basecamp hotel for the night!
                            back_hrs = _estimate_leg_hours(
                                cur_pos_id, f"hub_{hub_anchor.poi_id}", cur_pos_geo, hub_geo, corridor
                            )
                            if cur_time + back_hrs <= latest_arrival_hr:
                                total_drive += back_hrs
                                append_drive_trajectory(cur_time, back_hrs, cur_pos_geo, hub_geo)
                                cur_drive += back_hrs
                                cur_time += back_hrs
                            close_day(hub_geo, hub_label, basecamp_hub=hub_label, is_hub_trip=True)
                            cur_pos_id = f"hub_{hub_anchor.poi_id}"
                            cur_pos_geo = hub_geo
                            seg_start_geo = hub_geo
                            rem_drive = _estimate_leg_hours(cur_pos_id, t_id, cur_pos_geo, t_geo, corridor)
                        else:
                            close_day(cur_pos_geo, cur_overnight_label)
                        continue

                    # Pure multi-day transit leg exceeding daily driving limit
                    max_chunk = min(
                        rem_drive,
                        avail_drive,
                        avail_active,
                        avail_time,
                        pref_drive if rem_drive > max_drive else max_drive,
                    )
                    if max_chunk <= 0.1:
                        close_day(cur_pos_geo, cur_overnight_label)
                        continue

                    frac = max_chunk / rem_drive
                    mid_geo = _interpolate_geo(seg_start_geo, t_geo, frac)
                    total_drive += max_chunk
                    append_drive_trajectory(cur_time, max_chunk, seg_start_geo, mid_geo)
                    cur_drive += max_chunk
                    cur_time += max_chunk
                    rem_drive -= max_chunk
                    seg_start_geo = mid_geo
                    cur_pos_geo = mid_geo
                    cur_overnight_label = f"En route to {t_name}"
                    close_day(mid_geo, cur_overnight_label)

            # After finishing a multi-POI basecamp cluster, if we still have open day time
            # and are overnighting at the hub before leaving tomorrow, keep hub_label intact.

        # Final return leg to origin
        rem_drive = _estimate_leg_hours(cur_pos_id, "origin", cur_pos_geo, origin_geo, corridor)
        seg_start_geo = cur_pos_geo
        while rem_drive > 0.01:
            allowed_active = stretch_limit if stretch_used < max_stretch else std_limit
            avail_time = latest_arrival_hr - cur_time
            avail_active = allowed_active - (cur_drive + cur_visit)
            avail_drive = max_drive - cur_drive

            if rem_drive <= avail_drive and rem_drive <= avail_active and rem_drive <= avail_time:
                total_drive += rem_drive
                append_drive_trajectory(cur_time, rem_drive, seg_start_geo, origin_geo)
                cur_drive += rem_drive
                cur_time += rem_drive
                cur_pos_geo = origin_geo
                cur_overnight_label = intent.origin.name
                rem_drive = 0.0
                break

            if cur_drive + cur_visit > 0.01 and (avail_drive < 1.5 or avail_active < 1.5 or avail_time < 1.5):
                close_day(cur_pos_geo, cur_overnight_label)
                continue

            max_chunk = min(
                rem_drive,
                avail_drive,
                avail_active,
                avail_time,
                pref_drive if (cur_drive == 0 and rem_drive > max_drive) else max_drive,
            )
            if max_chunk <= 0.1:
                close_day(cur_pos_geo, cur_overnight_label)
                continue

            frac = max_chunk / rem_drive
            mid_geo = _interpolate_geo(seg_start_geo, origin_geo, frac)
            total_drive += max_chunk
            append_drive_trajectory(cur_time, max_chunk, seg_start_geo, mid_geo)
            cur_drive += max_chunk
            cur_time += max_chunk
            rem_drive -= max_chunk
            seg_start_geo = mid_geo
            cur_pos_geo = mid_geo
            cur_overnight_label = f"En route to {intent.origin.name}"
            close_day(mid_geo, cur_overnight_label)

        if cur_stops or cur_drive > 0.01:
            close_day(origin_geo, intent.origin.name)

        return days, stretch_used, round(total_drive, 2)

    def _build_underfill_suggestions(
        self, total_days: int, intent: TripIntent
    ) -> tuple[bool, list[str]]:
        """Detect when a packed trip is noticeably shorter than preferred_days and suggest Round N+1 actions."""
        pref = intent.date_window.preferred_days
        if total_days >= max(1, pref - 1):
            return False, []

        cur_radius = intent.corridor_search_radius_miles or 40.0
        next_radius = int(round(cur_radius * 1.75))
        suggestions = [
            (
                f"Trip only fills {total_days} day(s) vs. your preferred {pref} days. "
                f"Run another round with a wider POI search radius: "
                f"`vplan refine --trip-id {intent.trip_id} --radius-miles {next_radius}`"
            ),
            (
                f"Or add a detour anchor/preferred destination to expand the loop: "
                f"`vplan refine --trip-id {intent.trip_id} --add-preferred \"<Park or City>\"`"
            ),
            (
                f"Or shorten the vacation duration to match this route: "
                f"`vplan refine --trip-id {intent.trip_id} --shorten-days {total_days}`"
            ),
        ]
        return True, suggestions

    def solve_one(
        self,
        *,
        corridor: CorridorLoop,
        scored: ScoredPath,
        pois_by_id: dict[str, EvaluatedPOI],
        intent: TripIntent,
    ) -> FeasiblePath:
        """Pack a single path strictly in route order, pruning lowest-value optional POIs if over max_days."""
        raw_pois = [
            pois_by_id[pid]
            for pid in scored.poi_ids
            if pid in pois_by_id and not pois_by_id[pid].is_excluded()
        ]
        ordered_pois = order_pois_along_route(raw_pois, corridor)
        pruned_ids: list[str] = []
        max_days = intent.date_window.max_days

        days, stretch_used, total_drive = self._pack_days(
            ordered_pois=ordered_pois, corridor=corridor, intent=intent
        )

        while len(days) > max_days:
            optional = [
                p
                for p in ordered_pois
                if not p.is_mandatory and not (p.user_override and p.user_override.pinned)
            ]
            if not optional:
                break
            worst = min(
                optional,
                key=lambda p: scored.poi_value_breakdown.get(p.poi_id, 0.0)
                / max(0.5, p.effective_duration()),
            )
            ordered_pois = [p for p in ordered_pois if p.poi_id != worst.poi_id]
            pruned_ids.append(worst.poi_id)
            days, stretch_used, total_drive = self._pack_days(
                ordered_pois=ordered_pois, corridor=corridor, intent=intent
            )

        is_feasible = (
            len(days) <= max_days and stretch_used <= intent.driving_limits.max_stretch_days
        )
        reason = None
        if len(days) > max_days:
            reason = f"Requires {len(days)} days (exceeds max_days={max_days}) even after pruning optional POIs."
        elif stretch_used > intent.driving_limits.max_stretch_days:
            reason = f"Uses {stretch_used} stretch days (exceeds max_stretch_days={intent.driving_limits.max_stretch_days})."

        is_underfilled, suggestions = (
            self._build_underfill_suggestions(len(days), intent) if is_feasible else (False, [])
        )

        temp_corridor = corridor.model_copy(
            update={"poi_ids": [p.poi_id for p in ordered_pois], "baseline_drive_hours": total_drive}
        )
        final_scored = self.reward_engine.score_path(temp_corridor, pois_by_id, intent)

        attach_weather_backups(
            days=days,
            included_poi_ids={p.poi_id for p in ordered_pois},
            pois_by_id=pois_by_id,
            max_drive_minutes=intent.driving_limits.max_poi_to_hotel_drive_minutes,
            best_window=final_scored.best_weather_window,
        )

        return FeasiblePath(
            path_id=corridor.path_id,
            name=corridor.name,
            theme=corridor.theme,
            is_feasible=is_feasible,
            infeasibility_reason=reason,
            is_underfilled=is_underfilled,
            refinement_suggestions=suggestions,
            total_days=len(days),
            stretch_days_used=stretch_used,
            total_drive_hours=total_drive,
            total_distance_miles=corridor.baseline_distance_miles,
            total_visit_hours=final_scored.total_visit_hours,
            effective_entry_fees_usd=final_scored.effective_entry_fees_usd,
            reward_by_window=final_scored.reward_by_window,
            best_weather_window=final_scored.best_weather_window,
            best_reward=final_scored.best_reward,
            included_poi_ids=[p.poi_id for p in ordered_pois],
            pruned_poi_ids=pruned_ids,
            days=days,
            polyline=corridor.polyline,
        )

    def solve_all(
        self,
        *,
        corridors: list[CorridorLoop],
        scored_paths: list[ScoredPath],
        evaluated_pois: list[EvaluatedPOI],
        intent: TripIntent,
        top_k: int = 3,
    ) -> list[FeasiblePath]:
        """Solve all candidate paths, rank feasible ones, and select top K (default 3) for Phase 2."""
        corridors_by_id = {c.path_id: c for c in corridors}
        pois_by_id = {p.poi_id: p for p in evaluated_pois}

        results: list[FeasiblePath] = []
        for sp in scored_paths:
            corr = corridors_by_id.get(sp.path_id)
            if corr is None:
                continue
            results.append(
                self.solve_one(
                    corridor=corr, scored=sp, pois_by_id=pois_by_id, intent=intent
                )
            )

        results.sort(key=lambda fp: (fp.is_feasible, fp.best_reward), reverse=True)

        rank_counter = 0
        for fp in results:
            if fp.is_feasible:
                rank_counter += 1
                fp.rank = rank_counter
                fp.selected_for_phase2 = rank_counter <= max(1, top_k)

        return results

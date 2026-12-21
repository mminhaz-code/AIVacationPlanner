"""Step 5: Deterministic day-packing feasibility solver, trajectory interpolator, and top-K pruning."""

from __future__ import annotations

import math

from geopy.distance import geodesic

from vacation_planner.engines.reward import RewardEngine
from vacation_planner.models.common import GeoPoint
from vacation_planner.models.intent import TripIntent
from vacation_planner.models.path import (
    CorridorLoop,
    DayPlan,
    DayStop,
    FeasiblePath,
    ScoredPath,
    TrajectoryPoint,
)
from vacation_planner.models.poi import EvaluatedPOI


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


class FeasibilitySolver:
    """
    Packs ordered POIs and driving legs into days respecting:
      - Standard active day <= 12h (drive + visit)
      - At most max_stretch_days (2) days up to 14h
      - Daily driving <= max_daily_hours (12h)
      - Hotel arrival <= latest_hotel_arrival (22:00)
    Iteratively prunes lowest-value non-mandatory POIs to fit max_days, then keeps top K paths.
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
        """Pack an ordered POI sequence + return to origin into daily plans."""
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

        def close_day(overnight_geo: GeoPoint, overnight_label: str) -> None:
            nonlocal cur_day_num, cur_time, cur_drive, cur_visit, cur_stops, cur_traj, stretch_used
            active = round(cur_drive + cur_visit, 2)
            is_stretch = active > std_limit
            if is_stretch:
                stretch_used += 1
            cur_traj.append(
                TrajectoryPoint(
                    time_str=_format_hhmm(min(cur_time, latest_arrival_hr)),
                    lat=overnight_geo.lat,
                    lon=overnight_geo.lon,
                    activity="overnight",
                )
            )
            days.append(
                DayPlan(
                    day_number=cur_day_num,
                    start_time=_format_hhmm(day_start_hr),
                    end_time=_format_hhmm(min(cur_time, latest_arrival_hr)),
                    drive_hours=round(cur_drive, 2),
                    visit_hours=round(cur_visit, 2),
                    active_hours=active,
                    is_stretch_day=is_stretch,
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

        def append_drive_trajectory(
            start_hr: float, duration_hr: float, start_geo: GeoPoint, end_geo: GeoPoint
        ) -> None:
            steps = max(1, int(math.ceil(duration_hr / 0.5)))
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

        # Build target sequence: all POIs followed by return leg to origin
        targets: list[tuple[str, str, str, GeoPoint, float, bool]] = [
            (
                p.poi_id,
                p.name,
                p.category,
                p.geo,
                p.effective_duration(),
                p.is_mandatory,
            )
            for p in ordered_pois
        ]
        targets.append(("origin", intent.origin.name, "origin", origin_geo, 0.0, True))

        for t_id, t_name, t_cat, t_geo, t_visit, t_mand in targets:
            rem_drive = _estimate_leg_hours(cur_pos_id, t_id, cur_pos_geo, t_geo, corridor)
            total_drive += rem_drive
            seg_start_geo = cur_pos_geo

            # Handle multi-day transit legs if a single leg exceeds max_drive
            while rem_drive > 0.01:
                allowed_active = stretch_limit if stretch_used < max_stretch else std_limit
                avail_time = latest_arrival_hr - cur_time
                avail_active = allowed_active - (cur_drive + cur_visit)
                avail_drive = max_drive - cur_drive

                # Can we finish this leg AND visit the stop today?
                needed_today = rem_drive + t_visit
                if (
                    rem_drive <= avail_drive
                    and needed_today <= avail_active
                    and needed_today <= avail_time
                ):
                    append_drive_trajectory(cur_time, rem_drive, seg_start_geo, t_geo)
                    arr_time = cur_time + rem_drive
                    dep_time = arr_time + t_visit
                    cur_drive += rem_drive
                    cur_visit += t_visit
                    cur_time = dep_time

                    if t_id != "origin":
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
                    cur_overnight_label = f"Near {t_name}" if t_id != "origin" else intent.origin.name
                    rem_drive = 0.0
                    break

                # Otherwise, if we already did activities today and cannot fit even a reasonable drive chunk,
                # close out today first and start fresh tomorrow.
                if cur_drive + cur_visit > 0.01 and (
                    rem_drive <= max_drive and (avail_drive < 1.5 or avail_active < 1.5 or avail_time < 1.5)
                ):
                    close_day(cur_pos_geo, cur_overnight_label)
                    continue

                # Drive a chunk toward the next stop (prefer <= pref_drive when splitting a pure transit leg)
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
                mid_geo = _interpolate_geo(seg_start_geo, t_geo, frac)
                append_drive_trajectory(cur_time, max_chunk, seg_start_geo, mid_geo)
                cur_drive += max_chunk
                cur_time += max_chunk
                rem_drive -= max_chunk
                seg_start_geo = mid_geo
                cur_pos_geo = mid_geo
                cur_overnight_label = f"En route to {t_name}"
                close_day(mid_geo, cur_overnight_label)

        if cur_stops or cur_drive > 0.01:
            close_day(origin_geo, intent.origin.name)

        return days, stretch_used, round(total_drive, 2)

    def solve_one(
        self,
        *,
        corridor: CorridorLoop,
        scored: ScoredPath,
        pois_by_id: dict[str, EvaluatedPOI],
        intent: TripIntent,
    ) -> FeasiblePath:
        """Pack a single path, iteratively pruning lowest-value optional POIs to fit max_days."""
        ordered_pois = [
            pois_by_id[pid]
            for pid in scored.poi_ids
            if pid in pois_by_id and not pois_by_id[pid].is_excluded()
        ]
        pruned_ids: list[str] = []
        max_days = intent.date_window.max_days

        days, stretch_used, total_drive = self._pack_days(
            ordered_pois=ordered_pois, corridor=corridor, intent=intent
        )

        # Iteratively prune lowest value-density optional POI if trip exceeds max_days
        while len(days) > max_days:
            optional = [
                p for p in ordered_pois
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

        # Recompute final reward & visit hours for the surviving POI set
        temp_corridor = corridor.model_copy(
            update={"poi_ids": [p.poi_id for p in ordered_pois], "baseline_drive_hours": total_drive}
        )
        final_scored = self.reward_engine.score_path(temp_corridor, pois_by_id, intent)

        return FeasiblePath(
            path_id=corridor.path_id,
            name=corridor.name,
            theme=corridor.theme,
            is_feasible=is_feasible,
            infeasibility_reason=reason,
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

        # Sort feasible paths first by descending best_reward, then infeasible paths
        results.sort(key=lambda fp: (fp.is_feasible, fp.best_reward), reverse=True)

        rank_counter = 0
        for fp in results:
            if fp.is_feasible:
                rank_counter += 1
                fp.rank = rank_counter
                fp.selected_for_phase2 = rank_counter <= max(1, top_k)

        return results

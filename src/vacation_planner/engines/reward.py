"""Step 4: Deterministic RewardEngine scoring paths across weather sub-windows."""

from __future__ import annotations

from vacation_planner.models.intent import TripIntent
from vacation_planner.models.path import CorridorLoop, ScoredPath
from vacation_planner.models.poi import EvaluatedPOI


class RewardEngine:
    """Computes deterministic path rewards incorporating wow, duration, novelty, preferences, and weather."""

    @staticmethod
    def _weather_multiplier(poi: EvaluatedPOI, window_label: str, weather_weight: float) -> float:
        if not poi.weather_profile or window_label not in poi.weather_profile.windows:
            return 1.0
        suitability = poi.weather_profile.windows[window_label].suitability_score
        return (1.0 - weather_weight) + (weather_weight * suitability)

    def score_poi(self, poi: EvaluatedPOI, window_label: str, intent: TripIntent) -> float:
        if poi.is_excluded():
            return 0.0
        wx_mult = self._weather_multiplier(poi, window_label, intent.scoring_weights.weather_weight)
        return (
            poi.effective_wow()
            * poi.effective_duration()
            * poi.effective_novelty()
            * poi.priority_boost
            * wx_mult
        )

    def score_path(
        self,
        corridor: CorridorLoop,
        pois_by_id: dict[str, EvaluatedPOI],
        intent: TripIntent,
    ) -> ScoredPath:
        window_labels = [w.label for w in intent.weather_sub_windows] or ["default"]
        active_pois = [
            pois_by_id[pid]
            for pid in corridor.poi_ids
            if pid in pois_by_id and not pois_by_id[pid].is_excluded()
        ]

        total_visit = round(sum(p.effective_duration() for p in active_pois), 2)
        total_fees = round(sum(p.effective_fee_usd for p in active_pois), 2)
        drive_pen = intent.scoring_weights.drive_penalty_per_hour * corridor.baseline_drive_hours

        reward_by_window: dict[str, float] = {}
        for wl in window_labels:
            poi_sum = sum(self.score_poi(p, wl, intent) for p in active_pois)
            reward_by_window[wl] = round(poi_sum - drive_pen, 2)

        best_window = max(reward_by_window, key=lambda k: reward_by_window[k])
        best_reward = reward_by_window[best_window]

        breakdown = {
            p.poi_id: round(self.score_poi(p, best_window, intent), 2) for p in active_pois
        }

        return ScoredPath(
            path_id=corridor.path_id,
            name=corridor.name,
            theme=corridor.theme,
            poi_ids=[p.poi_id for p in active_pois],
            total_drive_hours=corridor.baseline_drive_hours,
            total_distance_miles=corridor.baseline_distance_miles,
            total_visit_hours=total_visit,
            effective_entry_fees_usd=total_fees,
            reward_by_window=reward_by_window,
            best_weather_window=best_window,
            best_reward=best_reward,
            poi_value_breakdown=breakdown,
        )

    def score_all(
        self,
        corridors: list[CorridorLoop],
        evaluated_pois: list[EvaluatedPOI],
        intent: TripIntent,
    ) -> list[ScoredPath]:
        pois_by_id = {p.poi_id: p for p in evaluated_pois}
        scored = [self.score_path(c, pois_by_id, intent) for c in corridors]
        scored.sort(key=lambda sp: sp.best_reward, reverse=True)
        return scored

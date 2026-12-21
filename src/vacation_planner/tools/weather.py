"""Open-Meteo Historical Weather API client (zero login, zero API key) and suitability scorer."""

from __future__ import annotations

from datetime import date
import logging
from typing import Any

import httpx

from vacation_planner.models.common import GeoPoint, SubWindow
from vacation_planner.models.weather import POIWeatherProfile, WeatherWindowStats
from vacation_planner.storage.sqlite_store import SQLiteStore

logger = logging.getLogger(__name__)

# WMO weather codes indicating thunderstorm activity
THUNDERSTORM_CODES = {95, 96, 99}
INDOOR_CATEGORIES = {"museum", "architecture"}


def cluster_key_for_point(geo: GeoPoint, grid_deg: float = 0.4) -> str:
    """Snap coordinates to a ~25-mile grid cell to share weather calls across nearby POIs."""
    lat_b = round(round(geo.lat / grid_deg) * grid_deg, 2)
    lon_b = round(round(geo.lon / grid_deg) * grid_deg, 2)
    return f"{lat_b:.2f},{lon_b:.2f}"


def compute_weather_suitability(
    *,
    window_label: str,
    category: str,
    years_sampled: int,
    highs_f: list[float],
    lows_f: list[float],
    precip_mm: list[float],
    weather_codes: list[int],
) -> WeatherWindowStats:
    """Deterministically score historical weather suitability for a POI category."""
    n = max(1, len(highs_f))
    avg_high = sum(highs_f) / n
    avg_low = sum(lows_f) / max(1, len(lows_f))
    pct_rainy = sum(1 for p in precip_mm if p >= 2.5) / max(1, len(precip_mm))
    pct_extreme_heat = sum(1 for h in highs_f if h >= 95.0) / n
    pct_storms = sum(1 for c in weather_codes if c in THUNDERSTORM_CODES) / max(1, len(weather_codes))

    if category.lower() in INDOOR_CATEGORIES:
        # Indoor venues are largely unaffected by summer heat or light rain
        score = max(0.90, min(1.0, 1.0 - 0.08 * pct_storms - 0.04 * pct_rainy))
        advisory = f"Indoor-friendly ({avg_high:.0f}°F avg high)."
    else:
        heat_pen = min(0.30, max(0.0, (avg_high - 88.0) * 0.02)) + (0.15 * pct_extreme_heat)
        rain_pen = (0.25 * pct_rainy) + (0.20 * pct_storms)
        score = max(0.40, min(1.0, 1.0 - heat_pen - rain_pen))

        notes: list[str] = []
        if avg_high >= 93.0 or pct_extreme_heat >= 0.35:
            notes.append(f"Hot afternoons (avg {avg_high:.0f}°F); schedule hikes before 10 AM")
        elif avg_high <= 55.0:
            notes.append(f"Cool highs (avg {avg_high:.0f}°F); pack warm layers")
        if pct_storms >= 0.20:
            notes.append(f"Afternoon thunderstorm risk ({pct_storms * 100:.0f}% of days)")
        elif pct_rainy >= 0.30:
            notes.append(f"Frequent rain ({pct_rainy * 100:.0f}% of days)")
        if not notes:
            notes.append(f"Pleasant outdoor weather (avg {avg_high:.0f}°F / {avg_low:.0f}°F)")
        advisory = "; ".join(notes) + "."

    return WeatherWindowStats(
        window_label=window_label,
        years_sampled=years_sampled,
        avg_high_f=round(avg_high, 1),
        avg_low_f=round(avg_low, 1),
        pct_rainy_days=round(pct_rainy, 3),
        pct_extreme_heat_days=round(pct_extreme_heat, 3),
        pct_thunderstorm_days=round(pct_storms, 3),
        suitability_score=round(score, 3),
        advisory=advisory,
    )


class OpenMeteoClient:
    """Fetches multi-year historical daily weather normals from Open-Meteo Archive API."""

    ARCHIVE_URL = "https://archive-api.open-meteo.com/v1/archive"
    TTL_SECONDS = 30 * 86400

    def __init__(
        self,
        store: SQLiteStore,
        years: int = 5,
        reference_latest_year: int | None = None,
        http_client: httpx.Client | None = None,
    ) -> None:
        self.store = store
        self.years = years
        self.reference_latest_year = reference_latest_year
        self._http = http_client or httpx.Client(timeout=25.0)

    def _historical_years(self, target_year: int) -> list[int]:
        latest = self.reference_latest_year or min(target_year - 1, date.today().year - 1)
        return [latest - offset for offset in range(self.years)]

    def _fetch_year_range(
        self, lat: float, lon: float, start_d: date, end_d: date
    ) -> dict[str, Any] | None:
        params = {
            "latitude": round(lat, 2),
            "longitude": round(lon, 2),
            "start_date": start_d.isoformat(),
            "end_date": end_d.isoformat(),
            "daily": "temperature_2m_max,temperature_2m_min,precipitation_sum,weather_code",
            "temperature_unit": "fahrenheit",
            "timezone": "auto",
        }
        cached = self.store.get_api_cache("open_meteo", params)
        if cached is not None:
            return cached

        try:
            resp = self._http.get(self.ARCHIVE_URL, params=params)
            resp.raise_for_status()
            data = resp.json()
            self.store.set_api_cache("open_meteo", params, data, ttl_seconds=self.TTL_SECONDS)
            return data
        except Exception as exc:
            logger.warning("Open-Meteo fetch failed for (%s, %s): %s", lat, lon, exc)
            return None

    def get_poi_weather_profile(
        self,
        geo: GeoPoint,
        category: str,
        sub_windows: list[SubWindow],
    ) -> POIWeatherProfile:
        """Fetch historical normals for all sub-windows and compute suitability."""
        ckey = cluster_key_for_point(geo)
        if not sub_windows:
            return POIWeatherProfile(cluster_key=ckey)

        overall_start = min(w.start for w in sub_windows)
        overall_end = max(w.end for w in sub_windows)
        hist_years = self._historical_years(overall_start.year)

        # Bucket daily observations by (month, day)
        by_md: dict[tuple[int, int], list[tuple[float, float, float, int]]] = {}
        years_ok = 0

        for yr in hist_years:
            try:
                y_start = overall_start.replace(year=yr)
                y_end = overall_end.replace(year=yr)
            except ValueError:
                # Handle Feb 29 safely
                y_start = date(yr, overall_start.month, min(overall_start.day, 28))
                y_end = date(yr, overall_end.month, min(overall_end.day, 28))

            data = self._fetch_year_range(geo.lat, geo.lon, y_start, y_end)
            if not data or "daily" not in data:
                continue

            daily = data["daily"]
            times = daily.get("time") or []
            tmaxs = daily.get("temperature_2m_max") or []
            tmins = daily.get("temperature_2m_min") or []
            precs = daily.get("precipitation_sum") or []
            codes = daily.get("weather_code") or []

            if times:
                years_ok += 1
            for i, dt_str in enumerate(times):
                try:
                    dt = date.fromisoformat(dt_str)
                    hi = float(tmaxs[i]) if tmaxs[i] is not None else 75.0
                    lo = float(tmins[i]) if tmins[i] is not None else 50.0
                    pr = float(precs[i]) if precs[i] is not None else 0.0
                    wc = int(codes[i]) if codes[i] is not None else 0
                    by_md.setdefault((dt.month, dt.day), []).append((hi, lo, pr, wc))
                except (IndexError, ValueError, TypeError):
                    continue

        windows_out: dict[str, WeatherWindowStats] = {}
        for sw in sub_windows:
            highs: list[float] = []
            lows: list[float] = []
            precs: list[float] = []
            codes: list[int] = []

            cur = sw.start
            while cur <= sw.end:
                for hi, lo, pr, wc in by_md.get((cur.month, cur.day), []):
                    highs.append(hi)
                    lows.append(lo)
                    precs.append(pr)
                    codes.append(wc)
                cur = date.fromordinal(cur.toordinal() + 1)

            if not highs:
                # Graceful neutral fallback if archive unreachable
                windows_out[sw.label] = WeatherWindowStats(
                    window_label=sw.label,
                    years_sampled=1,
                    avg_high_f=78.0,
                    avg_low_f=52.0,
                    pct_rainy_days=0.15,
                    pct_extreme_heat_days=0.0,
                    pct_thunderstorm_days=0.05,
                    suitability_score=0.85,
                    advisory="Historical weather unavailable; neutral baseline applied.",
                )
            else:
                windows_out[sw.label] = compute_weather_suitability(
                    window_label=sw.label,
                    category=category,
                    years_sampled=max(1, years_ok),
                    highs_f=highs,
                    lows_f=lows,
                    precip_mm=precs,
                    weather_codes=codes,
                )

        best_label = max(
            windows_out.keys(),
            key=lambda lbl: windows_out[lbl].suitability_score,
        )
        return POIWeatherProfile(
            cluster_key=ckey,
            windows=windows_out,
            best_window_label=best_label,
        )

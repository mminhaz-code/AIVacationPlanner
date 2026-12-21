"""Unit tests for Open-Meteo historical weather aggregation and category suitability."""

from __future__ import annotations

from datetime import date, timedelta

import httpx
import respx

from vacation_planner.models.common import GeoPoint, SubWindow
from vacation_planner.storage.sqlite_store import SQLiteStore
from vacation_planner.tools.weather import OpenMeteoClient, compute_weather_suitability


def test_outdoor_vs_indoor_suitability_scoring() -> None:
    # Desert park in early August: 99°F avg high, 80% extreme heat days
    desert_stats = compute_weather_suitability(
        window_label="early_aug",
        category="national_park",
        years_sampled=5,
        highs_f=[100.0, 99.0, 98.0, 101.0, 97.0],
        lows_f=[70.0, 69.0, 68.0, 71.0, 67.0],
        precip_mm=[0.0, 0.0, 0.0, 0.0, 0.0],
        weather_codes=[0, 0, 1, 0, 0],
    )
    assert desert_stats.suitability_score < 0.70
    assert "before 10 AM" in desert_stats.advisory

    # Indoor museum under identical heat: unaffected (>= 0.90)
    museum_stats = compute_weather_suitability(
        window_label="early_aug",
        category="museum",
        years_sampled=5,
        highs_f=[100.0, 99.0, 98.0, 101.0, 97.0],
        lows_f=[70.0, 69.0, 68.0, 71.0, 67.0],
        precip_mm=[0.0, 0.0, 0.0, 0.0, 0.0],
        weather_codes=[0, 0, 1, 0, 0],
    )
    assert museum_stats.suitability_score >= 0.95


@respx.mock
def test_open_meteo_early_vs_late_august_comparison() -> None:
    store = SQLiteStore(":memory:")
    client = OpenMeteoClient(store=store, years=2, reference_latest_year=2025)

    sub_windows = [
        SubWindow(label="early_aug", start=date(2026, 8, 1), end=date(2026, 8, 10)),
        SubWindow(label="late_aug", start=date(2026, 8, 21), end=date(2026, 8, 31)),
    ]

    def meteo_handler(request: httpx.Request) -> httpx.Response:
        start_s = request.url.params["start_date"]
        yr = int(start_s.split("-")[0])
        times, tmax, tmin, prec, codes = [], [], [], [], []
        cur = date(yr, 8, 1)
        while cur <= date(yr, 8, 31):
            times.append(cur.isoformat())
            # Early August hotter (99F), Late August cooler (86F)
            if cur.day <= 10:
                tmax.append(99.0)
                tmin.append(70.0)
            else:
                tmax.append(86.0)
                tmin.append(58.0)
            prec.append(0.0)
            codes.append(0)
            cur += timedelta(days=1)
        return httpx.Response(
            200,
            json={
                "daily": {
                    "time": times,
                    "temperature_2m_max": tmax,
                    "temperature_2m_min": tmin,
                    "precipitation_sum": prec,
                    "weather_code": codes,
                }
            },
        )

    respx.get("https://archive-api.open-meteo.com/v1/archive").mock(side_effect=meteo_handler)

    profile = client.get_poi_weather_profile(
        geo=GeoPoint(lat=38.73, lon=-109.59),
        category="national_park",
        sub_windows=sub_windows,
    )
    assert profile.best_window_label == "late_aug"
    assert profile.windows["late_aug"].suitability_score > profile.windows["early_aug"].suitability_score
    assert profile.windows["early_aug"].avg_high_f == 99.0
    assert profile.windows["late_aug"].avg_high_f == 86.0

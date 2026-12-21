"""Cached zero-login Nominatim geocoder with polite 1 req/sec rate limiting."""

from __future__ import annotations

import time

import httpx

from vacation_planner.models.common import GeoPoint
from vacation_planner.storage.sqlite_store import SQLiteStore


class NominatimGeocoder:
    """Geocodes place names via OpenStreetMap Nominatim (zero login, cached in SQLite)."""

    BASE_URL = "https://nominatim.openstreetmap.org/search"
    TTL_SECONDS = 90 * 86400

    def __init__(
        self,
        store: SQLiteStore,
        http_client: httpx.Client | None = None,
        disable_sleep: bool = False,
    ) -> None:
        self.store = store
        self._http = http_client or httpx.Client(
            timeout=20.0,
            headers={"User-Agent": "AIVacationPlanner/0.1 (personal road-trip planner)"},
        )
        self._disable_sleep = disable_sleep
        self._last_call = 0.0

    def geocode(self, query: str) -> tuple[GeoPoint, str | None] | None:
        """Return (GeoPoint, state_code_or_none) for a place name."""
        norm = query.strip().lower()
        cached = self.store.get_api_cache("nominatim", {"q": norm})
        if cached is not None:
            if not cached:
                return None
            return GeoPoint(lat=cached["lat"], lon=cached["lon"]), cached.get("state_code")

        if not self._disable_sleep:
            elapsed = time.monotonic() - self._last_call
            if elapsed < 1.05:
                time.sleep(1.05 - elapsed)
            self._last_call = time.monotonic()

        resp = self._http.get(
            self.BASE_URL,
            params={"q": query, "format": "json", "limit": 1, "addressdetails": 1},
        )
        resp.raise_for_status()
        results = resp.json()
        if not results:
            self.store.set_api_cache("nominatim", {"q": norm}, {}, ttl_seconds=self.TTL_SECONDS)
            return None

        top = results[0]
        lat = float(top["lat"])
        lon = float(top["lon"])
        address = top.get("address") or {}
        iso_sub = str(address.get("ISO3166-2-lvl4") or "")
        state_code = iso_sub.split("-")[-1] if "-" in iso_sub else None

        self.store.set_api_cache(
            "nominatim",
            {"q": norm},
            {"lat": lat, "lon": lon, "state_code": state_code},
            ttl_seconds=self.TTL_SECONDS,
        )
        return GeoPoint(lat=lat, lon=lon), state_code

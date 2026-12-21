"""Road-network routing providers (OSRM zero-login default + Geoapify Google-login upgrade)."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Protocol

import httpx
from geopy.distance import geodesic

from vacation_planner.models.common import GeoPoint
from vacation_planner.storage.sqlite_store import SQLiteStore


@dataclass
class RouteResult:
    """Road route summary between an ordered sequence of waypoints."""

    duration_hours: float
    distance_miles: float
    polyline: list[tuple[float, float]]  # (lat, lon)


class RoutingProvider(Protocol):
    """Protocol for road-network routing and drive-time matrices."""

    def route(self, waypoints: list[GeoPoint]) -> RouteResult: ...

    def duration_matrix_hours(self, points: list[GeoPoint]) -> list[list[float]]: ...


def _haversine_fallback_route(waypoints: list[GeoPoint]) -> RouteResult:
    """Fallback estimate if routing API is unreachable (1.22x road circuity, 55 mph avg)."""
    total_miles = 0.0
    poly: list[tuple[float, float]] = [(p.lat, p.lon) for p in waypoints]
    for a, b in zip(waypoints, waypoints[1:]):
        total_miles += geodesic((a.lat, a.lon), (b.lat, b.lon)).miles * 1.22
    return RouteResult(
        duration_hours=round(total_miles / 55.0, 2),
        distance_miles=round(total_miles, 1),
        polyline=poly,
    )


class OSRMProvider:
    """Zero-login OSRM routing client (public demo or local Docker OSRM)."""

    TTL_SECONDS = 30 * 86400

    def __init__(
        self,
        store: SQLiteStore,
        base_url: str = "https://router.project-osrm.org",
        http_client: httpx.Client | None = None,
    ) -> None:
        self.store = store
        self.base_url = base_url.rstrip("/")
        self._http = http_client or httpx.Client(timeout=30.0)

    @staticmethod
    def _coords_str(points: list[GeoPoint]) -> str:
        return ";".join(f"{p.lon:.5f},{p.lat:.5f}" for p in points)

    def route(self, waypoints: list[GeoPoint]) -> RouteResult:
        if len(waypoints) < 2:
            return RouteResult(0.0, 0.0, [(p.lat, p.lon) for p in waypoints])

        coord_str = self._coords_str(waypoints)
        cached = self.store.get_api_cache("osrm_route", {"coords": coord_str})
        if cached is not None:
            return RouteResult(
                duration_hours=cached["duration_hours"],
                distance_miles=cached["distance_miles"],
                polyline=[tuple(pt) for pt in cached["polyline"]],
            )

        try:
            resp = self._http.get(
                f"{self.base_url}/route/v1/driving/{coord_str}",
                params={"overview": "simplified", "geometries": "geojson"},
            )
            resp.raise_for_status()
            data = resp.json()
            route0 = data["routes"][0]
            duration_hrs = round(float(route0["duration"]) / 3600.0, 2)
            distance_mi = round(float(route0["distance"]) / 1609.344, 1)
            coords = route0["geometry"]["coordinates"]
            polyline = [(float(lat), float(lon)) for lon, lat in coords]
            result = RouteResult(duration_hrs, distance_mi, polyline)
            self.store.set_api_cache(
                "osrm_route",
                {"coords": coord_str},
                {
                    "duration_hours": result.duration_hours,
                    "distance_miles": result.distance_miles,
                    "polyline": result.polyline,
                },
                ttl_seconds=self.TTL_SECONDS,
            )
            return result
        except Exception:
            return _haversine_fallback_route(waypoints)

    def duration_matrix_hours(self, points: list[GeoPoint]) -> list[list[float]]:
        n = len(points)
        if n == 0:
            return []
        if n == 1:
            return [[0.0]]

        coord_str = self._coords_str(points)
        cached = self.store.get_api_cache("osrm_table", {"coords": coord_str})
        if cached is not None:
            return cached

        try:
            resp = self._http.get(
                f"{self.base_url}/table/v1/driving/{coord_str}",
                params={"annotations": "duration"},
            )
            resp.raise_for_status()
            data = resp.json()
            durations = data.get("durations") or []
            matrix: list[list[float]] = []
            for i in range(n):
                row: list[float] = []
                for j in range(n):
                    val = durations[i][j] if i < len(durations) and j < len(durations[i]) else None
                    if val is None:
                        d_mi = geodesic((points[i].lat, points[i].lon), (points[j].lat, points[j].lon)).miles * 1.22
                        row.append(round(d_mi / 55.0, 2))
                    else:
                        row.append(round(float(val) / 3600.0, 2))
                matrix.append(row)
            self.store.set_api_cache(
                "osrm_table", {"coords": coord_str}, matrix, ttl_seconds=self.TTL_SECONDS
            )
            return matrix
        except Exception:
            matrix = []
            for i in range(n):
                row = []
                for j in range(n):
                    if i == j:
                        row.append(0.0)
                    else:
                        d_mi = geodesic((points[i].lat, points[i].lon), (points[j].lat, points[j].lon)).miles * 1.22
                        row.append(round(d_mi / 55.0, 2))
                matrix.append(row)
            return matrix


class GeoapifyProvider:
    """Geoapify Routing API provider (Sign in with Google, 3,000 req/day free)."""

    BASE_URL = "https://api.geoapify.com/v1"
    TTL_SECONDS = 30 * 86400

    def __init__(
        self,
        store: SQLiteStore,
        api_key: str,
        http_client: httpx.Client | None = None,
    ) -> None:
        self.store = store
        self.api_key = api_key
        self._http = http_client or httpx.Client(timeout=30.0)

    def route(self, waypoints: list[GeoPoint]) -> RouteResult:
        if len(waypoints) < 2:
            return RouteResult(0.0, 0.0, [(p.lat, p.lon) for p in waypoints])

        wp_str = "|".join(f"{p.lat:.5f},{p.lon:.5f}" for p in waypoints)
        cached = self.store.get_api_cache("geoapify_route", {"waypoints": wp_str})
        if cached is not None:
            return RouteResult(
                duration_hours=cached["duration_hours"],
                distance_miles=cached["distance_miles"],
                polyline=[tuple(pt) for pt in cached["polyline"]],
            )

        try:
            resp = self._http.get(
                f"{self.BASE_URL}/routing",
                params={"waypoints": wp_str, "mode": "drive", "apiKey": self.api_key},
            )
            resp.raise_for_status()
            data = resp.json()
            feat = data["features"][0]
            props = feat["properties"]
            duration_hrs = round(float(props["time"]) / 3600.0, 2)
            distance_mi = round(float(props["distance"]) / 1609.344, 1)
            coords = feat["geometry"]["coordinates"]
            # MultiLineString -> flatten
            polyline: list[tuple[float, float]] = []
            for seg in coords:
                for lon, lat in seg:
                    polyline.append((float(lat), float(lon)))
            # Downsample polyline to ~250 points for compact JSON
            if len(polyline) > 250:
                step = max(1, math.ceil(len(polyline) / 250))
                polyline = polyline[::step] + [polyline[-1]]

            result = RouteResult(duration_hrs, distance_mi, polyline)
            self.store.set_api_cache(
                "geoapify_route",
                {"waypoints": wp_str},
                {
                    "duration_hours": result.duration_hours,
                    "distance_miles": result.distance_miles,
                    "polyline": result.polyline,
                },
                ttl_seconds=self.TTL_SECONDS,
            )
            return result
        except Exception:
            return _haversine_fallback_route(waypoints)

    def duration_matrix_hours(self, points: list[GeoPoint]) -> list[list[float]]:
        n = len(points)
        if n == 0:
            return []
        if n == 1:
            return [[0.0]]

        key_coords = [(round(p.lat, 4), round(p.lon, 4)) for p in points]
        cached = self.store.get_api_cache("geoapify_matrix", {"pts": key_coords})
        if cached is not None:
            return cached

        body = {
            "mode": "drive",
            "sources": [{"location": [p.lon, p.lat]} for p in points],
            "targets": [{"location": [p.lon, p.lat]} for p in points],
        }
        try:
            resp = self._http.post(
                f"{self.BASE_URL}/routematrix",
                params={"apiKey": self.api_key},
                json=body,
            )
            resp.raise_for_status()
            data = resp.json()
            sources_to_targets = data.get("sources_to_targets") or []
            matrix: list[list[float]] = []
            for i in range(n):
                row: list[float] = []
                for j in range(n):
                    cell = sources_to_targets[i][j]
                    t_sec = cell.get("time")
                    if t_sec is None:
                        d_mi = geodesic((points[i].lat, points[i].lon), (points[j].lat, points[j].lon)).miles * 1.22
                        row.append(round(d_mi / 55.0, 2))
                    else:
                        row.append(round(float(t_sec) / 3600.0, 2))
                matrix.append(row)
            self.store.set_api_cache(
                "geoapify_matrix", {"pts": key_coords}, matrix, ttl_seconds=self.TTL_SECONDS
            )
            return matrix
        except Exception:
            return OSRMProvider(self.store).duration_matrix_hours(points)

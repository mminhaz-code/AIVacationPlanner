"""Generic US (50 states + DC) and Canada (13 provinces/territories) region detection for road corridors."""

from __future__ import annotations

from vacation_planner.models.common import GeoPoint

# Bounding boxes: (min_lat, max_lat, min_lon, max_lon)
US_STATE_BOXES: dict[str, tuple[float, float, float, float]] = {
    "AL": (30.14, 35.01, -88.47, -84.89),
    "AK": (51.21, 71.39, -179.15, -129.98),
    "AZ": (31.33, 37.00, -114.82, -109.04),
    "AR": (33.00, 36.50, -94.62, -89.64),
    "CA": (32.53, 42.01, -124.48, -114.13),
    "CO": (36.99, 41.00, -109.06, -102.04),
    "CT": (40.95, 42.05, -73.73, -71.79),
    "DE": (38.45, 39.84, -75.79, -75.05),
    "DC": (38.79, 38.99, -77.12, -76.91),
    "FL": (24.40, 31.00, -87.63, -80.03),
    "GA": (30.36, 35.00, -85.61, -80.75),
    "HI": (18.91, 22.24, -160.25, -154.81),
    "ID": (41.99, 49.00, -117.24, -111.04),
    "IL": (36.97, 42.51, -91.51, -87.02),
    "IN": (37.77, 41.76, -88.10, -84.78),
    "IA": (40.38, 43.50, -96.64, -90.14),
    "KS": (36.99, 40.00, -102.05, -94.59),
    "KY": (36.50, 39.15, -89.57, -81.96),
    "LA": (28.93, 33.02, -94.04, -88.82),
    "ME": (42.98, 47.46, -71.08, -66.95),
    "MD": (37.89, 39.72, -79.49, -75.05),
    "MA": (41.24, 42.89, -73.51, -69.93),
    "MI": (41.70, 48.31, -90.42, -82.12),
    "MN": (43.50, 49.38, -97.24, -89.49),
    "MS": (30.17, 35.00, -91.66, -88.10),
    "MO": (35.99, 40.61, -95.77, -89.10),
    "MT": (44.36, 49.00, -116.05, -104.04),
    "NE": (40.00, 43.00, -104.05, -95.31),
    "NV": (35.00, 42.00, -120.01, -114.04),
    "NH": (42.70, 45.31, -72.56, -70.61),
    "NJ": (38.93, 41.36, -75.56, -73.89),
    "NM": (31.33, 37.00, -109.05, -103.00),
    "NY": (40.50, 45.02, -79.76, -71.86),
    "NC": (33.84, 36.59, -84.32, -75.46),
    "ND": (45.94, 49.00, -104.05, -96.55),
    "OH": (38.40, 42.33, -84.82, -80.52),
    "OK": (33.62, 37.00, -103.00, -94.43),
    "OR": (41.99, 46.29, -124.57, -116.46),
    "PA": (39.72, 42.27, -80.52, -74.69),
    "RI": (41.15, 42.02, -71.86, -71.12),
    "SC": (32.03, 35.22, -83.35, -78.54),
    "SD": (42.48, 45.95, -104.06, -96.44),
    "TN": (34.98, 36.68, -90.31, -81.65),
    "TX": (25.84, 36.50, -106.65, -93.51),
    "UT": (37.00, 42.00, -114.05, -109.04),
    "VT": (42.73, 45.02, -73.44, -71.46),
    "VA": (36.54, 39.47, -83.68, -75.24),
    "WA": (45.54, 49.00, -124.85, -116.92),
    "WV": (37.20, 40.64, -82.64, -77.72),
    "WI": (42.49, 47.08, -92.89, -86.25),
    "WY": (41.00, 45.01, -111.06, -104.05),
}

CANADA_PROVINCE_BOXES: dict[str, tuple[float, float, float, float]] = {
    "AB": (49.00, 60.00, -120.00, -110.00),
    "BC": (48.30, 60.00, -139.06, -114.05),
    "MB": (49.00, 60.00, -102.00, -88.90),
    "NB": (44.60, 48.07, -69.06, -63.77),
    "NL": (46.61, 60.38, -67.80, -52.62),
    "NS": (43.42, 47.04, -66.33, -59.68),
    "NT": (60.00, 78.76, -136.45, -102.00),
    "NU": (51.70, 83.11, -120.40, -61.20),
    "ON": (41.68, 56.86, -95.15, -74.34),
    "PE": (45.95, 47.06, -64.42, -61.97),
    "QC": (44.99, 62.59, -79.76, -57.10),
    "SK": (49.00, 60.00, -110.00, -101.36),
    "YT": (60.00, 69.65, -141.00, -123.81),
}

ALL_NA_REGION_BOXES: dict[str, tuple[float, float, float, float]] = {
    **US_STATE_BOXES,
    **CANADA_PROVINCE_BOXES,
}


def detect_regions_along_points(
    points: list[GeoPoint] | list[tuple[float, float]],
    buffer_deg: float = 0.75,
    us_only: bool = False,
) -> list[str]:
    """
    Dynamically detect US states (and Canadian provinces if us_only=False) intersected
    by a list of coordinates or polyline vertices, buffered by `buffer_deg` (~50 mi default).
    """
    boxes = US_STATE_BOXES if us_only else ALL_NA_REGION_BOXES
    coords: list[tuple[float, float]] = [
        (p.lat, p.lon) if isinstance(p, GeoPoint) else (float(p[0]), float(p[1]))
        for p in points
    ]
    if not coords:
        return []

    # Sample evenly so large polylines stay fast
    step = max(1, len(coords) // 80)
    sampled = coords[::step] + [coords[-1]]

    found: set[str] = set()
    for lat, lon in sampled:
        for code, (min_lat, max_lat, min_lon, max_lon) in boxes.items():
            if (min_lat - buffer_deg) <= lat <= (max_lat + buffer_deg) and (
                min_lon - buffer_deg
            ) <= lon <= (max_lon + buffer_deg):
                found.add(code)
    return sorted(found)

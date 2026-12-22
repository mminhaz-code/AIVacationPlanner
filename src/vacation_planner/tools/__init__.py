"""External tool clients (routing, geocoding, weather, NPS, OSM/Wikipedia, US/Canada regions)."""

from vacation_planner.tools.geocoding import NominatimGeocoder
from vacation_planner.tools.nps import NPSClient
from vacation_planner.tools.osm import OSMDiscoveryClient
from vacation_planner.tools.regions import detect_regions_along_points
from vacation_planner.tools.routing import GeoapifyProvider, OSRMProvider, RouteResult, RoutingProvider
from vacation_planner.tools.weather import OpenMeteoClient

__all__ = [
    "GeoapifyProvider",
    "NPSClient",
    "NominatimGeocoder",
    "OSMDiscoveryClient",
    "OSRMProvider",
    "OpenMeteoClient",
    "RouteResult",
    "RoutingProvider",
    "detect_regions_along_points",
]

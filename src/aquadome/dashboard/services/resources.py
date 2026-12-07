"""Resource hub: links to the other AquaDome / City-X.ai assets, filtered by role."""

from __future__ import annotations

import json
import logging
from typing import Any

from ..settings import get_settings

log = logging.getLogger("aquadome.dashboard.resources")

_STAFF = ["admin", "analyst"]
_ALL = ["admin", "analyst", "partner", "client"]

DEFAULT_RESOURCES: list[dict[str, Any]] = [
    {
        "id": "capture-guide",
        "group": "Field operations",
        "title": "Capture pipeline guide",
        "description": "Drone hardware, flight planning, 3D Gaussian splat tools, training-data targets "
        "and the FIU ARC partnership playbook.",
        "url": "https://claude.ai/artifact/SJs6dj6iYP3ZP1fXjCbJVj",
        "kind": "claude-artifact",
        "audience": ["admin", "analyst", "partner"],
        "note": "Private Claude artifact: opens only for its owner unless shared.",
    },
    {
        "id": "city-x-site",
        "group": "Brand and partners",
        "title": "City-X.ai landing page (draft)",
        "description": "Public-facing City-X.ai site draft with the AquaDome product story.",
        "url": "https://claude.ai/artifact/GJPZTHssaFuzLEX18iJBsh",
        "kind": "claude-artifact",
        "audience": _STAFF,
        "note": "Private Claude artifact: opens only for its owner unless shared.",
    },
    {
        "id": "city-x-domain",
        "group": "Brand and partners",
        "title": "city-x.ai",
        "description": "Production domain (GoDaddy). Point DNS at the landing page host.",
        "url": "https://city-x.ai",
        "kind": "site",
        "audience": _STAFF,
    },
    {
        "id": "esri-epn",
        "group": "Brand and partners",
        "title": "Esri Partner Network",
        "description": "Startup-tier application and ArcGIS Marketplace listing.",
        "url": "https://www.esri.com/en-us/about/partners/become-partner",
        "kind": "external",
        "audience": _STAFF,
    },
    {
        "id": "arcgis-online",
        "group": "Distribution channels",
        "title": "ArcGIS Online",
        "description": "Hosted Feature Services and the dashboard template for agency GIS teams.",
        "url": "https://www.arcgis.com",
        "kind": "external",
        "audience": ["admin", "analyst", "client"],
    },
    {
        "id": "datahub",
        "group": "Distribution channels",
        "title": "SustainaCities DataHub (STAC)",
        "description": "Canonical STAC 1.0 catalog that feeds ArcGIS, Ocean Protocol, dClimate and MiamiVerse.",
        "url": "https://sustainacities.com/stac",
        "kind": "external",
        "audience": _STAFF,
    },
    {
        "id": "esri-guidance",
        "group": "Reference",
        "title": "Project documentation",
        "description": "ARCHITECTURE, MARKETPLACE, SPATIAL_PIPELINE, CITY_X_INTEGRATION and DASHBOARD docs "
        "live in the repository root.",
        "url": "https://github.com/impactcapital/aquadome",
        "kind": "external",
        "audience": _STAFF,
    },
]


def _load() -> list[dict[str, Any]]:
    raw = get_settings().resource_links_json
    if not raw:
        return DEFAULT_RESOURCES
    try:
        items = json.loads(raw)
        if isinstance(items, list) and all(
            isinstance(i, dict) and i.get("title") and i.get("url") for i in items
        ):
            return items
    except json.JSONDecodeError:
        pass
    log.warning("AQUADOME_RESOURCE_LINKS_JSON is invalid; using defaults")
    return DEFAULT_RESOURCES


def resources_for(role: str) -> list[dict[str, Any]]:
    out = []
    for item in _load():
        if role in item.get("audience", _ALL):
            url = str(item["url"])
            if not url.startswith(("https://", "http://")):  # never emit javascript: or data: links
                continue
            out.append({**item, "url": url})
    return out


def integration_status() -> list[dict[str, Any]]:
    s = get_settings()
    return [
        {
            "id": "agol",
            "name": "ArcGIS Online",
            "configured": bool(s.agol_client_id and s.agol_client_secret),
            "env": ["AQUADOME_AGOL_CLIENT_ID", "AQUADOME_AGOL_CLIENT_SECRET"],
        },
        {
            "id": "cesium",
            "name": "Cesium ion (3D tiles / splats)",
            "configured": bool(s.cesium_api_key),
            "env": ["AQUADOME_CESIUM_API_KEY"],
        },
        {
            "id": "datahub",
            "name": "SustainaCities DataHub",
            "configured": bool(s.sustainacities_api_key),
            "env": ["AQUADOME_SUSTAINACITIES_API_KEY"],
        },
        {
            "id": "dclimate",
            "name": "dClimate",
            "configured": bool(s.dclimate_api_key),
            "env": ["AQUADOME_DCLIMATE_API_KEY", "AQUADOME_PINATA_JWT"],
        },
        {
            "id": "miamiverse",
            "name": "MiamiVerse webhook",
            "configured": bool(s.miamiverse_webhook_url),
            "env": ["AQUADOME_MIAMIVERSE_WEBHOOK_URL"],
        },
    ]

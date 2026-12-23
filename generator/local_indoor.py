"""An additional indoor source: the digitized indoor plans.

Project Zomboid's local source folder holds GeoJSON of real interior plans
(room/corridor polygons per floor, digitized from Yandex Maps vmap3 tiles and
calibrated to WGS84). This module turns those polygons into the same
``indoor=room`` / ``indoor=corridor`` way features the rest of the generator
already attaches to buildings, so the map gains a real interior layout on top
of whatever OSM already provides.

Plans are associated as a whole, independently of OSM rooms. Only a
matching digitized plan can opt a building into surveyed layout.

Source location, in order of precedence:
  1. ``KNOXMAP_LOCAL_INDOOR`` -- a directory to scan, or a single .geojson file.
  2. ``local_indoor`` in the user's ``knoxmap_config.json``.
  3. a ``local_indoor/`` folder beside the app.
"""

from __future__ import annotations

import json
import os
import sys

from .osm import OSMFeature

_ENV_VAR = "KNOXMAP_LOCAL_INDOOR"

SOURCE = "yandex-vmap3-local"


def _resolve_source() -> str:
    """Where to look for local indoor GeoJSON (see the module docstring)."""
    override = os.environ.get(_ENV_VAR, "").strip()
    if override:
        return override
    from knoxpaths import BASE_DIR, load_config

    configured = load_config().get("local_indoor")
    if isinstance(configured, str) and configured.strip():
        return configured.strip()
    return str(BASE_DIR / "local_indoor")


def _iter_geojson_files(source: str):
    """Yield every .geojson under a directory, or the single file it names."""
    if os.path.isfile(source):
        yield source
        return
    if os.path.isdir(source):
        for name in sorted(os.listdir(source)):
            if name.lower().endswith(".geojson"):
                yield os.path.join(source, name)


def load_local_indoor(path: str | None = None) -> list:
    """Expose the same area records as OSM ways for standalone consumers."""
    result = []
    for data in _documents(path):
        props = data.get("properties") or {}
        if not isinstance(props, dict) or not isinstance(props.get("floors"), list):
            continue
        for record in _records(data["features"], props.get("plan"), areas=True):
            if record["role"] != "area":
                continue
            points = [(y, x) for x, y in record["ring"]]
            if points[-1] == points[0]:
                points.pop()
            tags = {
                k: record[k]
                for k in ("room", "indoor", "level", "amenity", "source")
                if record.get(k)
            }
            result.append(
                OSMFeature(
                    osm_id=record.get("area_id") or -len(result) - 1,
                    kind="way",
                    tags=tags,
                    geometry=points,
                )
            )
    return result


# The Yandex vmap3 indoor POI rubric -> an OSM use tag (key, value). knoxbuild's
# points-of-use path (knoxbuild/street_context.py) recognises a point inside a
# building by a tag in USE_KEYS = (amenity, shop, healthcare, leisure, tourism,
# office, craft); mapping each rubric onto one of those makes a digitized shop,
# toilet or ATM behave exactly like the same thing mapped in OSM, so the indoor
# plan feeds the building's interior instead of being dropped.
_LABEL_USE_TAG = {
    "urban-foodservice-coffee-shop": ("amenity", "cafe"),
    "urban-foodservice-fastfood": ("amenity", "fast_food"),
    "urban-foodservice-restaurant": ("amenity", "restaurant"),
    "urban-gov-government": ("amenity", "townhall"),
    "urban-leisure-adult": ("shop", "adult"),
    "urban-leisure-entertainment": ("leisure", "entertainment"),
    "urban-med-optician": ("shop", "optician"),
    "urban-med-pharmacy": ("amenity", "pharmacy"),
    "urban-money-atm": ("amenity", "atm"),
    "urban-money-bank": ("amenity", "bank"),
    "urban-money-pawnshop": ("shop", "pawnbroker"),
    "urban-money-payment-machine": ("amenity", "payment_terminal"),
    "urban-service-phoneshop": ("shop", "mobile_phone"),
    "urban-service-photo": ("shop", "photo"),
    "urban-service-toilet": ("amenity", "toilets"),
    "urban-shopping-appliances": ("shop", "household_appliances"),
    "urban-shopping-book": ("shop", "books"),
    "urban-shopping-fashion": ("shop", "clothes"),
    "urban-shopping-flowers": ("shop", "florist"),
    "urban-shopping-grocery": ("shop", "convenience"),
    "urban-shopping-perfumery": ("shop", "perfumery"),
    "urban-shopping-toy": ("shop", "toys"),
    "urban-shopping-vending": ("amenity", "vending_machine"),
}

# Fallback for a rubric not in the table above: the prefix picks the OSM key,
# the rest of the rubric becomes the value. Keeps new Yandex rubrics working
# without a code change.
_LABEL_USE_KEY_BY_PREFIX = (
    ("urban-shopping", "shop"),
    ("urban-foodservice", "amenity"),
    ("urban-med", "amenity"),
    ("urban-money", "amenity"),
    ("urban-service", "shop"),
    ("urban-leisure", "leisure"),
    ("urban-gov", "amenity"),
)


def _label_use_tags(category: str) -> tuple:
    """A Yandex vmap3 indoor rubric -> an OSM (use-key, value) tag pair."""
    if category in _LABEL_USE_TAG:
        return _LABEL_USE_TAG[category]
    for prefix, key in _LABEL_USE_KEY_BY_PREFIX:
        if category.startswith(prefix + "-"):
            return (key, category[len(prefix) + 1 :].replace("-", "_"))
    return ("shop", "yes")  # still a USE_KEYS tag, so it is never dropped


def _label_to_node(feat):
    """One GeoJSON indoor POI -> an OSM node feature, or None if not a label."""
    props = feat.get("properties") or {}
    geom = feat.get("geometry") or {}
    if geom.get("type") != "Point":
        return None
    category = str(props.get("category") or "").strip()
    if not category:
        return None  # only the indoor_poi label collection carries one
    coords = geom.get("coordinates") or []
    if len(coords) < 2:
        return None
    lon, lat = float(coords[0]), float(coords[1])
    from math import isfinite

    if not (isfinite(lon) and isfinite(lat)):
        return None
    key, value = _label_use_tags(category)
    tags = {key: value, "indoor": "poi", "source": "yandex-vmap3-local"}
    name = str(props.get("name") or "").strip()
    if name:
        tags["name"] = name
    level = str(props.get("level") or "").strip()
    if level:
        tags["level"] = level
    oid = str(props.get("oid") or "").strip()
    if oid.isdigit():
        osm_id = int(oid)
    else:
        # No org id (a toilet, an entrance, ...): a stable id from the position.
        osm_id = abs(int(lon * 1_000_000)) ^ abs(int(lat * 1_000_000))
    return OSMFeature(osm_id=osm_id, kind="node", tags=tags, geometry=[(lat, lon)])


def load_local_labels(path: str | None = None) -> list:
    """Collapse repeat zoom representations on the same storey."""
    out = {}
    for data in _documents(path):
        props = data.get("properties") or {}
        if not isinstance(props, dict) or not props.get("plan"):
            continue
        for feat in data["features"]:
            try:
                node = _label_to_node(feat)
            except (TypeError, ValueError, AttributeError):
                continue
            if node is not None:
                lat, lon = node.geometry[0]
                key = (node.tags.get("name"), node.tags.get("level"), round(lon, 7), round(lat, 7))
                out.setdefault(key, node)
    return list(out.values())


def _documents(path=None):
    try:
        files = list(_iter_geojson_files(path or _resolve_source()))
    except OSError as error:
        print(f"[local_indoor] skipped source: {error}", file=sys.stderr)
        return
    for filename in files:
        try:
            with open(filename, encoding="utf-8-sig") as file:
                data = json.load(file)
            if isinstance(data, dict) and isinstance(data.get("features"), list):
                yield data
        except (OSError, ValueError) as error:
            print(f"[local_indoor] skipped {filename}: {error}", file=sys.stderr)


def _records(features, plan_id, *, areas):
    """Keep polygon interiors, wall paths and point anchors distinct."""
    from math import isfinite

    def path(coords):
        points = [[float(x), float(y)] for x, y, *_ in coords]
        if not all(isfinite(x) and isfinite(y) for x, y in points):
            raise ValueError("nonfinite coordinates")
        return points

    for feat in features:
        try:
            p = feat["properties"]
            level = int(str(p["level"]))
            geom = feat["geometry"]
            coords = geom["coordinates"]
            kind = str(p.get("kind") or "room")
            ft = str(p.get("ft_type_name") or "")
            base = dict(level=str(level), source=SOURCE, plan=plan_id)
            if ft == "indoor-area-public":
                kind = "corridor"
            elif ft in ("indoor-area-service", "indoor-area-restricted"):
                kind = "service"
            elif ft == "indoor-area-parking":
                kind = "garage"
            elif ft == "indoor-area-functional" and kind == "room":
                kind = "corridor"
            if areas and geom["type"] in ("Polygon", "MultiPolygon"):
                role = (
                    "outline"
                    if ft.startswith("indoor-level")
                    else "void"
                    if ft == "indoor-area-void"
                    else "area"
                )
                for rings in [coords] if geom["type"] == "Polygon" else coords:
                    if len(rings[0]) >= 3 and all(len(h) >= 3 for h in rings[1:]):
                        yield dict(
                            base,
                            role=role,
                            ring=path(rings[0]),
                            holes=[path(h) for h in rings[1:]],
                            room=kind,
                            amenity=p.get("org_ft_type_name"),
                            area_id=p.get("area_id"),
                            indoor="corridor" if kind == "corridor" else "room",
                        )
            elif (
                areas
                and geom["type"] == "LineString"
                and (kind == "wall" or ft == "indoor-barrier")
                and len(coords) >= 2
            ):
                yield dict(base, role="wall", ring=path(coords))
            elif geom["type"] == "Point":
                role = {
                    "urban-service-toilet": "toilet",
                    "indoor-infra-stairs": "stairs",
                    "indoor-infra-fire-stairs": "fire-stairs",
                    "indoor-infra-escalator": "escalator",
                    "indoor-infra-elevator": "elevator",
                    "indoor-leisure-slot-machine": "arcade",
                    "indoor-gov-station-administration": "office",
                }.get(ft or p.get("category"), kind)
                category = str(p.get("category") or "")
                name = str(p.get("name") or "").strip()
                if name and category.startswith(("urban-shopping-", "urban-foodservice-",
                                                 "urban-med-", "urban-service-", "urban-leisure-",
                                                 "urban-money-")) and category not in (
                    "urban-service-toilet", "urban-money-atm", "urban-money-payment-machine",
                    "urban-shopping-vending"
                ):
                    yield dict(base, role="tenant", ring=path([coords]), name=name, category=category)
                if role in (
                    "entrance",
                    "office",
                    "arcade",
                    "toilet",
                    "stairs",
                    "fire-stairs",
                    "elevator",
                    "escalator",
                ):
                    yield dict(base, role=role, ring=path([coords]))
        except (KeyError, ValueError, TypeError, IndexError, AttributeError):
            continue


def _align_walls(records):
    """Correct a translation only if the wall vertices confirm the offset."""
    from collections import defaultdict

    by_level = defaultdict(list)
    for item in records:
        by_level[item["level"]].append(item)
    for floor in by_level.values():
        outline = [p for r in floor if r["role"] == "outline" for p in r["ring"]]
        walls = [r for r in floor if r["role"] == "wall"]
        points = [p for r in walls for p in r["ring"]]
        if not outline or not points:
            continue
        dx, dy = [min(a) - min(b) for a, b in zip(zip(*outline), zip(*points))]
        vertices = {
            (round(x, 7), round(y, 7))
            for r in floor
            if r["role"] in ("area", "outline")
            for x, y in r["ring"]
        }

        def hits(a, b):
            return sum((round(x + a, 7), round(y + b, 7)) in vertices for x, y in points)

        if hits(dx, dy) >= max(4, hits(0, 0) + len(points) * 0.2):
            for r in walls:
                r["ring"] = [[x + dx, y + dy] for x, y in r["ring"]]


def attach_plans(features, path=None):
    """Match the ground footprint once, including rooms outside the OSM polygon.

    Also runs on previously exported map inputs. Keep ordinary OSM rooms and
    refresh local data in memory so edits participate in the build cache key.
    """
    from shapely.geometry import Polygon, shape
    from shapely.ops import unary_union
    from collections import defaultdict

    if not features:
        return
    groups = defaultdict(list)
    for data in _documents(path):
        props = data.get("properties") or {}
        if not isinstance(props, dict) or not props.get("plan"):
            continue
        key = str(props["plan"])
        groups[key].extend(
            _records(data["features"], key, areas=isinstance(props.get("floors"), list))
        )
    used = set()
    for key, records in sorted(groups.items()):
        outlines = {
            int(r["level"]) for r in records if r["role"] == "outline" and int(r["level"]) > 0
        }
        levels = {int(r["level"]) for r in records if r["role"] == "area" and int(r["level"]) > 0}
        if not levels or outlines != levels or max(levels) != len(levels):
            continue
        ground = [
            Polygon(r["ring"], r["holes"]).buffer(0)
            for r in records
            if r["level"] == "1" and r["role"] == "outline"
        ]
        if not ground:
            continue
        footprint = unary_union(ground)
        if footprint.is_empty:
            continue
        west, south, east, north = footprint.bounds
        candidates = []
        for i, feat in enumerate(features):
            geom = feat.get("geometry") or {}
            if i in used or geom.get("type") not in ("Polygon", "MultiPolygon"):
                continue
            rings = [geom["coordinates"]] if geom["type"] == "Polygon" else geom["coordinates"]
            if not any(
                poly
                and poly[0]
                and max(x[0] for x in poly[0]) >= west
                and min(x[0] for x in poly[0]) <= east
                and max(x[1] for x in poly[0]) >= south
                and min(x[1] for x in poly[0]) <= north
                for poly in rings
            ):
                continue
            building = shape(geom).buffer(0)
            overlap = footprint.intersection(building).area
            if overlap >= 0.55 * footprint.area:
                candidates.append((overlap / (footprint.area + building.area - overlap), i))
        if not candidates:
            continue
        _, i = max(candidates)
        used.add(i)
        _align_walls(records)
        props = features[i]["properties"]
        original = [e for e in props.get("rooms", ()) if e.get("source") != SOURCE]
        props["rooms"] = original + [r for r in records if r["role"] == "area"]
        props["indoor_details"] = [r for r in records if r["role"] != "area"]

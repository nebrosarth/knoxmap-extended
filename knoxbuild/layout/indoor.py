"""Rasterise a local indoor survey in the placed building's coordinate frame."""

from __future__ import annotations

import random
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from math import hypot

from .. import catalog as C
from .access import door_sides, stair_tiles
from .core import Plan, Room, mapped_room_tiles
from .furnishing import (
    Building,
    _carve_shaft,
    _clear_for_stairs,
    _clear_the_way,
    _clear_blocked_routes,
    _ways_in,
    _furnish,
    _place_windows,
    _cells_for,
    _blocks,
)
from .malls import _atrium_railings, _refit
from .openings import _boundary_edges, _exterior_door, _room_at


@dataclass
class Survey:
    # Each record carries a role, a furnishing kind, a path and polygon holes.
    floors: dict[int, list[tuple[str, str, list, list]]]
    shift: tuple[int, int] = (0, 0)
    tenants: dict = field(default_factory=dict)


def project_survey(rooms, details, fp, proj, levels):
    from ..street_context import MAPPED_ROOM_KINDS

    def project(path):
        result = []
        for lon, lat in path:
            x, y = fp.transform_point(*proj.to_px(lat, lon))
            result.append((x - fp.x0, y - fp.y0))
        return result

    floors = defaultdict(list)
    tenants = defaultdict(list)
    for r in [*rooms, *details]:
        if r.get("source") != "yandex-vmap3-local":
            continue
        level = int(r["level"])
        if level == 0 or level < -1 or level > levels:
            continue
        role = r["role"]
        if role == "tenant":
            category = r["category"]
            kind = MAPPED_ROOM_KINDS.get(category, "generalstore")
            record = (r["name"], kind, category, project(r["ring"])[0])
            bucket = tenants[max(-1, level - 1)]
            if record not in bucket:
                bucket.append(record)
            continue
        kind = (
            MAPPED_ROOM_KINDS.get(r.get("room"))
            or MAPPED_ROOM_KINDS.get(r.get("amenity"))
            or ("storage" if r.get("room") == "service" else "generalstore")
        )
        floors[max(-1, level - 1)].append(
            (role, kind, project(r["ring"]), [project(h) for h in r.get("holes", ())])
        )
    survey = Survey(dict(floors), tenants=dict(tenants))
    survey.shift = _fit(survey, fp.width, fp.height, fp.mask)
    return survey


def _fit(survey, width, height, mask):
    """One bounded translation for every storey, including POIs and walls."""
    import numpy as np
    from shapely import contains_xy
    from shapely.geometry import Polygon

    if mask is None:
        return 0, 0
    pad = min(16, min(width, height) // 6)
    y, x = np.mgrid[-pad : height + pad, -pad : width + pad]
    cover = np.zeros(x.shape, dtype=bool)
    for z, features in survey.floors.items():
        for role, _, path, holes in features:
            if z >= 0 and role == "outline":
                cover |= contains_xy(Polygon(path, holes).buffer(0), x + 0.5, y + 0.5)
    inside = np.asarray(mask, dtype=bool)

    def score(shift):
        dx, dy = shift
        part = cover[pad - dy : pad - dy + height, pad - dx : pad - dx + width]
        return np.count_nonzero(part & inside), -dx * dx - dy * dy

    return max(((x, y) for x in range(-pad, pad + 1) for y in range(-pad, pad + 1)), key=score)


def _neighbours(p):
    x, y = p
    return ((x - 1, y), (x + 1, y), (x, y - 1), (x, y + 1))


def _parts(cells):
    todo = set(cells)
    while todo:
        queue = [min(todo)]
        todo.remove(queue[0])
        for p in queue:
            for q in _neighbours(p):
                if q in todo:
                    todo.remove(q)
                    queue.append(q)
        yield set(queue)


def _box(x, y, w, h):
    return {(a, b) for a in range(x, x + w) for b in range(y, y + h)}


class Floor:
    """Temporary cell ownership before vertical cores and rooms are final."""

    def __init__(self, features, width, height, mask, shift, kind, profile, ground=False, tenants=()):
        from shapely.geometry import MultiLineString

        dx, dy = shift

        def moved(path):
            return [(x + dx, y + dy) for x, y in path]

        self.plan = Plan(width, height, kind=kind, profile=profile, drawn=True, indoor_survey=True)
        self.anchors = defaultdict(list)
        self.tenants = [(name, use, category, (x + dx, y + dy))
                        for name, use, category, (x, y) in tenants]
        self.reserved = set()
        self.access = set()
        self.lifts = []
        self.flights = []
        self.cells = set()
        walls, areas = [], []
        for role, use, path, holes in features:
            path = moved(path)
            if role == "wall":
                walls.append(path)
            elif role in ("area", "outline", "void"):
                tiles = mapped_room_tiles(path, width, height)
                for hole in holes:
                    tiles -= mapped_room_tiles(moved(hole), width, height)
                if role == "outline":
                    self.cells.update(tiles)
                elif role == "void" and not ground:
                    self.plan.void.update(tiles)
                elif use != "hall":
                    areas.append((use, tiles))
            else:
                self.anchors[role].append(path[0])
        self.walls = MultiLineString(walls)
        if mask is not None:
            self.cells = {(x, y) for x, y in self.cells if mask[y][x]}
        self.plan.void.intersection_update(self.cells)
        self.cells -= self.plan.void
        # A detached pavilion can have its own entrance. Upstairs isolated
        # raster slivers cannot be reached across open air.
        parts = sorted(_parts(self.cells), key=len, reverse=True)
        self.cells = (
            set().union(*(p for p in parts if len(p) >= 6))
            if ground
            else (parts[0] if parts else set())
        )
        self.owners = dict.fromkeys(self.cells, 0)
        self.kinds = [{"mall": "concourse", "terminal": "terminal"}.get(kind, "hall")]
        for use, tiles in sorted(areas, key=lambda a: -len(a[1])):
            self.paint(tiles & self.cells, use)

    def paint(self, tiles, kind):
        if tiles:
            self.owners.update(dict.fromkeys(tiles, len(self.kinds)))
            self.kinds.append(kind)

    def clear(self, tiles):
        self.owners.update(dict.fromkeys(tiles, 0))
        self.reserved.update(tiles)
        self.access.update(tiles)

    def amenities(self):
        for role, use in (("toilet", "bathroom"), ("office", "office")):
            for cx, cy in self.anchors[role]:
                self._amenity(cx, cy, use)

    def _amenity(self, cx, cy, use):
        if any(
            self.kinds[self.owners[p]] == use and hypot(p[0] + 0.5 - cx, p[1] + 0.5 - cy) <= 2
            for p in self.cells
        ):
            return
        # Some POI labels refer to the same building-wide amenity on
        # multiple floors. Do not cut a WC into an unrelated distant room.
        choices = []
        for x, y in sorted(self.cells):
            if hypot(x + 1.5 - cx, y + 1.5 - cy) > 6:
                continue
            for w, h in ((3, 4), (4, 3), (3, 3), (2, 3), (3, 2)):
                tiles = _box(x, y, w, h)
                if tiles <= self.cells and not tiles & self.reserved:
                    score = (
                        hypot(x + w / 2 - cx, y + h / 2 - cy)
                        - 0.22 * w * h
                        + 0.6 * sum(bool(self.owners[p]) for p in tiles)
                    )
                    choices.append((score, x, y, w, h))
        if choices:
            _, x, y, w, h = min(choices)
            tiles = _box(x, y, w, h)
            self.paint(tiles, use)
            self.reserved.update(tiles)

    def finish(self):
        plan = self.plan
        plan.grid = [[0] * plan.width for _ in range(plan.height)]
        groups = defaultdict(set)
        for tile, index in self.owners.items():
            groups[index].add(tile)
        # Rasterisation of diagonal edges can strand individual tiles.
        for index, tiles in sorted(groups.items()):
            for part in _parts(tiles):
                if len(part) >= 4 or part & self.reserved:
                    continue
                adjacent = Counter(
                    self.owners[q]
                    for p in sorted(part)
                    for q in _neighbours(p)
                    if q in self.owners and self.owners[q] != index
                )
                if adjacent:
                    self.owners.update(dict.fromkeys(part, adjacent.most_common(1)[0][0]))
        groups.clear()
        for tile, index in self.owners.items():
            groups[index].add(tile)
        for index, tiles in sorted(groups.items()):
            for part in _parts(tiles):
                plan.rooms.append(Room(0, 0, 0, 0, kind=self.kinds[index], fixed=True))
                for x, y in part:
                    plan.grid[y][x] = len(plan.rooms)
        plan.mask = [[bool(i) for i in row] for row in plan.grid]
        _refit(plan)
        for rect, door in self.lifts:
            _carve_shaft(plan, rect, door)
        _atrium_railings(plan)
        self._name_rooms()

    def _name_rooms(self):
        # Prefer a matching room containing the point. Small coordinate errors
        # can move a label to the corridor, so allow a two-tile snap.
        plan = self.plan
        candidates = []
        tiles_by_room = defaultdict(list)
        for x, y in self.cells:
            tiles_by_room[plan.grid[y][x]].append((x, y))
        for name, kind, category, (cx, cy) in self.tenants:
            for index, room in enumerate(plan.rooms, 1):
                generic = room.kind == "generalstore" and room.kind != kind
                if room.kind != kind and not generic:
                    continue
                distance = min((hypot(max(x-cx, 0, cx-x-1), max(y-cy, 0, cy-y-1))
                                for x,y in tiles_by_room[index]), default=100)
                if distance <= (0.5 if generic else 2):
                    candidates.append((distance + (0.25 if generic else 0), name, kind, category, index))
        used = set()
        for _, name, kind, category, index in sorted(candidates):
            if name in used or plan.rooms[index-1].tenant:
                continue
            plan.rooms[index-1].kind = kind
            plan.rooms[index-1].tenant = name
            plan.rooms[index-1].tenant_category = category
            used.add(name)


def _lifts(floors):
    columns = defaultdict(list)
    for z, floor in enumerate(floors):
        for x, y in floor.anchors["elevator"]:
            key = next((p for p in columns if hypot(p[0] - x, p[1] - y) < 1.5), (x, y))
            columns[key].append(z)
    spans = {}
    for (cx, cy), stops in sorted(columns.items()):
        served = floors[min(stops) : max(stops) + 1]
        if len(served) < 2:
            continue
        options = []
        for x in range(round(cx) - 6, round(cx) + 5):
            for y in range(round(cy) - 6, round(cy) + 5):
                box = _box(x, y, 2, 2)
                for door, landing in (
                    ((x, y, "N"), _box(x, y - 1, 2, 1)),
                    ((x, y + 2, "N"), _box(x, y + 2, 2, 1)),
                    ((x, y, "W"), _box(x - 1, y, 1, 2)),
                    ((x + 2, y, "W"), _box(x + 2, y, 1, 2)),
                ):
                    patch = box | landing
                    if all(patch <= f.cells and not patch & f.reserved for f in served):
                        cost = sum(bool(f.owners[p]) for f in served for p in patch)
                        options.append(
                            (
                                hypot(x + 1 - cx, y + 1 - cy) + cost / len(served),
                                (x, y, x + 1, y + 1),
                                door,
                                patch,
                            )
                        )
        if options:
            _, rect, door, patch = min(options)
            spans[rect, door] = (min(stops), max(stops))
            for f in served:
                f.clear(patch)
                f.lifts.append((rect, door))
    return spans


def _flight(lower, upper, anchor, required):
    cx, cy = anchor
    shared = lower.cells & upper.cells
    best = None
    for x, y in sorted(shared):
        if not required and hypot(x - cx, y - cy) > 7:
            continue
        for direction in ("N", "W"):
            flight = (x, y, direction)
            run = stair_tiles(flight)
            for side in (-1, 1):
                patch = set(run) | {
                    (a + side, b) if direction == "N" else (a, b + side) for a, b in run
                }
                if not patch <= shared:
                    continue
                if any(patch.intersection(f.plan.escalator_tiles) for f in (lower, upper)):
                    continue
                if any(patch & f.reserved and flight not in f.flights for f in (lower, upper)):
                    continue
                if flight in lower.flights and not patch <= lower.reserved:
                    continue
                distance = hypot(
                    x + 0.5 + 1.5 * (direction == "W") - cx, y + 0.5 + 1.5 * (direction == "N") - cy
                )
                cost = distance + 0.35 * sum(
                    bool(f.owners[p]) for f in (lower, upper) for p in patch
                )
                if best is None or cost < best[0]:
                    best = cost, flight, patch
    if best is None:
        return None
    _, flight, patch = best
    for f in (lower, upper):
        f.clear(patch)
        if flight not in f.flights:
            f.flights.append(flight)
    return flight


def _stairs(lower, upper, escalators):
    anchors = []
    for role in ("stairs", "fire-stairs"):
        for x, y in lower.anchors[role]:
            if any(hypot(a - x, b - y) <= 2 for a, b in upper.anchors[role]):
                anchors.append((x, y))
    flights = []
    for point in escalators:
        candidate = _find_escalator(lower.cells & upper.cells, lower.reserved | upper.reserved,
                                    (_nonpublic(lower), _nonpublic(upper)), point)
        if candidate is None:
            anchors.append(point)
            continue
        flight, patch = candidate
        for floor in (lower, upper):
            floor.clear(patch)
            floor.flights.append(flight)
        _set_escalator(lower.plan, upper.plan, flight)
        flights.append(flight)
    if flights and not anchors:
        return flights
    if not anchors:
        anchors = upper.anchors["stairs"][:1] or lower.anchors["stairs"][:1]
    if not anchors and upper.cells:
        xs, ys = zip(*upper.cells)
        anchors = [(sum(xs) / len(xs), sum(ys) / len(ys))]
    for point in anchors:
        flight = _flight(lower, upper, point, required=not flights)
        if flight and flight not in flights:
            flights.append(flight)
    # Keep an ordinary stair as the primary route when there is one.
    return sorted(flights, key=lambda flight: flight in lower.plan.escalator_steps)


def _escalator_matches(survey):
    """Match consecutive stops across the whole plan, using each marker once.

    Some plans mark the head and foot of the same escalator at different
    coordinates. Match coincident points first across all floors, so a nearby
    basement stop cannot also become a second flight to the upper storey.
    """
    dx, dy = survey.shift
    points = {z: {(path[0][0] + dx, path[0][1] + dy)
                  for role, _, path, _ in features if role == "escalator"}
              for z, features in survey.floors.items()}
    choices = sorted((hypot(a - x, b - y), z, (x, y), (a, b))
                     for z, lower in points.items() for x, y in lower
                     for a, b in points.get(z + 1, ()))
    matches = defaultdict(list)
    for distance, z, start, end in choices:
        if distance > 18:
            break
        if start in points[z] and end in points[z + 1]:
            points[z].remove(start)
            points[z + 1].remove(end)
            matches[z].append(((start[0] + end[0]) / 2, (start[1] + end[1]) / 2))
    return matches


def _nonpublic(floor):
    return {p for p, owner in floor.owners.items()
            if floor.kinds[owner] not in ("hall", "concourse", "lobby", "terminal")}


def _find_escalator(shared, reserved, nonpublic, anchor):
    """Reserve the glass sides, both approaches and space behind the glass."""
    cx, cy = anchor
    best = None
    for x in range(round(cx) - 8, round(cx) + 9):
        for y in range(round(cy) - 8, round(cy) + 9):
            for direction in ("W", "N"):
                dx, dy = (1, 0) if direction == "W" else (0, 1)
                # The north/west edge of the outer glass tile must be inside
                # the same room, or a full wall will be drawn through it.
                patch = _box(x - 1, y - 2, 8, 4) if dx else _box(x - 2, y - 1, 4, 8)
                if not patch <= shared or patch & reserved:
                    continue
                distance = hypot(x + .5 + 2.5 * dx - cx, y + .5 + 2.5 * dy - cy)
                if distance > 7:
                    continue
                cost = distance + .75 * sum(len(patch & cells) for cells in nonpublic)
                if best is None or cost < best[0]:
                    best = cost, (x, y, direction), patch
    return best[1:] if best else None


def _set_escalator(lower, upper, flight):
    lower.escalator_steps.add(flight)
    for x, y, z, number in C.escalator_parts(flight):
        plan = upper if z else lower
        plan.escalator_tiles[x, y] = f"fixtures_escalators_01_{number:03d}"


def _landing_railings(plan, flight, escalator=False):
    """Protect the cutout on the landing floor, including a separate basement."""
    x, y, d = flight
    dx, dy = (1, 0) if d == "W" else (0, 1)
    edges = {(x + i * dx + side * dy, y + i * dy + side * dx, "N" if dx else "W")
             for i in range(1, 4) for side in (0, 1)}
    edges.add((x + 4 * dx, y + 4 * dy, d))
    for edge in edges:
        a, b = door_sides(edge)
        if _room_at(plan, *a) == _room_at(plan, *b) != 0:
            plan.railing.add(edge)
    # The vanilla upper glass panels supply these edges themselves.
    if escalator:
        for ex, ey, z, number in C.escalator_parts(flight):
            if z and number not in (5, 13):
                plan.railing.discard((ex, ey, "N" if dx else "W"))


def _doors(floor, rng, ground, street, entrances):
    """Prefer openings in measured barriers, then connect any stranded units."""
    from shapely.geometry import Point
    from .openings import _outside_runs

    plan = floor.plan
    steps = {p for flight in floor.flights for p in stair_tiles(flight)[2:-1]}
    plan.stair_steps = steps
    public = {"hall", "concourse", "lobby", "terminal"}
    edges = _boundary_edges(plan)
    boundaries = {e for wall in edges.values() for e in wall}
    outside = {}
    if ground:
        for i, room in enumerate(plan.rooms, 1):
            if not room.is_shaft:
                outside[i] = [e for _, run in _outside_runs(plan, i) for e in run]
                boundaries.update(outside[i])

    def cost(e):
        x, y, d = e
        corner = (x, y, "N" if d == "W" else "W") in boundaries
        gap = (
            0
            if floor.walls.is_empty
            else floor.walls.distance(Point(x + 0.5 * (d == "N"), y + 0.5 * (d == "W")))
        )
        return 2 * corner - min(gap, 1.5)

    parent = list(range(len(plan.rooms) + 1))

    def root(i):
        while parent[i] != i:
            i = parent[i]
        return i

    options = []
    for (a, b), wall in edges.items():
        kinds = {plan.rooms[i - 1].kind for i in (a, b)}
        if "elevator" in kinds:
            continue
        free = [e for e in wall if steps.isdisjoint(door_sides(e))]
        if not free:
            continue
        edge = min(free, key=cost)
        penalty = 0 if kinds & public else 4
        if "bathroom" in kinds:
            penalty += 8
        options.append((penalty + cost(edge), a, b, edge))
    for _, a, b, edge in sorted(options):
        if root(a) == root(b):
            continue
        parent[root(b)] = root(a)
        kinds = {plan.rooms[i - 1].kind for i in (a, b)}
        if kinds & public and not kinds & {"bathroom", "storage"} and cost(edge) < -0.55:
            plan.open_edge.add(edge)
        else:
            plan.doors.append(edge)
            # Window fitting may slide a corner door, but it must still join
            # this pair. Other parts of the route can be open storefronts.
            plan.entrance_limits[edge] = tuple(edges[a, b])
    if not ground:
        return
    if entrances:
        plan.blocked_entrances.update(
            e for wall in outside.values() for e in wall if not steps.isdisjoint(door_sides(e))
        )
        _exterior_door(plan, rng, street=street, entrances=entrances)
    # Building entrance points are separate from barrier gaps. Snap only
    # to the nearby accessible facade and keep the opening there on refit.
    for cx, cy in floor.anchors["entrance"]:
        choices = []
        for i, wall in outside.items():
            room = plan.rooms[i - 1]
            if room.kind == "bathroom":
                continue
            for edge in wall:
                x, y, d = edge
                dist = hypot(x + 0.5 * (d == "N") - cx, y + 0.5 * (d == "W") - cy)
                if dist <= 3 and floor.access.isdisjoint(door_sides(edge)):
                    choices.append((dist + cost(edge) + 2 * (room.kind not in public), edge))
        if choices:
            _, edge = min(choices)
            if not any(
                hypot(x - edge[0], y - edge[1]) < 2
                for x, y, direction in plan.doors
                if not all(_room_at(plan, *p) for p in door_sides((x, y, direction)))
            ):
                plan.doors.append(edge)
                plan.entrance_limits[edge] = tuple(e for _, e in choices)
    entered = {
        root(i)
        for e in plan.doors
        for i in [_room_at(plan, *p) for p in door_sides(e)]
        if i and any(not _room_at(plan, *p) for p in door_sides(e))
    }
    candidates = defaultdict(list)
    for i, wall in outside.items():
        for edge in wall:
            if steps.isdisjoint(door_sides(edge)):
                penalty = 0 if plan.rooms[i - 1].kind in public else 4
                candidates[root(i)].append((penalty + cost(edge), edge))
    for component, choices in candidates.items():
        for score, edge in sorted(choices):
            if component in entered:
                if score > -0.7 or any(
                    hypot(x - edge[0], y - edge[1]) < 7 for x, y, _ in plan.doors
                ):
                    continue
            plan.doors.append(edge)
            entered.add(component)


def _dress(floor, seed, ground, street=None, entrances=None):
    rng = random.Random(seed)
    floor.amenities()
    floor.finish()
    _doors(floor, rng, ground, street, entrances)
    from .indoor_design import storefronts, dress_concourse, furnish_surveyed_shops
    storefronts(floor)
    _furnish(
        floor.plan, rng, street=street, is_ground=ground, additional_stairs=tuple(floor.flights)
    )
    furnish_surveyed_shops(floor, rng)
    _arcades(floor)
    dress_concourse(floor, rng)


def _arcades(floor):
    """Snap game cabinets to free cells with a clear approach."""
    plan = floor.plan
    if not floor.anchors["arcade"]:
        return
    occupied = floor.reserved | {
        p for e in plan.doors + list(plan.open_edge) for p in door_sides(e)
    }
    occupied.update(p for f in plan.furniture for p in _cells_for(*f))
    for cx, cy in floor.anchors["arcade"]:
        choices = []
        for x, y in floor.cells - occupied:
            dist = hypot(x + 0.5 - cx, y + 0.5 - cy)
            if dist > 4:
                continue
            idx = plan.grid[y][x]
            if plan.rooms[idx - 1].kind in ("bathroom", "office", "storage", "elevator"):
                continue
            for d, (fx, fy) in zip("WENS", _neighbours((x, y))):
                if (fx, fy) in occupied or _room_at(plan, fx, fy) != idx:
                    continue
                back = _room_at(plan, 2 * x - fx, 2 * y - fy)
                choices.append((dist + (back == idx), x, y, d, fx, fy))
        if choices:
            _, x, y, d, fx, fy = min(choices)
            plan.furniture.append(("arcade", x, y, d))
            occupied.update(((x, y), (fx, fy)))


def _finish(building, floors, seed):
    from .. import interiors
    from .assemble import _relight

    _clear_the_way(building)
    for z, f in enumerate(floors):
        plan = f.plan
        if z:
            for flight in floors[z - 1].plan.escalator_steps:
                _landing_railings(plan, flight, escalator=True)
        for flight in f.flights:
            _clear_for_stairs(plan, *flight)
        plan.furniture = [
            piece
            for piece in plan.furniture
            if not (
                _blocks(piece[0])
                and piece[0] != "elevator_door"
                and f.access.intersection(_cells_for(*piece))
            )
        ]
        # Clearing stair approaches and narrow spots can expose new pockets
        # behind shelving. Recheck the furnished paths from real landings.
        arrivals = {stair_tiles(flight)[1] for flight in building.stairs_at(z - 1)}
        feet = {stair_tiles(flight)[-1] for flight in building.stairs_at(z)}
        _clear_blocked_routes(plan, arrivals or _ways_in(building, z, plan), stair_feet=feet)
        _relight(
            plan,
            {i for i, r in enumerate(plan.rooms, 1) if not r.is_shaft},
            plan.railing | plan.open_edge | set(plan.doors) | set(plan.windows) | plan.indoor_glass,
        )
    from .indoor_design import place_signs
    for floor in floors:
        place_signs(floor.plan)
    interiors.one_wood(building, random.Random(f"{seed}:wood"))


def build_survey(survey, width, height, mask, seed, kind, street, entrances, profile, party):
    shift = survey.shift
    floors = [
        Floor(features, width, height, mask, shift, kind, profile, z == 0,
              (survey.tenants or {}).get(z, ()))
        for z, features in sorted(survey.floors.items())
        if z >= 0
    ]
    if not floors or any(not f.cells for f in floors):
        return None
    spans = _lifts(floors)
    escalators = _escalator_matches(survey)
    flights = [_stairs(a, b, escalators[z]) for z, (a, b) in enumerate(zip(floors, floors[1:]))]
    if not all(flights):
        return None
    for z, f in enumerate(floors):
        f.plan.party = {e for e, height_limit in (party or {}).items() if z < height_limit}
        _dress(f, seed + 977 * z, z == 0, street, entrances if z == 0 else None)
    building = Building(
        width,
        height,
        [f.plan for f in floors],
        stairs=[row[0] for row in flights],
        extra_stairs={z: row[1:] for z, row in enumerate(flights) if len(row) > 1},
        street=street,
        profile=profile,
        whole_ground=True,
        lift_spans=spans,
    )
    _place_windows(building, kind, shop_ground=False)
    _finish(building, floors, seed)
    return building


def surveyed_basement(parent, spec, survey, seed):
    from ..basements import Basement, _top

    if (
        not parent.whole_ground
        or spec.dx
        or spec.dy
        or spec.mask.shape != (parent.height, parent.width)
    ):
        return None
    ground = parent.storeys[0]
    shift = survey.shift
    floor = Floor(
        survey.floors[-1], parent.width, parent.height, spec.mask, shift, spec.kind, parent.profile,
        tenants=survey.tenants.get(-1, ()),
    )
    # Stack below an existing stairwell without moving a finished ground wall.
    candidates = [s for s in parent.stairs_at(0)
                  if s not in ground.escalator_steps and set(stair_tiles(s)) <= floor.cells]
    if not candidates:
        candidates = [s for s in parent.stairs_at(0) if set(stair_tiles(s)) <= floor.cells]
    anchors = floor.anchors["stairs"] + floor.anchors["fire-stairs"]

    def distance(s):
        return min((hypot(s[0] - x, s[1] - y) for x, y in anchors), default=0)

    flight = min(candidates, key=distance) if candidates else None
    if flight is None or distance(flight) > 8:
        independent = _basement_stair(parent, floor, anchors)
        if independent is not None:
            flight, patch = independent
            floor.clear(patch)
            _landing_railings(ground, flight)
            ground.furniture = [piece for piece in ground.furniture
                                if patch.isdisjoint(_cells_for(*piece))]
    if flight is None:
        return None
    floor.flights.append(flight)
    floor.clear(set(stair_tiles(flight)))
    for rect, door in ground.shafts:
        x, y = rect[:2]
        if not any(hypot(x + 1 - a, y + 1 - b) <= 5 for a, b in floor.anchors["elevator"]):
            continue
        lx, ly, d = door
        patch = _box(x, y, 2, 2) | {
            p for i in range(2) for p in door_sides((lx + i * (d == "N"), ly + i * (d == "W"), d))
        }
        if patch <= floor.cells and not patch & floor.reserved:
            floor.clear(patch)
            floor.lifts.append((rect, door))
    extra = _basement_escalators(parent, floor, survey, flight)
    _dress(floor, seed - 977, False)
    building = Building(parent.width, parent.height, [floor.plan], stairs=[flight],
                        extra_stairs={0: extra} if extra else {})
    _finish(building, [floor], seed - 977)
    ground.holes.update(_top(*flight)[1:])
    return Basement(building, 0, 0, 1, finished=True)


def _ground_reservations(parent):
    ground = parent.storeys[0]
    reserved = ground.holes | ground.stair_steps | set(ground.escalator_tiles)
    reserved.update(p for s in parent.stairs_at(0) for p in stair_tiles(s))
    reserved.update(p for edge in (*ground.doors, *ground.windows, *ground.railing)
                    for p in door_sides(edge))
    reserved.update(p for sign in ground.indoor_signs for edge in sign.edges for p in door_sides(edge))
    return reserved


def _basement_stair(parent, floor, anchors):
    """Find a dedicated basement flight with a real landing in the ground plan."""
    ground = parent.storeys[0]
    reserved = _ground_reservations(parent) | floor.reserved
    best = None
    for x, y in sorted(floor.cells):
        index = _room_at(ground, x, y)
        if not index or ground.rooms[index - 1].is_shaft:
            continue
        room = ground.rooms[index - 1]
        if room.kind == "bathroom":
            continue
        for direction in ("N", "W"):
            flight = (x, y, direction)
            run = stair_tiles(flight)
            for side in (-1, 1):
                patch = set(run) | {(a + side, b) if direction == "N" else (a, b + side)
                                    for a, b in run}
                if not patch <= floor.cells or patch & reserved:
                    continue
                if any(_room_at(ground, *p) != index for p in patch):
                    continue
                distance = min((hypot(x + 1.5 * (direction == "W") - a,
                                      y + 1.5 * (direction == "N") - b)
                                for a, b in anchors), default=0)
                cost = distance + .35 * sum(bool(floor.owners[p]) for p in patch)
                if room.kind not in ("hall", "concourse", "lobby", "terminal"):
                    cost += 4
                if best is None or cost < best[0]:
                    best = cost, flight, patch
    return best[1:] if best else None


def _basement_escalators(parent, floor, survey, ordinary_stair):
    """Find a safe second route through the already finished ground floor."""
    ground = parent.storeys[0]
    anchors = _escalator_matches(survey)[-1]
    if not anchors:
        return []
    public = defaultdict(set)
    for y, row in enumerate(ground.grid):
        for x, index in enumerate(row):
            if index and ground.rooms[index - 1].kind in ("hall", "concourse", "lobby", "terminal"):
                public[index].add((x, y))
    reserved = floor.reserved | _ground_reservations(parent) | set(stair_tiles(ordinary_stair))
    flights = []
    nonpublic = _nonpublic(floor)
    for point in anchors:
        choices = []
        for cells in public.values():
            candidate = _find_escalator(floor.cells & cells, reserved, (nonpublic,), point)
            if candidate:
                x, y, d = candidate[0]
                choices.append((hypot(x + .5 + 2.5 * (d == "W") - point[0],
                                      y + .5 + 2.5 * (d == "N") - point[1]), candidate))
        if not choices:
            continue
        _, (flight, patch) = min(choices, key=lambda item: item[0])
        reserved.update(patch)
        floor.clear(patch)
        floor.flights.append(flight)
        _set_escalator(floor.plan, ground, flight)
        ground.holes.update(stair_tiles(flight)[2:-1])
        _landing_railings(ground, flight, escalator=True)
        ground.furniture = [piece for piece in ground.furniture
                            if patch.isdisjoint(_cells_for(*piece))]
        flights.append(flight)
    return flights
